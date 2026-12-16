@echo off
cd /d "%~dp0"
if not exist ".env" (
    echo .env not found. Running setup wizard first...
    ".venv\Scripts\python.exe" setup_wizard.py
)
echo Starting PocketBridge...
".venv\Scripts\python.exe" -m pocket_bridge
pause
