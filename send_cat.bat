@echo off
title Force Send Cat
cd /d "%~dp0"
echo ==========================================
echo Force Sending 'cat' to Target Channel...
echo ==========================================
.\venv\Scripts\python.exe send_cat.py
pause
