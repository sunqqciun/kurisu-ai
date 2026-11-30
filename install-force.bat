@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 牧濑红莉栖 强制全新安装

set "PY_EMBED_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-embed-amd64.zip"
set "NODE_ZIP_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-win-x64.zip"
set "GETPIP_URL=https://bootstrap.pypa.io/get-pip.py"
set "PY_DIR=%~dp0.python"
set "NODE_DIR=%~dp0.node\node-v20.18.0-win-x64"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 强制全新安装
echo ================================================
echo.

echo [1/4] 重装 Python 3.12（解压进 .python）...
if exist "%~dp0.python" rmdir /s /q "%~dp0.python"
curl -L --retry 2 -o "%TEMP%\python-embed.zip" "%PY_EMBED_URL%"
if errorlevel 1 goto fail
mkdir "%PY_DIR%"
tar -xf "%TEMP%\python-embed.zip" -C "%PY_DIR%"
>>"%PY_DIR%\python312._pth" echo import site
curl -L --retry 2 -o "%TEMP%\get-pip.py" "%GETPIP_URL%"
"%PY_DIR%\python.exe" "%TEMP%\get-pip.py" --index-url https://pypi.tuna.tsinghua.edu.cn/simple --no-warn-script-location

echo.
echo [2/4] 重装 Node.js（解压进 .node）...
if exist "%~dp0.node" rmdir /s /q "%~dp0.node"
curl -L --retry 2 -o "%TEMP%\node.zip" "%NODE_ZIP_URL%"
if errorlevel 1 goto fail
mkdir "%~dp0.node"
tar -xf "%TEMP%\node.zip" -C "%~dp0.node"

echo.
echo [3/4] 清空旧依赖（node_modules）...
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
