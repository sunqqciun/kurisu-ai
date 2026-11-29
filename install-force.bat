@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 牧濑红莉栖 强制全新安装

REM 国内镜像源
set "PY_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
set "NODE_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-x64.msi"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 强制全新安装
echo   （跳过检测，强制重装 Python + Node.js）
echo ================================================
echo.

echo [1/3] 下载并重装 Python 3.12 ...
curl -L --retry 2 -o "%TEMP%\python-3.12.10-amd64.exe" "%PY_URL%"
if errorlevel 1 goto download_fail
"%TEMP%\python-3.12.10-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
echo        完成。

echo.
echo [2/3] 下载并重装 Node.js LTS ...
curl -L --retry 2 -o "%TEMP%\node-v20.18.0-x64.msi" "%NODE_URL%"
if errorlevel 1 goto download_fail
msiexec /i "%TEMP%\node-v20.18.0-x64.msi" /quiet /norestart
echo        完成。

echo.
echo [3/3] 清空旧依赖（.venv 和 node_modules）...
if exist ".venv" rmdir /s /q ".venv"
if exist "app\node_modules" rmdir /s /q "app\node_modules"
echo        完成。

echo.
echo ================================================
echo   Python / Node.js 已重装、旧依赖已清空。
echo   请【重新双击 install.bat】装依赖（当前窗口 PATH 还没刷新）。
echo ================================================
goto done

:download_fail
echo.
echo [错误] 下载失败，请检查网络后重新双击本文件。
goto done

:done
echo.
pause
