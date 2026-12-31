@echo off
setlocal
cd /d "%~dp0.."
set "PROFILE=%~1"
if "%PROFILE%"=="" set "PROFILE=config\example.json"
python -m screenpass.workflow --config "%PROFILE%" start
if errorlevel 1 pause
endlocal
