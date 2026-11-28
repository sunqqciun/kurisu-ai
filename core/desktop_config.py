#!/usr/bin/env python3
"""桌面版配置：API 由用户自己填，存在用户可写目录。

打包成 exe 后程序目录通常是只读的，所以配置必须放在可写位置：

  * 由 Electron 通过 KURISU_DATA_DIR 环境变量指定（app.getPath('userData')）
  * 没指定时回落到项目 data/ 目录（开发模式）

配置里**只存用户自己填的东西**，不保存任何预设密钥。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # 项目根（core/ 的上一级）


def _bundle_root() -> Path:
    """资源根目录。打包后是 PyInstaller 的解包目录。"""
    try:
        import runtime_paths
        return runtime_paths.bundle_root()
    except ImportError:
        return ROOT


def data_dir() -> Path:
    """可写的数据目录。"""
    env = os.getenv("KURISU_DATA_DIR", "").strip()
    base = Path(env) if env else (ROOT / "data")
    base.mkdir(parents=True, exist_ok=True)
    return base


def config_path() -> Path:
    return data_dir() / "settings.json"


@dataclass
class Settings:
    # ---- API ----
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"
    vision_model: str = "deepseek-flash"
    proof_model: str = "deepseek-v4-pro"

    # ---- 文件访问范围 ----
    # 由首次启动向导让用户自己选，因为他比谁都清楚自己的隐私边界。
    #   minimal  —— 只能读程序目录 + shared/ 共享文件夹（最安全，默认）
    #   common   —— 常见用户目录（桌面/文档/下载），自动跳过系统与敏感位置
    #   full     —— 全盘可读
    read_scope: str = "minimal"

    # ---- 文件访问许可 ----
    #
    # 关（默认）= 照旧：按上面的读取档位判，越界就问；写操作永远问。
    # 开        = 全盘可读可写，不再逐次弹审批。
    #
    # 但**硬性红线不跟着放行**：写系统目录、写凭据文件（.ssh / .aws 等）
    # 仍然直接拒绝。那不是"要不要许可"的问题，是"会不会弄坏这台电脑"的问题。
    full_file_access: bool = False

    # ---- PowerShell ----
    #
    # 开 = 她可以像人一样随手跑 PowerShell，不再逐次确认。
    # 关（默认）= 每次都要你点一下。
    #
    # 为什么单独一项：PowerShell 能力约等于无限制，但「随手用」正是效率所在。
    # 只给 PowerShell 开这个口子，其它程序（ffmpeg / curl…）的审批不受影响。
    powershell_free: bool = False

    # ---- 界面 ----
    show_live2d: bool = True
    live2d_scale: float = 1.0
    live2d_position: str = "center"      # center / left / right
    bubble_enabled: bool = True          # 形象上方的透明对话框
    blackboard_enabled: bool = True      # 数学题自动切小黑板

    # ---- 声音 ----
    voice_enabled: bool = False
    voice_provider: str = "siliconflow"
    voice_api_key: str = ""
    # 默认用已经克隆好的牧濑红莉栖音色（clone_voice.py 上传得到的）。
    # 留空时后端会用这个值，所以配好 key 就能直接出声，不用手填。
    voice_id: str = "speech:kurisu_game_v2_corrected:db15ngdsssvc73apo0tg:vpntjpfyiimvtvjwyzih"
    voice_volume: float = 1.0
    # 朗读用什么语言：
    #   display  —— 照读显示出来的文字（中文就读中文）
    #   japanese —— 先翻成日语再读（屏幕显示中文，听到日语）
    voice_language: str = "japanese"

    # ---- 屏幕观测 ----
    watch_enabled: bool = True
    watch_private_skip: bool = True      # 给朋友的默认值：开启敏感窗口过滤
    # 观察频率（用户确认：8 秒轮询，重视时效性）
    watch_interval_seconds: int = 8      # 轮询间隔
    watch_heartbeat_seconds: int = 300   # 同一窗口的心跳截屏间隔
    # 思考（洞察/建议）触发条件：攒够 N 条，或距上次超过 M 秒
    watch_think_every: int = 6           # 攒够几条活动思考一次
    watch_think_max_age: int = 180       # 最多多久强制想一次（秒）
    # 有建议时**主动朗读**出来（不只是闪图标）。
    # 默认关：主动出声会打断用户，开着才读。
    watch_speak: bool = False

    # ---- 学习轨迹 ----
    study_enabled: bool = True           # 数学题后自动分类建档

    # ---- 能力开关 ----
    tools_enabled: bool = True           # 文件/上网/执行 等工具

    # ---- 其它 ----
    # 首次启动向导是否走完。False 时会先显示向导。
    onboarded: bool = False
    first_run: bool = True
    updated_at: float = field(default_factory=time.time)

    # ------------------------------------------------------------

    @property
    def has_key(self) -> bool:
        return bool(self.api_key.strip())

    def masked(self) -> dict:
        """给前端看的版本：API key 只回显尾部，不回传明文。"""
        raw = asdict(self)
        for name in ("api_key", "voice_api_key"):
            value = raw.get(name) or ""
            raw[name] = ""
            raw[f"{name}_set"] = bool(value)
            raw[f"{name}_hint"] = (
                f"…{value[-4:]}" if len(value) >= 8 else ("已设置" if value else "")
            )
        return raw


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else config_path()
        self._settings = self._load()

    def _load(self) -> Settings:
        if not self.path.is_file():
            return Settings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # 配置坏了不能让它把程序卡死，退回默认值
            return Settings()

        known = {f for f in Settings().__dataclass_fields__}
        clean = {k: v for k, v in raw.items() if k in known}
        try:
            return Settings(**clean)
        except (TypeError, ValueError):
            return Settings()

    def save(self) -> None:
        self._settings.updated_at = time.time()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self._settings)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        # 只给当前用户读写（含密钥）
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @property
    def settings(self) -> Settings:
        return self._settings

    def update(self, patch: dict) -> Settings:
        """局部更新。空字符串不会覆盖已有密钥（前端不回传明文）。"""
        current = self._settings
        for key, value in (patch or {}).items():
            if not hasattr(current, key):
                continue
            if key in {"api_key", "voice_api_key"} and value == "":
                # 前端回空串表示"不改"，避免把已存的密钥擦掉
                continue
            expected = type(getattr(current, key))
            try:
                if expected is bool:
                    value = bool(value)
                elif expected is float:
                    value = float(value)
                elif expected is int:
                    value = int(value)
                elif expected is str:
                    value = str(value)
            except (TypeError, ValueError):
                continue
            setattr(current, key, value)
        self.save()
        return current
