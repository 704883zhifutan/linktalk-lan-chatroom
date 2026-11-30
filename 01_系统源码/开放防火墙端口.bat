@echo off
chcp 65001 >nul
title LinkTalk 防火墙放行
cd /d "%~dp0"

net session >nul 2>&1
if not "%errorlevel%"=="0" (
    echo 正在请求管理员权限，请在弹窗中点“是”…
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   为 LinkTalk 放行 Windows 防火墙端口
echo   TCP 8080  ：网页与接口
echo   UDP 47820 ：另一台电脑自动发现
echo ============================================================
echo.

netsh advfirewall firewall delete rule name="LinkTalk TCP 8080" >nul 2>&1
netsh advfirewall firewall add rule name="LinkTalk TCP 8080" dir=in action=allow protocol=TCP localport=8080 profile=any
netsh advfirewall firewall delete rule name="LinkTalk UDP 47820" >nul 2>&1
netsh advfirewall firewall add rule name="LinkTalk UDP 47820" dir=in action=allow protocol=UDP localport=47820 profile=any

echo.
echo 已放行。若另一台电脑仍连不上，请检查：
echo   1. 两台电脑是否在同一 Wi-Fi / 同一局域网；
echo   2. 路由器或校园网是否开启了“AP 隔离/客户端隔离”；
echo   3. 服务端窗口是否仍在运行；
echo   4. 可直接用浏览器访问服务端窗口里显示的局域网地址。
echo.
pause
