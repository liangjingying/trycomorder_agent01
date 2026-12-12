@echo off
setlocal
cd /d "%~dp0"
start "Agent API" cmd /k "cd /d backend && set AGENT_WORKER_MODE=external&& .venv\Scripts\python -m uvicorn app.main:app --reload --port 8000"
start "Agent Worker" cmd /k "cd /d backend && .venv\Scripts\python -m app.worker_main"
start "Agent Web" cmd /k "cd /d frontend && npm run dev"
start "" "http://localhost:5173"
endlocal
