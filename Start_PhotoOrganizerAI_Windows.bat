@echo off
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
  start "" "http://127.0.0.1:8080"
  venv\Scripts\python.exe web_app.py --host 0.0.0.0 --port 8080
) else (
  start "" "http://127.0.0.1:8080"
  python web_app.py --host 0.0.0.0 --port 8080
)
