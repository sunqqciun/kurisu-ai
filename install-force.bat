@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 牧濑红莉栖 强制全新安装

set "PY_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
set "NODE_ZIP_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-win-x64.zip"
set "PY_DIR=%~dp0.python"
set "NODE_DIR=%~dp0.node\node-v20.18.0-win-x64"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 强制全新安装
echo   （跳过检测，强制重装所有环境到项目文件夹）
echo ================================================
echo.

echo [1/4] 重装 Python 3.12 到项目 .python ...
if exist "%~dp0.python" rmdir /s /q "%~dp0.python"
curl -L --retry 2 -o "%TEMP%\python-3.12.10-amd64.exe" "%PY_URL%"
if errorlevel 1 goto fail
"%TEMP%\python-3.12.10-amd64.exe" /quiet InstallAllUsers=0 TargetDir="%PY_DIR%" PrependPath=0 Include_test=0 Include_launcher=0

echo.
echo [2/4] 重装 Node.js 到项目 .node ...
if exist "%~dp0.node" rmdir /s /q "%~dp0.node"
curl -L --retry 2 -o "%TEMP%\node-v20.18.0-win-x64.zip" "%NODE_ZIP_URL%"
if errorlevel 1 goto fail
mkdir "%~dp0.node"
tar -xf "%TEMP%\node-v20.18.0-win-x64.zip" -C "%~dp0.node"

echo.
echo [3/4] 清空旧依赖（.venv 和 node_modules）...
if exist ".venv" rmdir /s /q ".venv"
if exist "app\node_modules" rmdir /s /q "app\node_modules"

set "PATH=%PY_DIR%;%PY_DIR%\Scripts;%NODE_DIR%;%PATH%"

echo.
echo [4/4] 全新安装依赖（pip + npm）...
echo.
"%PY_DIR%\python.exe" install.py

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
