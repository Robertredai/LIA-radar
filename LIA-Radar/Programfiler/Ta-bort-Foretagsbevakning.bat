@echo off
setlocal
schtasks /Delete /TN "LIA Radar - Foretagsbevakning" /F
if errorlevel 1 echo Schemalagd bevakning kunde inte tas bort eller fanns inte.
if not errorlevel 1 echo Schemalagd bevakning har tagits bort.
pause
