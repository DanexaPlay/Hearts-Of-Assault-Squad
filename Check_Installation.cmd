@echo off
cd /d "%~dp0"
call "%~dp0Run_Python.cmd" -m bridge.cli doctor
set "BRIDGE_EXIT=%errorlevel%"
pause
exit /b %BRIDGE_EXIT%
