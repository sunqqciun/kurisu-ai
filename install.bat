@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 牧濑红莉栖 一键安装

REM 国内镜像源
set "PY_EMBED_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-embed-amd64.zip"
set "NODE_ZIP_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-win-x64.zip"
set "GETPIP_URL=https://bootstrap.pypa.io/get-pip.py"

REM 全部装进项目文件夹
set "PY_DIR=%~dp0.python"
set "NODE_DIR=%~dp0.node\node-v20.18.0-win-x64"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 一键安装
echo ================================================
echo.

REM ---- 1. Python（embeddable 便携版，解压进 .python）----
if exist "%PY_DIR%\python.exe" (
  echo [1/3] Python 已存在（.python），跳过。
) else (
  echo [1/3] 下载并解压 Python 3.12 到项目 .python ...
  curl -L --retry 2 -o "%TEMP%\python-embed.zip" "%PY_EMBED_URL%"
  if errorlevel 1 goto fail
  mkdir "%PY_DIR%"
  tar -xf "%TEMP%\python-embed.zip" -C "%PY_DIR%"
  echo        启用 site-packages ...
  >>"%PY_DIR%\python312._pth" echo import site
  echo        安装 pip（清华镜像）...
  curl -L --retry 2 -o "%TEMP%\get-pip.py" "%GETPIP_URL%"
  "%PY_DIR%\python.exe" "%TEMP%\get-pip.py" --index-url https://pypi.tuna.tsinghua.edu.cn/simple --no-warn-script-location
  echo        Python 装到了 .python
)
echo.

REM ---- 2. Node.js（zip 解压进 .node）----
if exist "%NODE_DIR%\npm.cmd" (
  echo [2/3] Node.js 已存在（.node），跳过。
) else (
  echo [2/3] 下载并解压 Node.js 到项目 .node ...
  curl -L --retry 2 -o "%TEMP%\node.zip" "%NODE_ZIP_URL%"
  if errorlevel 1 goto fail
  if not exist "%~dp0.node" mkdir "%~dp0.node"
  tar -xf "%TEMP%\node.zip" -C "%~dp0.node"
  echo        Node.js 解压到了 .node
)
echo.

REM ---- 3. 把项目内的 Python/Node 加进当前 PATH ----
set "PATH=%PY_DIR%;%PY_DIR%\Scripts;%NODE_DIR%;%PATH%"

REM ---- 4. 装依赖 ----
echo [3/3] 安装 Python 依赖 + Electron（pip + npm，都走国内镜像）...
echo.
"%PY_DIR%\python.exe" install.py

echo.
echo ================================================
echo   完成！启动桌面窗口：app\start.cmd
echo ================================================
goto done

:fail
echo.
echo [错误] 下载失败，请检查网络后重新双击本文件。

:done
echo.
pause
