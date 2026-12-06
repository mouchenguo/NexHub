@echo off
setlocal
cd /d "%~dp0"
python run.py --host 127.0.0.1 --port 18000
if errorlevel 1 pause
