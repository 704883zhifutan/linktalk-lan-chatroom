@echo off
chcp 65001 >nul
title LinkTalk 数据库查看
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [提示] 未找到 Python，但可以直接打开已生成好的报告：
    echo        ..\02_文档\数据库查看报告.html
    if exist "..\02_文档\数据库查看报告.html" start "" "..\02_文档\数据库查看报告.html"
    pause
    exit /b 0
)

%PY_CMD% db_view.py
if exist "..\02_文档\数据库查看报告.html" start "" "..\02_文档\数据库查看报告.html"
echo.
echo 已生成并打开 02_文档\数据库查看报告.html
pause
