@echo off
setlocal
set "PYTHONPATH=%~dp0app"
"%~dp0python\python.exe" -m cli %*
set "result=%errorlevel%"
endlocal & exit /b %result%
