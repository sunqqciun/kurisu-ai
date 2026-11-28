#!/usr/bin/env python3
"""牧濑红莉栖 AI 助手 —— 自动安装程序。

双击 install.bat（或直接 python install.py），它会：
  1. 检查 Python 版本（需要 3.10+）
  2. 在项目里建 .venv 虚拟环境（**所有 Python 依赖都装这里，不碰全局 Python**）
  3. 检查 Node.js（Electron 桌面壳需要）
  4. npm 安装 Electron（装在 app/node_modules，随项目走）
  5. 引导你填写 DeepSeek API Key

所有东西都装在 kurisu-ai 文件夹里 —— 删文件夹就等于全删干净。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
# Windows 的 venv 解释器在 .venv\Scripts\python.exe
VENV_PYTHON = VENV_DIR / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

# 国内镜像源（下载快很多）。如果环境特殊连不上，可改成默认源：
#   PIP_MIRROR = "https://pypi.org/simple"
#   NPM_MIRROR = "https://registry.npmjs.org"
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
NPM_MIRROR = "https://registry.npmmirror.com"


def run(cmd: list[str], cwd: Path | None = None) -> int:
    """执行一条命令并打印。返回退出码。"""
    print(f"  > {' '.join(cmd)}")
    env = dict(os.environ)
    # 强制 UTF-8：不然中文 Windows 下 pip 按 GBK 读 requirements.txt，
    # 一遇中文注释就报 UnicodeDecodeError。
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        result = subprocess.run(cmd, cwd=cwd, env=env)
        return result.returncode
    except FileNotFoundError:
        print(f"  [错误] 找不到命令：{cmd[0]}")
        return 127


def check_python() -> bool:
    print("[1/6] 检查 Python")
    major, minor = sys.version_info[:2]
    if (major, minor) < (3, 10):
        print(f"  [错误] 当前 Python 是 {major}.{minor}，需要 3.10 或更高。")
        print("  请到 https://www.python.org/downloads/ 装 3.10+，勾选 Add to PATH。")
        return False
    print(f"  [OK] Python {major}.{minor}（{sys.executable}）")
    return True


def create_venv() -> bool:
    """在项目里建 .venv，之后所有 Python 依赖都装进这里，不污染全局。

    注意：PyCharm 等 IDE 可能已经自动建过一个 .venv（版本未必是 3.10），
    所以这里要先校验版本，不一致就删掉重建。
    """
    print("[2/6] 创建项目内虚拟环境 .venv（依赖不装到全局 Python）")
    expected = f"{sys.version_info.major}.{sys.version_info.minor}"
    if VENV_PYTHON.exists():
        try:
            out = subprocess.run([str(VENV_PYTHON), "--version"],
                                 capture_output=True, text=True)
            ver = (out.stdout + out.stderr).strip()
        except Exception:  # noqa: BLE001
            ver = ""
        if expected in ver:
            print(f"  [OK] .venv 已存在且版本一致（{ver}），跳过。")
            return True
        print(f"  [注意] 已有 .venv 是「{ver}」，和当前 Python {expected} 不一致，删掉重建...")
        shutil.rmtree(VENV_DIR, ignore_errors=True)

    rc = run([sys.executable, "-m", "venv", str(VENV_DIR)])
    if rc != 0 or not VENV_PYTHON.exists():
        print("  [错误] 创建 .venv 失败。")
        return False
    print("  [OK] .venv 建好了。")
    return True


def check_node() -> bool:
    print("[3/6] 检查 Node.js（Electron 桌面壳需要）")
    node = shutil.which("node")
    npm = shutil.which("npm")
    if node and npm:
        print(f"  [OK] Node.js 已安装（{node}）")
        return True

    print("  [缺少] 未检测到 Node.js / npm。")
    winget = shutil.which("winget")
    if winget:
        print("  正在尝试用 winget 自动安装 Node.js LTS ...")
        rc = run(["winget", "install", "OpenJS.NodeJS.LTS",
                  "--accept-package-agreements", "--accept-source-agreements"])
        if rc == 0:
            print("  [OK] 已装好。请**重开一个终端**（或重跑本程序）让 PATH 生效。")
            return True
        print("  [警告] winget 安装失败，请手动安装。")
    print("  手动安装：到 https://nodejs.org/ 下载 LTS 版，一路下一步即可。")
    print("  （不装 Node.js 也能用：终端版或浏览器版，只是没桌面窗口）")
    return False


def install_python_deps() -> bool:
    print("[4/6] 安装 Python 依赖（装进 .venv，不碰全局）")
    rc = run([str(VENV_PYTHON), "-m", "pip", "install",
              "-r", "requirements.txt", "-i", PIP_MIRROR])
    if rc != 0:
        print("  [错误] Python 依赖安装失败，请检查网络或 pip 源。")
        return False
    print("  [OK] Python 依赖装进 .venv 了。")
    return True


def install_electron(has_node: bool) -> bool:
    print("[5/6] 安装 Electron 桌面壳（装在 app/node_modules）")
    if not has_node:
        print("  [跳过] 没有 Node.js，跳过 Electron（不影响终端版/浏览器版）。")
        return False
    # Windows 上 npm 是 npm.cmd，subprocess 直接调 "npm" 会找不到，必须经 cmd /c
    rc = run(["cmd", "/c", "npm", "install", f"--registry={NPM_MIRROR}"],
             cwd=ROOT / "app")
    if rc != 0:
        print("  [警告] Electron 安装失败（网络慢或 npm 源不通）。")
        print("  可以重试，或改用浏览器版。")
        return False
    print("  [OK] Electron 装好了。")
    return True


def write_settings(key: str) -> None:
    """把 API Key 写进桌面版的 data/settings.json（桌面版从这读，不看 .env）。

    桌面版的 SettingsStore 只认 settings.json 里的 api_key；.env 那条是给终端版用的。
    """
    data_dir = ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings_file = data_dir / "settings.json"
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8")) if settings_file.exists() else {}
    except (OSError, json.JSONDecodeError):
        settings = {}
    settings["api_key"] = key
    settings_file.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  [OK] 桌面版 API Key 已写入 data/settings.json。")


def write_env() -> None:
    """写 .env：API Key（终端版用）+ 让 Electron 用 .venv 里的 Python。"""
    print("[6/6] 写入 .env 和桌面版设置（API Key + 指向项目内 .venv 的 Python）")
    env_file = ROOT / ".env"
    # utf-8-sig：自动去掉可能的 BOM，否则第一行 startswith 判断会失效
    existing = env_file.read_text(encoding="utf-8-sig") if env_file.exists() else ""

    lines: list[str] = []
    key = ""
    for line in existing.splitlines():
        s = line.strip().lstrip("\ufeff")
        if not s:
            continue
        if s.startswith("KURISU_DATA_PYTHON"):
            continue  # 下面统一重写
        if s.startswith("DEEPSEEK_API_KEY"):
            key = s.split("=", 1)[1].strip() if "=" in s else ""
        lines.append(line)

    lines.append(f"KURISU_DATA_PYTHON={VENV_PYTHON}")

    if not key:
        print("  需要一个 DeepSeek API Key（到 https://platform.deepseek.com/ 申请）。")
        try:
            key = input("  粘贴你的 API Key（暂时跳过直接回车）: ").strip()
        except EOFError:
            key = ""
            print("（非交互环境，跳过）")
        if key:
            lines.append(f"DEEPSEEK_API_KEY={key}")
        else:
            print("  [跳过] API Key，稍后可在设置页或 .env 里填。")

    env_file.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    print("  [OK] .env 写好了（该文件不进 git）。")

    if key:
        write_settings(key)


def main() -> int:
    print("=" * 52)
    print("  牧濑红莉栖 AI 助手 —— 安装程序")
    print("=" * 52)
    print()
    print("  所有依赖都装进本项目文件夹，删文件夹 = 全删干净。")
    print()

    if not check_python():
        return 1
    if not create_venv():
        return 1

    has_node = check_node()

    if not install_python_deps():
        return 1
    install_electron(has_node)
    write_env()

    print()
    print("=" * 52)
    print("  安装完成！")
    print("=" * 52)
    print("  桌面窗口（带立绘）:  app\\start.cmd")
    print("  终端版:               .venv\\Scripts\\python.exe main.py")
    print("  浏览器版:             .venv\\Scripts\\python.exe desktop_server.py")
    print("                        （然后开 http://127.0.0.1:8899）")
    print()
    print("  所有依赖都在本文件夹里：.venv\\ 和 app\\node_modules\\")
    print("  想彻底删除：直接删掉 kurisu-ai 文件夹即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
