@echo off
rem ---------------------------------------------------------------------------
rem  Shamwari / FuelSense - one-click launcher
rem
rem  First run : creates .venv, installs the pinned packages, prepares the
rem              configuration, database, admin account and simulator device,
rem              then starts the server, a simulated sensor node and the browser.
rem  Later runs: checks that setup is intact and starts everything.
rem
rem  Options (start.bat --help for all): --no-sim  --port N  --local-only
rem            --no-browser  --setup-only  --repair  --reset-admin
rem
rem  This file only finds Python and creates .venv; tools\launcher.py does the rest.
rem  No parenthesised blocks or delayed expansion: both misbehave with some paths.
rem ---------------------------------------------------------------------------
setlocal EnableExtensions
title Shamwari - FuelSense
pushd "%~dp0" || goto :no_folder

set "VENV_DIR=%CD%\.venv"
set "VENV_PY=%CD%\.venv\Scripts\python.exe"
set "PY_CHECK=import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)"

echo.
echo   Shamwari - FuelSense monitoring system
echo   ======================================

if not exist "%VENV_PY%" goto :create_venv
"%VENV_PY%" -c "%PY_CHECK%" >nul 2>&1
if not errorlevel 1 goto :run
echo   [WARN] The virtual environment in .venv is broken or uses an unsupported Python; rebuilding it.
rmdir /s /q "%VENV_DIR%"
if exist "%VENV_DIR%" goto :venv_locked

:create_venv
call :find_python
if errorlevel 1 goto :no_python
echo   [....] Creating the virtual environment in .venv with: %PYTHON_CMD%
%PYTHON_CMD% -m venv "%VENV_DIR%"
if errorlevel 1 goto :venv_failed
if not exist "%VENV_PY%" goto :venv_failed

:run
"%VENV_PY%" "%CD%\tools\launcher.py" %*
set "RC=%ERRORLEVEL%"
popd
if "%RC%"=="0" exit /b 0
echo.
echo   Shamwari did not start cleanly (exit code %RC%). The messages above say why.
pause
exit /b %RC%

rem ---------------------------------------------------------------------------
:find_python
rem Prefer the Python launcher's exact versions, then whatever "python" is on PATH.
set "PYTHON_CMD="
for %%P in ("py -3.13" "py -3.12" "py -3.11" "python" "python3") do call :try_python %%P
if defined PYTHON_CMD exit /b 0
exit /b 1

:try_python
if defined PYTHON_CMD exit /b 0
%~1 -c "%PY_CHECK%" >nul 2>&1
if errorlevel 1 exit /b 0
set "PYTHON_CMD=%~1"
exit /b 0

rem ---------------------------------------------------------------------------
:no_python
echo   [FAIL] Python 3.11, 3.12 or 3.13 was not found.
echo          Install Python 3.13 from https://www.python.org/downloads/
echo          and tick "Add python.exe to PATH" in the installer.
echo          Then run start.bat again.
goto :fail

:venv_failed
echo   [FAIL] Could not create the virtual environment in .venv.
echo          Check that the project folder is writable and the disk has free space,
echo          then run start.bat again.
goto :fail

:venv_locked
echo   [FAIL] The old .venv folder could not be removed; a program is still using it.
echo          Close any running Shamwari windows, or delete the .venv folder by hand,
echo          then run start.bat again.
goto :fail

:no_folder
echo   [FAIL] Could not open the project folder "%~dp0".
pause
exit /b 1

:fail
popd
echo.
pause
exit /b 1
