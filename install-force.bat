@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 牧濑红莉栖 强制全新安装

set "PY_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
set "NODE_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-x64.msi"
set "PY_HOME=%LOCALAPPDATA%\Programs\Python\Python312"
set "NODE_HOME=C:\Program Files\nodejs"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 强制全新安装
echo   （跳过检测，强制重装所有环境）
echo ================================================
echo.

echo [1/4] 下载并强制重装 Python 3.12 ...
curl -L --retry 2 -o "%TEMP%\python-3.12.10-amd64.exe" "%PY_URL%"
if errorlevel 1 goto fail
"%TEMP%\python-3.12.10-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0

echo.
echo [2/4] 下载并强制重装 Node.js LTS（弹窗请点"是"）...
curl -L --retry 2 -o "%TEMP%\node-v20.18.0-x64.msi" "%NODE_URL%"
if errorlevel 1 goto fail
start /wait msiexec /i "%TEMP%\node-v20.18.0-x64.msi" /quiet /norestart

echo.
echo [3/4] 清空旧依赖（.venv 和 node_modules）...
if exist ".venv" rmdir /s /q ".venv"
if exist "app\node_modules" rmdir /s /q "app\node_modules"

set "PATH=%PY_HOME%;%PY_HOME%\Scripts;%NODE_HOME%;%PATH%"

echo.
echo [4/4] 全新安装依赖（pip + npm）...
echo.
python install.py

echo.
echo ================================================
echo   全部完成。启动桌面窗口：app\start.cmd
echo ================================================
goto done

:fail
echo.
echo [错误] 下载失败，请检查网络后重新双击本文件。

:done
echo.
pause
