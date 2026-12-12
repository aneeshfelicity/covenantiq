# Starts API :8000, MCP :8001, MLflow :5000 and the Next.js UI :3000, each in its own window.
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$node = "C:\Users\anees\tools\node"
$pathPrefix = if (-not (Get-Command node -ErrorAction SilentlyContinue) -and (Test-Path $node)) { "`$env:Path = '$node;' + `$env:Path; " } else { "" }
function Start-Svc($title, $cmd, $dir = $root) {
  Start-Process powershell -WorkingDirectory $dir -ArgumentList "-NoExit", "-Command", "`$Host.UI.RawUI.WindowTitle='$title'; $pathPrefix$cmd"
}
Start-Svc "CovenantIQ API"    "& '$py' -m uvicorn backend.app.main:app --port 8000"
Start-Svc "CovenantIQ MCP"    "& '$py' -m mcp_server.server"
Start-Svc "CovenantIQ MLflow" "& '$py' -m mlflow ui --backend-store-uri sqlite:///data/mlflow.db --port 5000"
Start-Svc "CovenantIQ Web"    "npm run dev" (Join-Path $root "frontend")
Write-Host "UI http://localhost:3000 | API http://localhost:8000/docs | MCP http://127.0.0.1:8001/mcp | MLflow http://localhost:5000"
