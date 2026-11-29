@echo off
chcp 65001 >nul
title LinkTalk 启动诊断
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

echo ============================================================
echo   LinkTalk 启动诊断
echo ============================================================
echo.
echo [1] 目录
echo      %~dp0
echo.
echo [2] 系统
ver
echo.
echo [3] Python 检测
where py 2>nul
where python 2>nul
echo.
py -3 --version 2>nul
python --version 2>nul
echo.

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=py -3"
if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [结论] 没有找到 Python 3.10+。请安装 Python 并勾选 Add Python to PATH。
    goto :end
)
for /f "delims=" %%V in ('%PY_CMD% -c "import sys,platform; print(platform.python_version(), platform.architecture()[0])"') do set "PY_INFO=%%V"
echo [4] 可用 Python：%PY_CMD%  %PY_INFO%
echo.

echo [5] 依赖自检
%PY_CMD% -c "import http.server,sqlite3,threading,json,ssl; print('  标准库 OK'); import sqlite3; print('  SQLite', sqlite3.sqlite_version)"
echo.

echo [6] 配置文件
if exist config.json (
    %PY_CMD% -c "import json; c=json.load(open('config.json',encoding='utf-8')); a=c.get('ai',{}); k=a.get('api_key',''); print('  JSON 合法'); print('  AI enabled:', a.get('enabled')); print('  model:', a.get('model')); print('  API Key:', ('已填写，长度 '+str(len(k))) if k else '未填写（将使用离线规则引擎）')"
) else (
    echo   没有 config.json，将使用默认配置。
)
echo.

echo [7] 端口占用（8080 / 8000 / 8888 / 9000 / 9090）
netstat -ano | findstr /r /c:":8080 .*LISTENING" /c:":8000 .*LISTENING" /c:":8888 .*LISTENING" /c:":9000 .*LISTENING" /c:":9090 .*LISTENING"
if errorlevel 1 echo   以上端口均空闲。
echo.

echo [8] 当前是否已有服务在运行
%PY_CMD% -c "import urllib.request,json; d=json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=2)); print('  已在运行:', d.get('app'), d.get('version'), '端口', d.get('port'))" 2>nul
if errorlevel 1 echo   8080 上没有检测到 LinkTalk 服务。
echo.
echo [9] 建议
echo   - 必须先把压缩包完整解压，再双击“启动服务端.bat”。
echo   - 若双击后窗口一闪而过，请在本窗口上方查看 [3]/[5]/[6] 的报错。
echo   - 若 Windows 弹出防火墙提示，请勾选“专用网络”并允许访问。
echo   - 其他电脑加入：双击“加入聊天室.bat”，会自动寻找本机 IP。
echo.
:end
echo 按任意键关闭……
pause >nul
