@echo off
chcp 65001 >nul
cd /d "%~dp0"
title A股总市值与GDP匹配图 · 本地服务

echo ============================================
echo   A股总市值与GDP匹配图 - 本地服务
echo ============================================
echo.
echo   浏览器会自动打开。关掉本窗口即停止服务。
echo   页面上的「自动更新」开关需要本窗口开着才生效。
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 没找到 python。
    echo 请安装 Python 3，并在安装时勾选 "Add python.exe to PATH"。
    echo.
    pause
    exit /b 1
)

python serve_chart.py

echo.
echo 服务已停止。
pause
