#!/usr/bin/env python3
"""牧濑红莉栖 AI 助手 —— 依赖安装（由 install.bat 调用）。

install.bat 已经确保 Python / Node.js 就绪，这里只做真正的安装：
  1. 建项目内 .venv（版本不符会自动重建）
  2. pip 装 Python 依赖（进 .venv，清华镜像）
  3. npm 装 Electron（进 app/node_modules，npmmirror 镜像）
  4. 写 .env 和 data/settings.json（API Key）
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
VENV_PYTHON = VENV_DIR / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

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


def create_venv() -> bool:
    print("[1/4] 建项目内虚拟环境 .venv")
    expected = f"{sys.version_info.major}.{sys.version_info.minor}"
    if VENV_PYTHON.exists():
        try:
            out = subprocess.run([str(VENV_PYTHON), "--version"],
                                 capture_output=True, text=True)
            if expected in (out.stdout + out.stderr):
                print(f"  [OK] .venv 已存在且版本一致（{expected}），跳过。")
                return True
            print(f"  [注意] .venv 版本不符，删除重建...")
            shutil.rmtree(VENV_DIR, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
    rc = run([sys.executable, "-m", "venv", str(VENV_DIR)])
    return rc == 0 and VENV_PYTHON.exists()


def install_python_deps() -> bool:
    print("[2/4] 安装 Python 依赖（进 .venv，不碰全局）")
    rc = run([str(VENV_PYTHON), "-m", "pip", "install",
              "-r", "requirements.txt", "-i", PIP_MIRROR])
    return rc == 0


def install_electron() -> bool:
    print("[3/4] 安装 Electron 桌面壳（进 app/node_modules）")
    # Windows 上 npm 是 npm.cmd，必须经 cmd /c 执行
    rc = run(["cmd", "/c", "npm", "install", f"--registry={NPM_MIRROR}"],
             cwd=ROOT / "app")
    return rc == 0


def write_env() -> None:
    print("[4/4] 写 .env 和 data/settings.json")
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

    lines.append(f"KURISU_DATA_PYTHON={VENV_PYTHON}")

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


def main() -> int:
    print("=" * 52)
    print("  牧濑红莉栖 AI 助手 —— 安装依赖")
    print("=" * 52)
    print()

    if not create_venv():
        print("[失败] 建 .venv 失败，请看上面的报错。")
        return 1
    if not install_python_deps():
        print("[失败] pip 装依赖失败，请检查网络或 pip 源。")
        return 1
    if not install_electron():
        print("[警告] Electron 装失败（不影响终端版/浏览器版，桌面窗口用不了）。")
    write_env()

    print()
    print("=" * 52)
    print("  完成！")
    print("=" * 52)
    print("  桌面窗口:  app\\start.cmd")
    print("  终端版:    .venv\\Scripts\\python.exe main.py")
    print("  浏览器版:  .venv\\Scripts\\python.exe desktop_server.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
