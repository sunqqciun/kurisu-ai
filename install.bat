@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 牧濑红莉栖 自动安装

REM 国内镜像源（避免直连 python.org / nodejs.org 卡住）
set "PY_URL=https://registry.npmmirror.com/-/binary/python/3.12.10/python-3.12.10-amd64.exe"
set "NODE_URL=https://registry.npmmirror.com/-/binary/node/v20.18.0/node-v20.18.0-x64.msi"

echo ================================================
echo   牧濑红莉栖 AI 助手 —— 自动安装
echo ================================================
echo.

REM ---- 第 1 步：没有 Python 就自动装 ----
python --version >nul 2>nul
if not errorlevel 1 goto check_node

echo [1/3] 未检测到 Python，正在从国内镜像下载 Python 3.12 ...
curl -L --retry 2 -o "%TEMP%\python-3.12.10-amd64.exe" "%PY_URL%"
if errorlevel 1 goto download_fail
echo        静默安装中（十几秒）...
"%TEMP%\python-3.12.10-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
echo.
echo        已装好。请【重新双击 install.bat】继续（刚装的 Python 还没进当前窗口 PATH）。
goto done

:check_node
REM ---- 第 2 步：没有 Node.js 就自动装 ----
node --version >nul 2>nul
if not errorlevel 1 goto run_install

echo [2/3] 未检测到 Node.js，正在从国内镜像下载 Node.js LTS ...
curl -L --retry 2 -o "%TEMP%\node-v20.18.0-x64.msi" "%NODE_URL%"
if errorlevel 1 goto download_fail
echo        静默安装中（几十秒）...
msiexec /i "%TEMP%\node-v20.18.0-x64.msi" /quiet /norestart
echo.
echo        已装好。请【重新双击 install.bat】继续（刚装的 Node.js 还没进当前窗口 PATH）。
goto done

:run_install
REM ---- 第 3 步：都齐了，装依赖 ----
echo [3/3] Python 和 Node.js 都已就绪，开始安装依赖（pip + npm）...
echo.
python install.py
echo.
echo ================================================
echo   全部完成。启动桌面窗口：app\start.cmd
echo ================================================
goto done

:download_fail
echo.
echo [错误] 下载失败，请检查网络后重新双击本文件。
echo        也可手动到 python.org / nodejs.org 官网下载安装。
goto done

:done
echo.
pause
