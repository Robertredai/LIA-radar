@echo off
setlocal
cd /d "%~dp0"
title LIA Radar - installera foretagsbevakning

if not exist "venv\Scripts\python.exe" (
  echo Starta LIA Radar minst en gang sa att Python-miljon och databasschema finns.
  pause
  exit /b 1
)

"venv\Scripts\python.exe" "%CD%\check_monitor_schema.py"
if errorlevel 1 (
  pause
  exit /b 1
)

schtasks /Create /SC DAILY /ST 08:00 /TN "LIA Radar - Foretagsbevakning" /TR "\"%CD%\Bevaka-Foretag.bat\"" /F /IT
if errorlevel 1 (
  echo Schemalaggningen misslyckades. Kontrollera Windows Task Scheduler.
  pause
  exit /b 1
)
echo Daglig foretagsbevakning installerad kl. 08:00.
echo Windows-notiser visas nar du ar inloggad. Resultaten finns ocksa i LIA Radar.
pause
