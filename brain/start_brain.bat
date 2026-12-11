@echo off
REM City Brain on Windows: every service starts hidden (no console windows), output in ..\logs\services\.
REM   start_brain.bat                   mock city: orchestrator, the three axis engines, control center (8765)
REM   start_brain.bat --live            the Triplet C Twin (settings in ..\.env, secrets in ..\secrets\)
REM   start_brain.bat --live --mock-guardian --with-mock
REM                                     live with the built-in Guardian stand-in, plus a mock-only Brain (8766)
REM stop_brain.bat stops everything. The services themselves are in brain_services.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0brain_services.ps1" start %*
if not errorlevel 1 start "" "http://localhost:8765"
