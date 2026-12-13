"""Pure-Python medallion transforms shared by the local runner and the Databricks notebooks.

No deltalake / settings / Spark imports here: the Databricks job syncs this module (plus chunker, scanner, scrubber
and covenant_math) into the workspace so Bronze -> Silver -> Gold produce identical rows in both runtimes.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from backend.app.tools.covenant_math import evaluate_covenants, to_jsonable
from pipelines.chunker import chunk_markdown
from pipelines.injection_scanner import scan
from pipelines.pii_scrubber import mask_tin, scrub

FISCAL_PERIOD = "Q3 FY2026"
AS_OF = date(2026, 9, 30)
INJECTION_FLAG_THRESHOLD = 0.5
ROLES = {"ANALYST_ENERGY": ["ENERGY_INFRA"], "ANALYST_HEALTHCARE": ["HEALTHCARE_LIFE_SCI"],
         "COMPLIANCE_2LOD": ["ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"],
         "CREDIT_COMMITTEE_APPROVER": ["ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"]}
ALL_DESKS = ROLES["COMPLIANCE_2LOD"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def doc_meta(stem: str, borrowers: dict) -> tuple[str, str, str | None]:
    if stem.startswith("POL-"):
        return "GLOBAL_POLICY", "POLICY", None
    bid = stem.split("_")[0]
    dt = "CREDIT_AGREEMENT" if "credit_agreement" in stem else "BORROWER_FILING"
    return borrowers[bid]["desk_code"], dt, bid


def process_document(doc_id: str, raw_text: str, desk_code: str, doc_type: str, borrower_id: str | None,
                     source_file: str | None = None) -> list[dict]:
    """Silver transform: chunk -> injection scan/sanitize -> PII scrub."""
    out = []
    for c in chunk_markdown(raw_text, doc_id):
        sc = scan(c["text"])
        text, n_pii = scrub(sc["sanitized_text"])
        c.update(text=text, borrower_id=borrower_id, desk_code=desk_code, doc_type=doc_type,
                 pii_redactions=n_pii, injection_risk=float(sc["risk_score"]),
                 injection_flagged=sc["risk_score"] >= INJECTION_FLAG_THRESHOLD,
                 injection_findings=json.dumps([f["type"] for f in sc["findings"]]),
                 source_file=source_file or f"{doc_id}.md", fiscal_period=FISCAL_PERIOD)
        out.append(c)
    return out


def silver_chunks(bronze_docs: list[dict], loans: dict) -> list[dict]:
    chunks: list[dict] = []
    for d in bronze_docs:
        desk, dtype, bid = doc_meta(d["doc_id"], loans)
        chunks += process_document(d["doc_id"], d["raw_text"], desk, dtype, bid, d.get("filename"))
    return chunks


def silver_master(loans: dict, bronze_docs: list[dict], watchlist: list[dict]) -> list[dict]:
    master = []
    for bid, r in loans.items():
        text = " ".join(d["raw_text"] for d in bronze_docs if d["doc_id"].startswith(bid)).lower()
        hits = [w["entity_name"] for w in watchlist if w.get("related_borrower_id") == bid
                and w["status"] == "ACTIVE_HIT" and w["entity_name"].lower() in text]
        master.append({
            "borrower_id": bid, "legal_name": r["legal_name"], "desk_code": r["desk_code"], "sector": r["sector"],
            "facility_name": r["facility_name"], "facility_size_m": float(r["facility_size_m"]),
            "smbc_commitment_m": float(r["smbc_commitment_m"]), "smbc_role": r["smbc_role"],
            "guarantor_name": r["guarantor_name"], "guarantor_tin_masked": mask_tin(r["guarantor_tin"]),
            "signatory_name": r["signatory_name"], "signatory_email_redacted": scrub(r["signatory_email"])[0],
            "signatory_phone_redacted": scrub(r["signatory_phone"])[0],
            "operating_account_redacted": scrub(r["operating_account_number"])[0],
            "internal_rating": r["internal_rating"], "maturity_date": r["maturity_date"],
            "accordion_available": bool(r["accordion_available"]),
            "aml_watchlist_flag": bool(hits), "aml_watchlist_entities": json.dumps(hits)})
    return master


def silver_financials(fins: list[dict]) -> list[dict]:
    return [{**dict(f.items()), **{c: float(f[c]) for c in f if c.endswith("_m")}} for f in fins]


def gold_status_rows(master: dict, fins: dict, rules: list[dict], computed_at: str | None = None) -> list[dict]:
    """Deterministic Decimal covenant mart (business rules live in covenant_math, never in an LLM)."""
    ts = computed_at or now_iso()
    rows = []
    for bid, m in master.items():
        f = fins[bid]
        res = evaluate_covenants(f, [r for r in rules if r["borrower_id"] == bid], AS_OF, aml_flag=m["aml_watchlist_flag"])
        res = to_jsonable(res)
        ra, nl = res["ratios"], next((c for c in res["checks"] if c["metric"] == "net_leverage"), None)
        ns = res["next_stepdown"] or {}
        rows.append({
            "borrower_id": bid, "legal_name": m["legal_name"], "desk_code": m["desk_code"], "sector": m["sector"],
            "fiscal_period": FISCAL_PERIOD, "as_of_date": AS_OF.isoformat(), "smbc_commitment_m": m["smbc_commitment_m"],
            "total_debt_m": f["total_debt_m"], "cash_m": f["cash_m"], "ebitda_m": f["ebitda_m"], "net_debt_m": ra["net_debt"],
            "net_leverage": ra["net_leverage"], "interest_coverage": ra["interest_coverage"],
            "liquidity": ra["liquidity"], "dscr": ra["dscr"],
            "net_leverage_cap": nl["threshold"] if nl else None, "net_leverage_headroom": nl["headroom"] if nl else None,
            "status": res["status"], "equity_cure_required_m": res["equity_cure_required"],
            "next_stepdown_date": ns.get("date"), "next_stepdown_cap": ns.get("cap"),
            "projected_net_leverage": ns.get("projected_net_leverage"), "projected_headroom": ns.get("projected_headroom"),
            "projected_breach": bool(ns.get("projected_breach", False)), "aml_flag": m["aml_watchlist_flag"],
            "requires_hitl_escalation": res["requires_hitl_escalation"], "checks_json": json.dumps(res["checks"]),
            "computed_at": ts})
    return rows


def gold_entitlement_rows() -> list[dict]:
    ent = []
    for role, desks in ROLES.items():
        for desk in ALL_DESKS + ["GLOBAL_POLICY"]:
            ok = desk in desks or desk == "GLOBAL_POLICY"
            ent.append({"role": role, "desk_code": desk, "can_read": ok,
                        "can_approve_hitl": role == "CREDIT_COMMITTEE_APPROVER", "max_rows_per_query": 50,
                        "pii_unmasked": False})
    return ent
