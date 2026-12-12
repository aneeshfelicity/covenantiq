# CovenantIQ MCP server

Four governed tools (`search_credit_policies`, `get_borrower_covenant_status`, `run_covenant_stress_test`,
`draft_credit_memo_section`) wrapping the same service layer as REST and the agents (RLS, audit log, anti-oracle).

```bash
python -m mcp_server.server            # streamable HTTP  http://127.0.0.1:8001/mcp
python -m mcp_server.server --stdio    # Claude Desktop / VS Code
```

Identity: `token` tool argument, else `COVENANTIQ_TOKEN`, else `COVENANTIQ_PERSONA` (default `maya`).
The `COVENANTIQ_PERSONA` fallback works only in `--stdio` mode; the HTTP server rejects calls without a valid token
(get one from `POST /api/v1/auth/switch-persona` in local mode).

Claude Desktop: copy `claude_desktop_config.example.json` into your Claude config.

VS Code (`.vscode/mcp.json`):

```json
{
  "servers": {
    "smbc-covenantiq": {
      "type": "stdio",
      "command": "${workspaceFolder}/.venv/Scripts/python.exe",
      "args": ["-m", "mcp_server.server", "--stdio"],
      "env": { "COVENANTIQ_PERSONA": "maya" }
    }
  }
}
```
