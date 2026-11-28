#!/usr/bin/env python3
"""7za 包装器：把 -snld 换成 -snl-，再转发给真正的 7za。

为什么需要：
    electron-builder 解压 winCodeSign 缓存时传 `-snld`，但 7-Zip 帮助里
    根本没有 snld 这个开关（只有 -snl / -snl-）。多余的 d 被忽略后，
    7-Zip 仍然会创建符号链接，而 winCodeSign 包里带了两个 macOS 的
    dylib 符号链接 —— Windows 非管理员账户建不了，打包直接失败：

      ERROR: Cannot create symbolic link : 客户端没有所需的特权
      ...\winCodeSign\...\darwin\10.12\lib\libcrypto.dylib

    实测 `-snld` 失败、`-snl-` 成功，所以这里换掉参数。

编译：
    python -m PyInstaller --onefile --name 7za wrapper_7za.py

这是**本地构建环境**的修补，不进发布产物。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# PyInstaller --onefile 会把 __file__ 指到临时解包目录（_MEIxxxx），
# 那样找不到旁边的 7za-real.exe。要按真实 exe 的位置来找。
if getattr(sys, "frozen", False):
    HERE = Path(sys.executable).resolve().parent
REAL = HERE / "7za-real.exe"


def fix_args(argv: list[str]) -> list[str]:
    """-snld / -snl 一律换成 -snl-（明确不创建符号链接）。"""
    out = []
    for arg in argv:
        if arg in ("-snld", "-snl"):
            out.append("-snl-")
        else:
            out.append(arg)
    return out


def main() -> int:
    if not REAL.is_file():
        sys.stderr.write(f"[7za-wrapper] 找不到真实可执行文件：{REAL}\n")
        return 127

    args = fix_args(sys.argv[1:])
    try:
        proc = subprocess.run([str(REAL), *args])
    except OSError as exc:
        sys.stderr.write(f"[7za-wrapper] 启动失败：{exc}\n")
        return 127
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
