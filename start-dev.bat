@echo off
if not exist "%~dp0backend\.venv\Scripts\python.exe" (
  echo Python virtual environment was not found.
  echo Run the backend setup steps in README.md first.
  exit /b 1
)
start "Experiment Backend" cmd /k "cd /d %~dp0backend && .venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8100"
start "Experiment Frontend" cmd /k "cd /d %~dp0frontend && npm run dev"
