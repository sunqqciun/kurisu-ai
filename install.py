#!/usr/bin/env python3
"""牧濑红莉栖 AI 助手 —— 自动安装程序。

双击 install.bat（或直接 python install.py），它会：
  1. 检查 Python 版本（需要 3.10+）
  2. 检查 Node.js（Electron 桌面壳需要）
  3. pip 安装 Python 依赖
  4. npm 安装 Electron
  5. 引导你填写 DeepSeek API Key

全部本地执行，不联网下载任何来路不明的东西（依赖都来自 pip / npm 官方源）。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 国内镜像源（下载快很多）。如果环境特殊连不上，可改成默认源：
#   PIP_MIRROR = "https://pypi.org/simple"
#   NPM_MIRROR = "https://registry.npmjs.org"
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
NPM_MIRROR = "https://registry.npmmirror.com"


def run(cmd: list[str], cwd: Path | None = None) -> int:
    """执行一条命令并打印。返回退出码。"""
    print(f"  > {' '.join(cmd)}")
    try:
        result = subprocess.run(cmd, cwd=cwd)
        return result.returncode
    except FileNotFoundError:
        print(f"  [错误] 找不到命令：{cmd[0]}")
        return 127


def check_python() -> bool:
    print("[1/5] 检查 Python")
    major, minor = sys.version_info[:2]
    if (major, minor) < (3, 10):
        print(f"  [错误] 当前 Python 是 {major}.{minor}，需要 3.10 或更高。")
        print("  请到 https://www.python.org/downloads/ 装 3.10+，勾选 Add to PATH。")
        return False
    print(f"  [OK] Python {major}.{minor}（{sys.executable}）")
    return True


def check_node() -> bool:
    print("[2/5] 检查 Node.js（Electron 桌面壳需要）")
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
    print("  （不装 Node.js 也能用：终端版 python main.py 或浏览器版，只是没桌面窗口）")
    return False


def install_python_deps() -> bool:
    print("[3/5] 安装 Python 依赖（pip install -r requirements.txt）")
    rc = run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt",
              "-i", PIP_MIRROR])
    if rc != 0:
        print("  [错误] Python 依赖安装失败，请检查网络或 pip 源。")
        return False
    print("  [OK] Python 依赖装好了。")
    return True


def install_electron(has_node: bool) -> bool:
    print("[4/5] 安装 Electron 桌面壳")
    if not has_node:
        print("  [跳过] 没有 Node.js，跳过 Electron（不影响终端版/浏览器版）。")
        return False
    rc = run(["npm", "install", f"--registry={NPM_MIRROR}"], cwd=ROOT / "app")
    if rc != 0:
        print("  [警告] Electron 安装失败（网络慢或 npm 源不通）。")
        print("  可以重试，或改用浏览器版：python desktop_server.py")
        return False
    print("  [OK] Electron 装好了。")
    return True


def setup_api_key() -> None:
    print("[5/5] 配置 DeepSeek API Key")
    env_file = ROOT / ".env"
    if env_file.exists() and "DEEPSEEK_API_KEY" in env_file.read_text(encoding="utf-8"):
        print("  [OK] 已检测到 .env 里的 API Key。")
        return
    print("  需要一个 DeepSeek API Key（到 https://platform.deepseek.com/ 申请）。")
    key = input("  粘贴你的 API Key（暂时跳过直接回车）: ").strip()
    if key:
        existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
        lines = [l for l in existing.splitlines()
                 if not l.strip().startswith("DEEPSEEK_API_KEY")]
        lines.append(f"DEEPSEEK_API_KEY={key}")
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("  [OK] 已写入 .env（该文件不会进 git）。")
    else:
        print("  [跳过] 稍后可在 .env 或设置页里填。")


def main() -> int:
    print("=" * 52)
    print("  牧濑红莉栖 AI 助手 —— 安装程序")
    print("=" * 52)
    print()

    ok_python = check_python()
    if not ok_python:
        return 1

    has_node = check_node()

    if not install_python_deps():
        return 1

    install_electron(has_node)
    setup_api_key()

    print()
    print("=" * 52)
    print("  安装完成！")
    print("=" * 52)
    print("  桌面窗口（带立绘）:  app\\start.cmd")
    print("  终端版:               python main.py")
    print("  浏览器版:             python desktop_server.py  （然后开 http://127.0.0.1:8899）")
    print()
    print("  注：Live2D 立绘模型已内置；桌面窗口首次启动会自己拉后端。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
