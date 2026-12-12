from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from backend.app.db import sqlite as db
from backend.app.security.auth import ALL_DESKS, UserContext, get_current_user
from backend.app.security.guardrails import scrub_for_egress
from backend.app.security.rate_limit import rate_limited_user
from backend.app.security.rls import ANTI_ORACLE_HTTP, GLOBAL_POLICY, NotFoundAntiOracle, scope_desks
from backend.app.tools import governed
from backend.app.tools import lakehouse_sql as lh

router = APIRouter(tags=["lakehouse"])
DOC_TYPES = ("CREDIT_AGREEMENT", "BORROWER_FILING", "POLICY")


class StressBody(BaseModel):
    ebitda_shock_pct: float = Field(-10.0, ge=-50, le=50)
    rate_shock_bps: int = Field(100, ge=-500, le=500)


class RagDebugBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(5, ge=1, le=20)


class SqlBody(BaseModel):
    sql: str = Field(min_length=1, max_length=4000)


@router.get("/borrowers")
def borrowers(user: UserContext = Depends(get_current_user)) -> list[dict]:
    return governed.list_borrowers(user)


@router.get("/borrowers/{borrower_id}/covenants")
def borrower_covenants(borrower_id: str, user: UserContext = Depends(get_current_user)) -> dict:
    try:
        return governed.get_borrower_covenant_status(user, borrower_id)
    except NotFoundAntiOracle:
        raise HTTPException(404, ANTI_ORACLE_HTTP)


@router.post("/borrowers/{borrower_id}/stress-test")
def borrower_stress(borrower_id: str, body: StressBody, user: UserContext = Depends(rate_limited_user)) -> dict:
    try:
        return governed.run_covenant_stress_test(user, borrower_id, body.ebitda_shock_pct, body.rate_shock_bps)
    except NotFoundAntiOracle:
        raise HTTPException(404, ANTI_ORACLE_HTTP)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.get("/lakehouse/summary")
def lakehouse_summary(user: UserContext = Depends(get_current_user)) -> dict:
    return lh.lakehouse_summary()


@router.get("/lakehouse/{layer}/{table}")
def lakehouse_table(layer: str, table: str, limit: int = 50, user: UserContext = Depends(get_current_user)) -> dict:
    try:
        out = lh.get_table(user, layer, table, limit)
    except KeyError:
        raise HTTPException(404, ANTI_ORACLE_HTTP)
    db.audit(user, "lakehouse.read", f"{layer}.{table}", {"rows": out["row_count"]})
    return out


@router.post("/lakehouse/query")
def lakehouse_query(body: SqlBody, user: UserContext = Depends(rate_limited_user)) -> dict:
    try:
        out = lh.query(user, body.sql)
    except lh.SQLGuardError as e:
        db.audit(user, "lakehouse.query.REJECTED", "sql", {"sql": body.sql[:500], "reason": str(e)})
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"Query failed: {str(e)[:200]}")
    db.audit(user, "lakehouse.query", "sql", {"sql": body.sql[:500], "rows": out["row_count"]})
    return out


@router.post("/rag/debug")
def rag_debug(body: RagDebugBody, user: UserContext = Depends(rate_limited_user)) -> dict:
    from backend.app.rag.retriever import get_retriever

    out = get_retriever().debug(body.query, scope_desks(user), body.top_k)
    db.audit(user, "rag.debug", scrub_for_egress(body.query[:200]), {"naive": len(out["naive"]), "hybrid": len(out["hybrid"])})
    return out


def _ingest_job(job_id: str, text: str, filename: str, desk_code: str, doc_type: str, borrower_id: str | None) -> None:
    from backend.app.rag.retriever import get_retriever

    try:
        db.update_job(job_id, status="running", progress=2, detail={"message": "starting"})
        from pipelines.medallion_runner import ingest_document

        r = get_retriever()
        r.release()  # free the on-disk Qdrant lock so the pipeline can rebuild the index

        def cb(pct, msg=""):
            db.update_job(job_id, status="running", progress=int(pct * 0.95), detail={"message": msg})

        result = ingest_document(text, filename, desk_code, doc_type, borrower_id, progress_cb=cb)
        lh.refresh()
        r.reload()
        db.update_job(job_id, status="done", progress=100, detail={"message": "indexed", **(result or {})})
    except Exception as e:
        db.update_job(job_id, status="failed", detail={"message": f"{type(e).__name__}: {str(e)[:300]}"})


@router.post("/documents/upload", status_code=202)
async def upload_document(background: BackgroundTasks, file: UploadFile = File(...), desk_code: str = Form(...),
                          doc_type: str = Form(...), borrower_id: str | None = Form(None),
                          user: UserContext = Depends(rate_limited_user)) -> dict:
    if desk_code not in user.allowed_desks and not (desk_code == GLOBAL_POLICY and user.role == "COMPLIANCE_2LOD"):
        raise HTTPException(403, "You may only upload documents for your own desk(s).")
    if desk_code not in ALL_DESKS + [GLOBAL_POLICY] or doc_type not in DOC_TYPES:
        raise HTTPException(422, "Invalid desk_code or doc_type.")
    if borrower_id:
        try:
            from backend.app.security.rls import assert_borrower_access

            row = assert_borrower_access(user, borrower_id)
            if row.get("desk_code") != desk_code:
                raise NotFoundAntiOracle()
        except NotFoundAntiOracle:
            raise HTTPException(404, ANTI_ORACLE_HTTP)
    raw = await file.read()
    if len(raw) > 2_000_000:
        raise HTTPException(413, "File too large (max 2MB).")
    name = (file.filename or "upload.md").replace("\\", "/").split("/")[-1]
    if not name.lower().endswith((".md", ".txt")):
        raise HTTPException(415, "Only .md / .txt documents are supported in this prototype.")
    text = raw.decode("utf-8", errors="replace")
    # Server-side unique name: doc_id comes from the filename stem, so a client-chosen name could replace existing docs.
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", name.rsplit(".", 1)[0])[:40]
    stored = f"UPL-{desk_code}-{uuid.uuid4().hex[:8]}-{stem}.md"
    job_id = db.insert_job("document_upload", {"filename": stored, "original_filename": name, "desk_code": desk_code,
                                               "doc_type": doc_type, "borrower_id": borrower_id,
                                               "requested_by": user.user_id})
    db.audit(user, "documents.upload", stored, {"job_id": job_id, "desk_code": desk_code, "doc_type": doc_type})
    background.add_task(_ingest_job, job_id, text, stored, desk_code, doc_type, borrower_id)
    return {"job_id": job_id, "status": "queued"}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, user: UserContext = Depends(get_current_user)) -> dict:
    j = db.get_job(job_id)
    owner = (j or {}).get("detail_json") or {}
    privileged = user.role in ("COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER")
    if not j or not (privileged or (isinstance(owner, dict) and owner.get("requested_by") == user.user_id)):
        raise HTTPException(404, ANTI_ORACLE_HTTP)  # same answer for missing and not-yours
    return {"job_id": j["job_id"], "kind": j["kind"], "status": j["status"], "progress": j["progress"],
            "detail": j["detail_json"], "created_at": j["created_at"], "updated_at": j["updated_at"]}


@router.get("/audit")
def audit_log(limit: int = 100, user: UserContext = Depends(get_current_user)) -> list[dict]:
    if user.role not in ("COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER"):
        raise HTTPException(403, "Audit log is restricted to 2LOD Compliance and Credit Committee.")
    return db.list_audit(max(1, min(int(limit), 1000)))
