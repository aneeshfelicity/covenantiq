"""Central settings for CovenantIQ (synthetic-data prototype)."""
from __future__ import annotations

from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
# Well-known dev secrets (in source / .env.example). Fine for the local demo, never for a shared deployment.
DEV_JWT_SECRETS = {"", "dev-only-secret-change-me-covenantiq", "dev-only-change-me-covenantiq-hs256-secret"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(ROOT / ".env"), extra="ignore")

    root: Path = ROOT
    data_dir: Path = ROOT / "data"
    raw_feeds: Path = ROOT / "data" / "raw" / "feeds"
    raw_docs: Path = ROOT / "data" / "raw" / "docs"
    delta_dir: Path = ROOT / "data" / "delta"
    qdrant_path: Path = ROOT / "data" / "qdrant"
    qdrant_collection: str = "covenantiq_gold_chunks"
    bm25_path: Path = ROOT / "data" / "bm25.pkl"
    embeddings_path: Path = ROOT / "data" / "embeddings.npy"
    embedding_ids_path: Path = ROOT / "data" / "embedding_ids.json"
    index_meta_path: Path = ROOT / "data" / "index_meta.json"
    sqlite_path: Path = ROOT / "data" / "covenantiq.db"
    checkpoint_path: Path = ROOT / "data" / "checkpoints.db"
    mlflow_uri: str = "sqlite:///data/mlflow.db"

    jwt_secret: str = "dev-only-secret-change-me-covenantiq"
    deployment_mode: str = "local"
    llm_mode: str = "auto"  # auto | mock | live
    model_primary: str = "gpt-4o-mini"
    model_secondary: str = "claude-3-5-haiku-20241022"
    model_fallback: str = "ollama/llama3.1"

    openai_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    api_port: int = 8000
    mcp_port: int = 8001

    @model_validator(mode="after")
    def _refuse_dev_secret_outside_local(self):
        if self.deployment_mode != "local" and self.jwt_secret in DEV_JWT_SECRETS:
            raise ValueError("JWT_SECRET must be set to a real secret when DEPLOYMENT_MODE is not 'local'.")
        if not self.jwt_secret:
            self.jwt_secret = "dev-only-secret-change-me-covenantiq"
        return self

    @property
    def has_llm_key(self) -> bool:
        return bool(self.openai_api_key or self.anthropic_api_key or self.gemini_api_key)

    @property
    def effective_llm_mode(self) -> str:
        return "live" if self.has_llm_key and self.llm_mode != "mock" else "mock"


settings = Settings()


def delta_path(layer: str, table: str) -> Path:
    return settings.delta_dir / layer / table
