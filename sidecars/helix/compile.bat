@echo off
setlocal
cd /d "%~dp0..\.." || exit /b 1
set "PYTHON_BIN=python"
if exist "venv\Scripts\python.exe" set "PYTHON_BIN=venv\Scripts\python.exe"
"%PYTHON_BIN%" -m sidecars.helix.compile
exit /b %ERRORLEVEL%
