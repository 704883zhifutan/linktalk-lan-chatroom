@echo off
chcp 65001 >nul
title LinkTalk · 打开聊天室
cd /d "%~dp0"
rem 自动寻找本机/局域网内正在运行的服务端，端口顺延也能打开正确地址。
call "%~dp0加入聊天室.bat"
