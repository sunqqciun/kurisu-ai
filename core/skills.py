#!/usr/bin/env python3
"""技能（skill）：目录结构、清单注入、按需加载。

## 设计取舍（为什么是这样）

**触发条件放在 SKILL.md 的 frontmatter `description` 里**，不在别处。

理由：
  * 技能是**可插拔**的。触发词写死在代码里，加一个技能就要改代码；
    写在技能自己的文件里，加技能只是加一个目录。
  * 老师给的规范就是这么定的（`description` 同时写「什么时候用」
    和「什么时候**不要**用」）。
  * 让**模型自己判断**要不要用，而不是代码用正则猜。
    正则猜不准（我们已经在「这道题」那个坑上吃过一次），
    而且模型看得懂语义，代码看不懂。

## `description` 必须用**用户提问的语言**写（这条是实测出来的）

踩过的坑：`numtheory-skill` 的 description 一开始是**英文**的，
而用户用**中文**提问。

结果：**中文任务匹配不上英文描述，她根本不去读那个技能。**
实测同一个问题（「求 gcd(240,46) 并给出 Bézout 系数」）：

    英文 description -> 工具只有 5 次 sympy_compute，没读技能
    中文 description -> 3 次 read_skill + 3 次 run_program，正常走了技能

之前偶尔能触发是巧合，不是机制在工作。

**所以：description 用什么语言，取决于用户会用什么语言提问。**
这个项目面向中文用户，所有技能的 description 都该是中文。
（`integral-skill` 和 `data-analysis-skill` 一开始就是中文，所以一直正常。）

**分两步加载**，不把全文塞进系统提示：
  * 系统提示里只放**清单**（目录名 + description 摘要），几十字一条
  * 模型觉得相关了，再用 `read_skill` 把 `SKILL.md` 全文读进来

  这样即使装 20 个技能，也不会把上下文撑爆。

## 目录结构

    skills/
    ├── numtheory/
    │   ├── SKILL.md          ← 必需。frontmatter 里要有 name + description
    │   ├── README.md         ← 可选，给人看的
    │   └── scripts/          ← 可选，技能自带的确定性脚本
    └── <下一个技能>/
        └── SKILL.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# 技能根目录：本文件在 core/，往上一层就是项目根
SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"

# 单个 SKILL.md 的读取上限（防呆：别把整个文件塞进上下文）
MAX_SKILL_BYTES = 24 * 1024

# 清单里每条 description 截多长
DESC_LIMIT = 220


@dataclass
class Skill:
    """一个技能。"""

    name: str
    path: Path                 # SKILL.md 的路径
    directory: Path            # 技能目录
    description: str = ""
    body: str = ""             # 去掉 frontmatter 的正文
    error: str = ""            # 解析失败的原因

    @property
    def ok(self) -> bool:
        return not self.error

    def scripts(self) -> list[Path]:
        """技能自带的脚本。

        **排除下划线开头的文件** —— 那是内部共享模块（例如 data-analysis
        技能的 `_common.py`），不是给她直接运行的入口。
        列出来会让她去试跑一个不能单独跑的东西。
        """
        d = self.directory / "scripts"
        if not d.is_dir():
            return []
        return sorted(p for p in d.rglob("*")
                      if p.is_file() and p.suffix in {".py", ".sh", ".js"}
                      and not p.name.startswith("_"))


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """拆出 YAML frontmatter（只认顶层 `key: value`，够用且不引依赖）。

    返回 (字段字典, 正文)。
    """
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    raw = text[3:end].strip("\n")
    body = text[end + 4:].lstrip("\n")

    meta: dict[str, str] = {}
    key = None
    for line in raw.splitlines():
        if not line.strip():
            continue
        # 续行（缩进开头）拼到上一个 key
        if line[:1] in (" ", "\t") and key:
            meta[key] = (meta[key] + " " + line.strip()).strip()
            continue
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip()
        meta[key] = v.strip().strip('"').strip("'")
    return meta, body


def load_skill(directory: Path) -> Skill:
    """读一个技能目录。"""
    skill_md = directory / "SKILL.md"
    if not skill_md.is_file():
        return Skill(name=directory.name, path=skill_md, directory=directory,
                     error="缺少 SKILL.md")

    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return Skill(name=directory.name, path=skill_md, directory=directory,
                     error=f"读取失败：{exc}")

    if len(text.encode("utf-8")) > MAX_SKILL_BYTES:
        return Skill(name=directory.name, path=skill_md, directory=directory,
                     error=f"SKILL.md 超过 {MAX_SKILL_BYTES // 1024} KB")

    meta, body = _parse_frontmatter(text)
    name = (meta.get("name") or directory.name).strip()
    desc = (meta.get("description") or "").strip()
    if not desc:
        return Skill(name=name, path=skill_md, directory=directory, body=body,
                     error="frontmatter 里缺少 description（触发条件写在这里）")

    return Skill(name=name, path=skill_md, directory=directory,
                 description=desc, body=body)


def discover(root: Path | None = None) -> list[Skill]:
    """扫出所有技能（按目录名排序）。"""
    base = Path(root) if root else SKILLS_DIR
    if not base.is_dir():
        return []
    out = []
    for d in sorted(base.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        out.append(load_skill(d))
    return out


def find(name: str, root: Path | None = None) -> Skill | None:
    """按目录名或 frontmatter 里的 name 找技能。"""
    want = (name or "").strip().lower()
    if not want:
        return None
    for s in discover(root):
        if s.directory.name.lower() == want or s.name.lower() == want:
            return s
    return None


def _first_sentence(text: str, limit: int = DESC_LIMIT) -> str:
    """description 常常很长（含「什么时候不要用」），清单里截短。"""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if len(t) <= limit:
        return t
    # 尽量在句末截
    cut = t[:limit]
    for sep in (". ", "。", "; ", "；"):
        idx = cut.rfind(sep)
        if idx > limit // 2:
            return cut[:idx + 1].strip()
    return cut.rstrip() + "…"


def manifest_block(root: Path | None = None) -> str:
    """给模型看的技能清单。

    只放「有什么技能 + 什么时候该用」，不放全文 ——
    全文让模型自己用 read_skill 按需取。
    """
    skills = discover(root)
    if not skills:
        return ""

    good = [s for s in skills if s.ok]
    bad = [s for s in skills if not s.ok]

    lines = [
        "\n\n[可用技能]\n"
        "下面是你手边现成的技能。**技能里的规则优先于你的直觉** ——\n"
        "任务落在某个技能的范围里时，先用 `read_skill` 把它读进来，\n"
        "再严格照着里面的纪律和流程做（不要凭印象模仿）。\n"
    ]
    for s in good:
        lines.append(f"- **{s.name}**：{_first_sentence(s.description)}")
        sc = s.scripts()
        if sc:
            names = "、".join(p.name for p in sc[:3])
            lines.append(f"  （自带脚本：{names}）")
    if bad:
        lines.append("\n（以下技能加载失败，不要使用，可如实告知用户："
                     + "；".join(f"{s.name} — {s.error}" for s in bad) + "）")
    lines.append("\n看不清要不要用某个技能时，先读它再决定，成本很低。")
    return "\n".join(lines)


def render_skill(skill: Skill) -> str:
    """把技能全文渲染成给模型看的文本。"""
    parts = [
        f"# 技能：{skill.name}",
        f"（技能目录：{skill.directory}）",
        "",
        skill.body.strip() or "（SKILL.md 没有正文）",
    ]
    sc = skill.scripts()
    if sc:
        # **给出解释器**：技能文档里写的是 python3 xxx.py，
        # 但实测这台机器的 PATH 上没有 python3（只有 venv 里的），
        # 模型照着敲会得到退出码 9009，白试四次。
        # 所以这里直接把**能用的解释器绝对路径**摆出来。
        import sys as _sys
        parts += [
            "",
            "## 自带脚本",
            f"调用时用这个解释器（**不要用 python / python3，它们不在 PATH 上**）：",
            f"`",
            f"{_sys.executable} <脚本路径> <子命令> [参数]",
            f"`",
            "脚本清单：",
        ]
        for p in sc:
            parts.append(f"- {p}")
    return "\n".join(parts)
