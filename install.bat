@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 牧濑红莉栖 自动安装

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 自动安装
echo ================================================
echo.

REM ---- 第 1 步：没有 Python 就自动装 ----
python --version >nul 2>nul
if errorlevel 1 goto install_python

REM ---- 第 2 步：没有 Node.js 就自动装 ----
node --version >nul 2>nul
if errorlevel 1 goto install_node

REM ---- 第 3 步：都齐了，装依赖 ----
echo [3/3] Python 和 Node.js 都已就绪，开始安装依赖（pip + npm）...
echo.
python install.py
echo.
echo ================================================
echo   全部完成。启动桌面窗口：app\start.cmd
echo ================================================
goto done

:install_python
echo [1/3] 未检测到 Python，正在自动安装 Python 3.12 ...
winget install --id Python.Python.3.12 -e --accept-package-agreements --accept-source-agreements
echo.
echo 已安装。请【重新双击 install.bat】继续（刚装的程序 PATH 还没生效）。
goto done

:install_node
echo [2/3] 未检测到 Node.js，正在自动安装 Node.js LTS ...
winget install --id OpenJS.NodeJS.LTS -e --accept-package-agreements --accept-source-agreements
echo.
echo 已安装。请【重新双击 install.bat】继续（刚装的程序 PATH 还没生效）。
goto done

:done
echo.
pause
