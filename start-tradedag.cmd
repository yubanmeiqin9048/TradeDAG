@echo off
setlocal
chcp 65001 >nul
set "exit_code=1"
set "python=%~dp0.venv\Scripts\python.exe"
if not exist "%python%" echo 未找到项目虚拟环境，请按项目说明在源码根目录准备 .venv 后再启动。
if not exist "%python%" goto failed
"%python%" -I -S -c "import sys; sys.exit(sys.version_info < (3, 14))"
if errorlevel 1 (
    echo 项目虚拟环境不可用，请确认使用 Python 3.14 或更新版本。
    goto failed
)
set "TRADEDAG_LAUNCHER=1"
:run
"%python%" -X utf8 "%~dp0main.py" %*
set "exit_code=%errorlevel%"
if "%exit_code%"=="0" exit /b 0
if "%exit_code%"=="75" goto run

:failed
echo.
echo 工作台未能正常运行，请查看上方错误信息。按任意键退出。
pause >nul
exit /b %exit_code%
