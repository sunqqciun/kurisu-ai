@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title 牧濑红莉栖 一键安装

REM 国内镜像源
set "PY_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
set "NODE_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-x64.msi"

REM 装完后的固定路径（per-user Python / 系统 Node.js）
set "PY_HOME=%LOCALAPPDATA%\Programs\Python\Python312"
set "NODE_HOME=C:\Program Files\nodejs"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 一键安装
echo ================================================
echo.

REM ---- 1. Python（装到当前用户，不需要管理员）----
if exist "%PY_HOME%\python.exe" (
  echo [1/3] Python 已存在，跳过。
) else (
  echo [1/3] 下载并安装 Python 3.12（国内镜像）...
  curl -L --retry 2 -o "%TEMP%\python-3.12.10-amd64.exe" "%PY_URL%"
  if errorlevel 1 goto fail
  "%TEMP%\python-3.12.10-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
  echo        Python 装好了。
)
echo.

REM ---- 2. Node.js（MSI，若弹管理员确认请点"是"）----
if exist "%NODE_HOME%\npm.cmd" (
  echo [2/3] Node.js 已存在，跳过。
) else (
  echo [2/3] 下载并安装 Node.js LTS（国内镜像，弹窗请点"是"）...
  curl -L --retry 2 -o "%TEMP%\node-v20.18.0-x64.msi" "%NODE_URL%"
  if errorlevel 1 goto fail
  start /wait msiexec /i "%TEMP%\node-v20.18.0-x64.msi" /quiet /norestart
  timeout /t 5 /nobreak >nul
  echo        Node.js 装好了。
)
echo.

REM ---- 3. 把刚装的加进当前 PATH（不用重启窗口）----
set "PATH=%PY_HOME%;%PY_HOME%\Scripts;%NODE_HOME%;%PATH%"

REM ---- 4. 装依赖 ----
echo [3/3] 安装 Python 依赖 + Electron（pip + npm，都走国内镜像）...
echo.
python install.py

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
