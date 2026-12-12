from fastapi import APIRouter

from backend.app.api import routes_auth, routes_chat, routes_evals, routes_lakehouse, routes_mcp

api_router = APIRouter(prefix="/api/v1")
for _r in (routes_auth.router, routes_chat.router, routes_lakehouse.router, routes_evals.router, routes_mcp.router):
    api_router.include_router(_r)
