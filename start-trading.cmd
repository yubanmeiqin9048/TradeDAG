@echo off
setlocal
chcp 65001 >nul
set "python=%~dp0.venv\Scripts\python.exe"
if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\tradingworkbench-venv\Scripts\python.exe" set "python=%LOCALAPPDATA%\tradingworkbench-venv\Scripts\python.exe"
if not exist "%python%" echo 未找到工作台虚拟环境，请按项目说明准备依赖后再启动。
if not exist "%python%" exit /b 1
"%python%" -I -c "import sys; sys.exit(1) if sys.version_info < (3, 12) else None; import exchange_calendars, eltdx, fastapi, httpx2, pydantic, tzdata, uvicorn" >nul 2>&1
set "probe_result=%errorlevel%"
if not "%probe_result%"=="0" echo 项目虚拟环境不可用或缺少依赖，请准备 Python 3.12 或更新版本及项目运行依赖后再启动。
if not "%probe_result%"=="0" exit /b 1
"%python%" -X utf8 "%~dp0main.py" %*
exit /b %errorlevel%
