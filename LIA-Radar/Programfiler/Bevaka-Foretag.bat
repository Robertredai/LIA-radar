@echo off
setlocal
cd /d "%~dp0"
set "DEBUG=0"
if not exist "venv\Scripts\python.exe" (
  echo LIA Radar-miljon saknas. Starta Starta-LIA-Radar.bat forst.
  exit /b 2
)
"venv\Scripts\python.exe" "%CD%\monitor_companies.py"
exit /b %errorlevel%
