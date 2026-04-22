@echo off
REM Starts the signal bot and dashboard, then opens the dashboard in your default browser.

cd /d "%~dp0"

REM Start the Telegram listener in its own window
start "Signal Bot" cmd /k python main.py

REM Start the dashboard server in its own window
start "Dashboard" cmd /k python -m uvicorn dashboard.server:app --host 127.0.0.1 --port 8000

REM Give uvicorn a moment to bind the port, then open the browser
timeout /t 3 /nobreak >nul
start "" http://127.0.0.1:8000

exit
