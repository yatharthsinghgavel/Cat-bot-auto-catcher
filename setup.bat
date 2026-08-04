@echo off
title Cat Bot - First Time Setup
cd /d "%~dp0"
echo ==========================================
echo Cat Bot Auto-Catcher - First Time Setup
echo ==========================================
echo.
echo Creating Python virtual environment...
python -m venv venv
echo.
echo Installing dependencies...
.\venv\Scripts\pip install -r requirements.txt
echo.
echo ==========================================
echo Setup complete! Run run.bat to start.
echo ==========================================
pause
