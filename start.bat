@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title ETH 监控 · 策略台
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
if errorlevel 1 pause