@echo off
title Cat Catcher ^& CATaLOG Dashboard
cd /d "%~dp0"
echo ==========================================
echo Starting Cat Catcher Bot ^& Dashboard...
echo ==========================================
.\venv\Scripts\python.exe bot.py
pause
