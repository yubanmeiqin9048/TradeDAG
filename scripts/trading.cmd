@echo off
setlocal
set "PYTHONPATH=%~dp0app"
"%~dp0python\python.exe" -m trading %*
endlocal
