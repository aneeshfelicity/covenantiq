"""Sync + async clients for the CovenantIQ REST API."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx

from .exceptions import CovenantIQAuthError, CovenantIQError, CovenantIQNotFound
from .models import ChatResponse, Persona

PREFIX = "/api/v1"


def _check(resp: httpx.Response) -> Any:
    if resp.status_code == 404:
        raise CovenantIQNotFound("Resource not found or not accessible.", 404)
    if resp.status_code in (401, 403):
        raise CovenantIQAuthError(resp.text, resp.status_code)
    if resp.status_code >= 400:
        raise CovenantIQError(resp.text, resp.status_code)
    return resp.json()


def _sse_lines(lines) -> Iterator[tuple[str, Any]]:
    event, data = "message", []
    for line in lines:
        if line == "" or line == "\r":
            if data:
                raw = "\n".join(data)
                try:
                    yield event, json.loads(raw)
                except ValueError:
                    yield event, raw
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip() if line[5:6] == " " else line[5:])
    if data:
        raw = "\n".join(data)
        try:
            yield event, json.loads(raw)
        except ValueError:
            yield event, raw


class _Base:
    def __init__(self, base_url: str = "http://localhost:8000", token: str | None = None, persona: str | None = None,
                 timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.persona = persona
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    @staticmethod
    def _chat_body(message, thread_id, ab_config):
        body: dict[str, Any] = {"message": message}
        if thread_id:
            body["thread_id"] = thread_id
        if ab_config:
            body["ab_config"] = ab_config
        return body


class CovenantIQClient(_Base):
    """Synchronous client. Pass `http_client` (e.g. FastAPI TestClient) to inject a transport."""

    def __init__(self, base_url="http://localhost:8000", token=None, persona=None, timeout=30.0,
                 http_client: httpx.Client | None = None):
        super().__init__(base_url, token, persona, timeout)
        self._http = http_client or httpx.Client(timeout=timeout)
        self._owns = http_client is None
        if persona and not token:
            self.login(persona)

    def close(self) -> None:
        if self._owns:
            self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{PREFIX}{path}"

    def _req(self, method: str, path: str, **kw) -> Any:
        return _check(self._http.request(method, self._url(path), headers=self._headers(), **kw))

    def login(self, persona_id: str) -> Persona:
        data = _check(self._http.post(self._url("/auth/switch-persona"), json={"persona_id": persona_id}))
        self.token, self.persona = data["token"], persona_id
        return Persona(**data["persona"])

    def personas(self) -> list[Persona]:
        return [Persona(**p) for p in self._req("GET", "/auth/personas")]

    def list_borrowers(self) -> list[dict]:
        return self._req("GET", "/borrowers")

    def get_covenant_status(self, borrower_id: str) -> dict:
        return self._req("GET", f"/borrowers/{borrower_id}/covenants")

    def run_stress_test(self, borrower_id: str, ebitda_shock_pct: float, rate_shock_bps: int) -> dict:
        return self._req("POST", f"/borrowers/{borrower_id}/stress-test",
                         json={"ebitda_shock_pct": ebitda_shock_pct, "rate_shock_bps": rate_shock_bps})

    def chat(self, message: str, thread_id: str | None = None, ab_config: dict | None = None) -> ChatResponse:
        return ChatResponse(**self._req("POST", "/chat/sync", json=self._chat_body(message, thread_id, ab_config),
                                        timeout=max(self.timeout, 120)))

    def stream_chat(self, message: str, thread_id: str | None = None,
                    ab_config: dict | None = None) -> Iterator[tuple[str, Any]]:
        with self._http.stream("POST", self._url("/chat"), headers=self._headers(),
                               json=self._chat_body(message, thread_id, ab_config)) as r:
            if r.status_code >= 400:
                r.read()
                _check(r)
            yield from _sse_lines(r.iter_lines())

    def search_policies(self, query: str, top_k: int = 5) -> dict:
        return self._req("POST", "/rag/debug", json={"query": query, "top_k": top_k})

    def decide_hitl(self, approval_id: str, decision: str, comment: str = "") -> dict:
        return self._req("POST", f"/hitl/{approval_id}/decide", json={"decision": decision, "comment": comment})


class AsyncCovenantIQClient(_Base):
    def __init__(self, base_url="http://localhost:8000", token=None, persona=None, timeout=30.0,
                 http_client: httpx.AsyncClient | None = None):
        super().__init__(base_url, token, persona, timeout)
        self._http = http_client or httpx.AsyncClient(timeout=timeout)
        self._owns = http_client is None

    async def aclose(self) -> None:
        if self._owns:
            await self._http.aclose()

    async def __aenter__(self):
        if self.persona and not self.token:
            await self.login(self.persona)
        return self

    async def __aexit__(self, *a):
        await self.aclose()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{PREFIX}{path}"

    async def _req(self, method: str, path: str, **kw) -> Any:
        return _check(await self._http.request(method, self._url(path), headers=self._headers(), **kw))

    async def login(self, persona_id: str) -> Persona:
        data = _check(await self._http.post(self._url("/auth/switch-persona"), json={"persona_id": persona_id}))
        self.token, self.persona = data["token"], persona_id
        return Persona(**data["persona"])

    async def personas(self) -> list[Persona]:
        return [Persona(**p) for p in await self._req("GET", "/auth/personas")]

    async def list_borrowers(self) -> list[dict]:
        return await self._req("GET", "/borrowers")

    async def get_covenant_status(self, borrower_id: str) -> dict:
        return await self._req("GET", f"/borrowers/{borrower_id}/covenants")

    async def run_stress_test(self, borrower_id: str, ebitda_shock_pct: float, rate_shock_bps: int) -> dict:
        return await self._req("POST", f"/borrowers/{borrower_id}/stress-test",
                               json={"ebitda_shock_pct": ebitda_shock_pct, "rate_shock_bps": rate_shock_bps})

    async def chat(self, message: str, thread_id: str | None = None, ab_config: dict | None = None) -> ChatResponse:
        return ChatResponse(**await self._req("POST", "/chat/sync", json=self._chat_body(message, thread_id, ab_config),
                                              timeout=max(self.timeout, 120)))

    async def stream_chat(self, message: str, thread_id: str | None = None,
                          ab_config: dict | None = None) -> AsyncIterator[tuple[str, Any]]:
        async with self._http.stream("POST", self._url("/chat"), headers=self._headers(),
                                     json=self._chat_body(message, thread_id, ab_config)) as r:
            if r.status_code >= 400:
                await r.aread()
                _check(r)
            event, data = "message", []
            async for line in r.aiter_lines():
                if line == "":
                    if data:
                        raw = "\n".join(data)
                        try:
                            yield event, json.loads(raw)
                        except ValueError:
                            yield event, raw
                    event, data = "message", []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())

    async def search_policies(self, query: str, top_k: int = 5) -> dict:
        return await self._req("POST", "/rag/debug", json={"query": query, "top_k": top_k})

    async def decide_hitl(self, approval_id: str, decision: str, comment: str = "") -> dict:
        return await self._req("POST", f"/hitl/{approval_id}/decide", json={"decision": decision, "comment": comment})
