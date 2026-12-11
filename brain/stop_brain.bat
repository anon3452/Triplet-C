@echo off
REM Stops every service started by start_brain.bat (process ids in ..\logs\services\pids.txt).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0brain_services.ps1" stop
