#!/usr/bin/env python3
"""打包后的资源定位。

为什么需要这个文件：PyInstaller 冻结后 `__file__` 的语义和普通脚本不一样，
直接拿 `Path(__file__).resolve().parent` 去拼资源路径会指向临时解包目录，
导致模型和前端文件全部 404。

规则：
  * 冻结运行（PyInstaller）-> 资源在 sys._MEIPASS 下
  * 源码运行              -> **项目根**（本文件在 core/，要往上一层）

为什么源码运行不是「本文件所在目录」：
  整理目录后本文件在 core/，而 app/ 和 live2d/ 都在项目根。
  返回 core/ 的话所有资源路径都会 404（实测踩到：前端 window.Kurisu 未定义）。
"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否是 PyInstaller 打包后运行。"""
    return bool(getattr(sys, "frozen", False)) and hasattr(sys, "_MEIPASS")


def _this_dir() -> Path:
    return Path(__file__).resolve().parent


def bundle_root() -> Path:
    """资源根目录（只读，随程序分发）。"""
    if is_frozen():
        return Path(sys._MEIPASS)          # type: ignore[attr-defined]
    # 源码运行：core/ 的上一层就是项目根
    parent = _this_dir().parent
    return parent if (parent / "app").is_dir() else _this_dir()


def source_root() -> Path:
    """源码根目录。冻结后没有意义，返回 bundle_root 兜底。"""
    return bundle_root()


def resource(*parts: str) -> Path:
    """拼一个资源路径，例如 resource("app", "renderer")。"""
    return bundle_root().joinpath(*parts)
