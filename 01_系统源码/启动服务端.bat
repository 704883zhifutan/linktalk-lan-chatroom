@echo off
chcp 65001 >nul
title LinkTalk 局域网聊天室 · 服务端
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1

echo ============================================================
echo   LinkTalk 局域网聊天室 · 全栈版  v2.1
echo   正在启动服务端，请稍候……
echo ============================================================
echo.

if not exist "server.py" (
    echo [错误] 当前目录没有 server.py。
    echo        请确认压缩包已经完整解压，而不是直接在压缩软件里双击。
    echo.
    pause
    exit /b 1
)

echo %~dp0 | findstr /i /c:"\Temp\" /c:"Rar$" /c:"7z$" >nul
if not errorlevel 1 (
    echo [提醒] 看起来你正在压缩包的临时目录里运行。
    echo        请先把整个文件夹解压到桌面或 D 盘，再双击“启动服务端.bat”。
    echo.
    pause
    exit /b 1
)

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [错误] 未找到可用的 Python 3.10 及以上版本。
    echo.
    echo   解决办法：
    echo   1. 到 python.org 下载 Python 3.12 或 3.13；
    echo   2. 安装时务必勾选 "Add Python to PATH"；
    echo   3. 装好后重新双击本文件。
    echo.
    echo   如果已经安装但仍报错，请双击“启动诊断.bat”查看详细信息。
    echo.
    pause
    exit /b 1
)

for /f "delims=" %%V in ('%PY_CMD% -c "import platform; print(platform.python_version())"') do set "PY_VER=%%V"
echo [环境] Python %PY_VER%
echo [目录] %~dp0
echo.

%PY_CMD% -u server.py %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
    echo [服务异常退出] 退出码 %RC%
    echo 请把上面的错误信息截图，或运行“启动诊断.bat”。
) else (
    echo 服务已停止。
)
echo 按任意键关闭窗口……
pause >nul
exit /b %RC%
