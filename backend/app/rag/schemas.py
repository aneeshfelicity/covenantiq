from __future__ import annotations

from pydantic import BaseModel, Field


class Hit(BaseModel):
    rank: int
    chunk_id: str
    doc_id: str
    section_path: str = ""
    desk_code: str = ""
    doc_type: str = ""
    borrower_id: str | None = None
    page_num: int | None = None
    dense_score: float | None = None
    bm25_score: float | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    snippet: str = ""
    text: str = Field(default="", exclude=False)
    injection_flagged: bool = False

    def public(self) -> dict:
        d = self.model_dump()
        d.pop("text", None)
        return d


class Citation(BaseModel):
    n: int
    chunk_id: str = ""
    doc_id: str
    section_path: str = ""
    page_num: int | None = None
    snippet: str = ""
    score: float | None = None
    desk_code: str = ""

    @classmethod
    def from_hit(cls, n: int, h: Hit) -> Citation:
        score = h.rerank_score if h.rerank_score is not None else (h.rrf_score if h.rrf_score is not None else h.dense_score)
        return cls(n=n, chunk_id=h.chunk_id, doc_id=h.doc_id, section_path=h.section_path, page_num=h.page_num,
                   snippet=h.snippet, score=round(float(score), 4) if score is not None else None, desk_code=h.desk_code)


class RetrievalDebugTrace(BaseModel):
    query: str
    mode: str
    scope_desks: list[str]
    candidates_dense: int = 0
    candidates_bm25: int = 0
    reranker: str = ""
    embedding_backend: str = ""
    latency_ms: float = 0.0
    hits: list[Hit] = []
