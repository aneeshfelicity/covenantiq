"""SMBC CovenantIQ API (independent portfolio prototype; synthetic data; not affiliated with SMBC)."""
from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from backend.app.api import api_router
from backend.app.config import delta_path, settings
from backend.app.db.sqlite import init_db
from backend.app.llm.gateway import llm_mode
from backend.app.observability import init_observability
from backend.app.security.rls import ANTI_ORACLE_HTTP, NotFoundAntiOracle

log = logging.getLogger("covenantiq")


def _embedding_backend() -> str | None:
    try:
        from backend.app.rag.retriever import Retriever

        if Retriever._instance is not None:
            return Retriever._instance.embedding_backend
        return json.loads(settings.index_meta_path.read_text()).get("embedding_backend")
    except Exception:
        return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if not delta_path("gold", "gold_borrower_covenant_status").exists():
        try:
            from pipelines.seed import main as seed_main

            log.warning("Gold layer missing - seeding synthetic lakehouse")
            seed_main()
        except Exception as e:
            log.error("Auto-seed failed: %s", e)
    try:
        from backend.app.rag.retriever import get_retriever

        get_retriever().warm()
    except Exception as e:
        log.error("Retriever warm-up failed: %s", e)
    init_observability()
    yield
    try:
        from backend.app.agents.graph import close_graph

        await close_graph()
    except Exception:
        pass


app = FastAPI(title="SMBC CovenantIQ API", version="0.1.0", lifespan=lifespan,
              description="Governed multi-agent corporate-credit covenant workbench. Independent portfolio prototype "
                          "on synthetic data; not affiliated with or endorsed by SMBC.")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(NotFoundAntiOracle)
async def _anti_oracle(_: Request, __: NotFoundAntiOracle):
    return JSONResponse(status_code=404, content={"detail": ANTI_ORACLE_HTTP})


def _health() -> dict:
    return {"status": "ok", "deployment_mode": settings.deployment_mode, "llm_mode": llm_mode(),
            "embedding_backend": _embedding_backend()}


@app.get("/health", tags=["health"])
def health_root() -> dict:
    return _health()


@app.get("/api/v1/health", tags=["health"])
def health_v1() -> dict:
    return _health()


app.include_router(api_router)
