@echo off
setlocal
chcp 65001 >nul
set "exit_code=1"
set "python=%~dp0.venv\Scripts\python.exe"
if not exist "%python%" echo 未找到项目虚拟环境，请按项目说明在源码根目录准备 .venv 后再启动。
if not exist "%python%" goto failed
"%python%" -I -c "import sys; sys.exit(1) if sys.version_info < (3, 12) else None; import exchange_calendars, eltdx, fastapi, httpx2, pydantic, tzdata, uvicorn" >nul 2>&1
set "probe_result=%errorlevel%"
if not "%probe_result%"=="0" echo 项目虚拟环境不可用或缺少依赖，请准备 Python 3.12 或更新版本及项目运行依赖后再启动。
if not "%probe_result%"=="0" goto failed
"%python%" -X utf8 "%~dp0main.py" %*
set "exit_code=%errorlevel%"
if "%exit_code%"=="0" exit /b 0

:failed
echo.
echo 工作台未能正常运行，请查看上方错误信息。按任意键退出。
pause >nul
exit /b %exit_code%
