#!/usr/bin/env python3
"""牧濑红莉栖 AI 助手 —— 依赖安装（由 install.bat 调用）。

install.bat 已经把 Python（.python）和 Node.js（.node）解压进项目文件夹，
这里只做真正装依赖的事：
  1. pip 装 Python 依赖（直接装进 .python，不用 venv）
  2. npm 装 Electron（进 app/node_modules）
  3. 写 .env 和 data/settings.json（API Key）
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
NPM_MIRROR = "https://registry.npmmirror.com"


def run(cmd: list[str], cwd: Path | None = None) -> int:
    print(f"  > {' '.join(cmd)}")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        return subprocess.run(cmd, cwd=cwd, env=env).returncode
    except FileNotFoundError:
        print(f"  [错误] 找不到命令 {cmd[0]}")
        return 127


def install_python_deps() -> bool:
    print("[1/4] 安装 Python 依赖（直接装进 .python）")
    # 先装 setuptools + wheel：jieba 只有源码包，编译需要 build backend。
    # embeddable Python 的 get-pip 只装了 pip，不带 setuptools。
    print("  先装 setuptools / wheel（源码包编译需要）...")
    run([sys.executable, "-m", "pip", "install", "setuptools", "wheel",
         "-i", PIP_MIRROR])
    # --no-build-isolation：embeddable Python 的 venv 不完整，隔离编译会失败，
    # 改用本环境里刚装好的 setuptools 直接编译。
    rc = run([sys.executable, "-m", "pip", "install", "--no-build-isolation",
              "-r", "requirements.txt", "-i", PIP_MIRROR])
    return rc == 0


def install_electron() -> bool:
    print("[2/4] 安装 Electron 桌面壳（进 app/node_modules）")
    # Windows 上 npm 是 npm.cmd，必须经 cmd /c 执行
    rc = run(["cmd", "/c", "npm", "install", f"--registry={NPM_MIRROR}"],
             cwd=ROOT / "app")
    return rc == 0


def write_env() -> None:
    print("[3/4] 写 .env 和 data/settings.json")
    env_file = ROOT / ".env"
    existing = env_file.read_text(encoding="utf-8-sig") if env_file.exists() else ""

    lines: list[str] = []
    key = ""
    for line in existing.splitlines():
        s = line.strip().lstrip("\ufeff")
        if not s:
            continue
        if s.startswith("KURISU_DATA_PYTHON"):
            continue
        if s.startswith("DEEPSEEK_API_KEY"):
            key = s.split("=", 1)[1].strip() if "=" in s else ""
        lines.append(line)

    # 让 Electron 用项目内的 .python 解释器（绝对路径，放哪都行）
    lines.append(f"KURISU_DATA_PYTHON={sys.executable}")

    if not key:
        print("  需要一个 DeepSeek API Key（https://platform.deepseek.com/ 申请）。")
        try:
            key = input("  粘贴 API Key（暂时跳过直接回车）: ").strip()
        except EOFError:
            key = ""
            print("（非交互环境，跳过）")
        if key:
            lines.append(f"DEEPSEEK_API_KEY={key}")
        else:
            print("  [跳过] 稍后可在设置页或 .env 里填。")

    env_file.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")

    # 桌面版从 data/settings.json 读 API Key，不是 .env
    data_dir = ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    sf = data_dir / "settings.json"
    try:
        settings = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}
    except (OSError, json.JSONDecodeError):
        settings = {}
    if key:
        settings["api_key"] = key
    sf.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  [OK] 配置写好了（.env 和 settings.json 都不进 git）。")


def create_desktop_shortcut() -> None:
    print("[4/4] 创建桌面快捷方式")
    target = ROOT / "app" / "start.cmd"
    workdir = ROOT / "app"
    icon = ROOT / "app" / "resources" / "kurisu-rounded.ico"

    # embeddable Python 没有 win32com，用 PowerShell 的 WScript.Shell 建 .lnk。
    # 桌面路径用 [Environment]::GetFolderPath('Desktop')，兼容 OneDrive 重定向。
    # .ps1 用 utf-8-sig（带 BOM），PowerShell 才能正确读中文文件名。
    ps_path = ROOT / "_make_shortcut.ps1"
    ps_path.write_text(
        "$desktop = [Environment]::GetFolderPath('Desktop')\n"
        "$ws = New-Object -ComObject WScript.Shell\n"
        "$sc = $ws.CreateShortcut((Join-Path $desktop '牧濑红莉栖 AI 助手.lnk'))\n"
        f"$sc.TargetPath = '{target}'\n"
        f"$sc.WorkingDirectory = '{workdir}'\n"
        f"$sc.IconLocation = '{icon}'\n"
        "$sc.Save()\n",
        encoding="utf-8-sig",
    )
    rc = run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
              "-File", str(ps_path)])
    ps_path.unlink(missing_ok=True)
    if rc == 0:
        print("  [OK] 桌面快捷方式已创建：牧濑红莉栖 AI 助手")
    else:
        print("  [警告] 桌面快捷方式创建失败（不影响使用，可手动创建）")


def main() -> int:
    print("=" * 52)
    print("  牧濑红莉栖 AI 助手 —— 安装依赖")
    print("=" * 52)
    print()

    if not install_python_deps():
        print("[失败] pip 装依赖失败，请检查网络或 pip 源。")
        return 1
    if not install_electron():
        print("[警告] Electron 装失败（不影响终端版/浏览器版，桌面窗口用不了）。")
    write_env()
    create_desktop_shortcut()

    print()
    print("=" * 52)
    print("  完成！")
    print("=" * 52)
    print("  桌面窗口:  app\\start.cmd")
    print("  终端版:    .python\\python.exe main.py")
    print("  浏览器版:  .python\\python.exe desktop_server.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
