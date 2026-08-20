@echo off
if not exist "%~dp0backend\.venv\Scripts\python.exe" (
  echo Python virtual environment was not found.
  echo Run the backend setup steps in README.md first.
  exit /b 1
)
cd /d %~dp0frontend
call npm run build
if errorlevel 1 exit /b 1
cd /d %~dp0backend
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8100
