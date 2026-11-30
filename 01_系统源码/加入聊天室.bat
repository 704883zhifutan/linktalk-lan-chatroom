@echo off
chcp 65001 >nul
title LinkTalk 局域网聊天室 · 自动加入
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

echo ============================================================
echo   LinkTalk 局域网聊天室 · 自动加入
echo   正在局域网内寻找服务端，请稍候……
echo ============================================================
echo.

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [提示] 这台电脑没有安装 Python。
    echo        作为客户端不需要安装 Python，用浏览器就能加入。
    echo.
    call :manual
    exit /b 0
)

%PY_CMD% join.py %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (
    echo 已尝试打开浏览器。若未自动打开，请复制上面的地址手动访问。
) else (
    echo 没有自动找到服务端。
    call :manual
)
echo 按任意键关闭此窗口……
pause >nul
exit /b %RC%

:manual
echo.
echo [手动加入] 请输入服务端地址，直接回车取消。
echo 地址示例：http://10.201.53.86:8080/
set /p "URL=服务端地址: "
if not defined URL exit /b 0
if not "%URL:~0,4%"=="http" set "URL=http://%URL%"
start "" "%URL%"
exit /b 0
