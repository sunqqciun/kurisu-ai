@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   牧濑红莉栖 AI 助手 —— 安装程序
echo ============================================
echo.

REM 检查有没有可用的 Python（微软商店的"假 python"会在这里失败，正好被拦住）
python --version >nul 2>nul
if errorlevel 1 (
    echo [缺少] 未检测到可用的 Python。
    echo.
    echo 请先安装 Python 3.10 或更高版本：
    echo   1. 打开  https://www.python.org/downloads/
    echo   2. 下载安装，勾选 "Add Python to PATH"
    echo   3. 装好后重新双击本文件
    echo.
    pause
    exit /b 1
)

echo 正在运行安装程序...
echo.
python install.py

echo.
pause
