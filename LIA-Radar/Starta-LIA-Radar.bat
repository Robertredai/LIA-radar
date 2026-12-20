@echo off
setlocal
if not exist "%~dp0Programfiler\run.py" goto missing_program
cd /d "%~dp0Programfiler"
title LIA Radar - startar

set "PYTHON_CMD="
where py >nul 2>nul
if not errorlevel 1 set "PYTHON_CMD=py -3"
if not defined PYTHON_CMD (
    where python >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
)

if not defined PYTHON_CMD (
    echo Python hittades inte.
    echo Installera Python 3.11 eller senare fran https://www.python.org/downloads/
    echo Kryssa i "Add python.exe to PATH" under installationen.
    echo Starta sedan den har filen igen.
    pause
    exit /b 1
)

if not exist "venv\Scripts\python.exe" (
    echo Skapar programmets miljo forsta gangen...
    %PYTHON_CMD% -m venv venv
    if errorlevel 1 goto setup_error
)

set "REQ_HASH="
set "OLD_REQ_HASH="
set "NEED_INSTALL=0"
for /f %%H in ('powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 requirements-windows.lock).Hash"') do set "REQ_HASH=%%H"
if not defined REQ_HASH goto setup_error
if not exist "venv\.lia_radar_ready" set "NEED_INSTALL=1"
if not exist "venv\.lia_radar_requirements.sha256" set "NEED_INSTALL=1"
if exist "venv\.lia_radar_requirements.sha256" for /f %%H in (venv\.lia_radar_requirements.sha256) do set "OLD_REQ_HASH=%%H"
if not "%REQ_HASH%"=="%OLD_REQ_HASH%" set "NEED_INSTALL=1"
if "%NEED_INSTALL%"=="1" goto install_dependencies
goto dependencies_ready

:install_dependencies
echo Installerar eller uppdaterar nodvandiga paket. Internetanslutning kravs...
if not exist "venv\.lia_radar_ready" (
    "venv\Scripts\python.exe" -m pip install --upgrade pip
    if errorlevel 1 goto setup_error
)
"venv\Scripts\python.exe" -m pip install --require-hashes -r requirements-windows.lock
if errorlevel 1 goto setup_error
> "venv\.lia_radar_ready" echo ready
> "venv\.lia_radar_requirements.sha256" echo %REQ_HASH%

:dependencies_ready

echo Startar LIA Radar...
set "HOST=127.0.0.1"
set "PORT=5000"
set "DEBUG=0"
start "LIA Radar - server" "%CD%\venv\Scripts\python.exe" "%CD%\run.py"

echo Vantar pa att programmet startar...
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5000"
echo.
echo LIA Radar oppnas i webblasaren.
echo Lat serverfonstret vara oppet medan du anvander programmet.
echo Stang serverfonstret for att avsluta LIA Radar.
exit /b 0

:setup_error
echo.
echo Installationen misslyckades. Kontrollera internetanslutningen och forsok igen.
pause
exit /b 1

:missing_program
echo Programmappen Programfiler saknas eller ar ofullstandig.
echo Packa upp hela ZIP-filen och starta den har filen igen.
pause
exit /b 1
