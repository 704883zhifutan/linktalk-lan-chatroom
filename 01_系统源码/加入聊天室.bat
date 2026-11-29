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
    echo [错误] 未找到 Python 3.10 及以上版本。
    echo        请先安装 Python，并在安装时勾选 "Add Python to PATH"。
    echo.
    pause
    exit /b 1
)

%PY_CMD% join.py %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (
    echo 已尝试打开浏览器。若未自动打开，请复制上面的地址手动访问。
) else (
    echo 没有加入成功，请按上面的提示检查网络或防火墙。
)
echo 按任意键关闭此窗口……
pause >nul
exit /b %RC%
