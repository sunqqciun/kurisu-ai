#!/usr/bin/env python3
"""学习轨迹数据层：学科/大纲/记录/缺口/复习。**唯一入口，别的模块 import 它。**

## 数据流（见 docs/设计_屏幕洞察与学习轨迹.md「方向二」）

每问一次数学题（router.classify() 判成 CALC/PROOF/LEAN），完成解答后：
  1. `should_extract(kind)` 先拦一道 —— 不是数学题就不花模型钱；
  2. 用一次轻量模型调用抽取 {学科, 章节, 知识点, 是否典型题, 一句话要点}；
  3. `ensure_subject` 保证学科大纲存在（内置优先，未知学科生成一次并复用）；
  4. `add_record` 落库；`detect_gaps` 看中间有没有跳过的章节。

## 可注入性

`StudyStore(extractor=..., outline_generator=...)` 两个 callable 都能注入假实现，
自检里用它验证「缺口 / 复习 / 典型题」三条核心逻辑，全程不碰网络。
真实实现走 DeepSeek（`extract_study_info` / `generate_outline`），
默认注入的就是 `_default_extract` / `_default_outline_generator`。
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from threading import RLock

import study_outlines

# 触发抽取的路由 kind。router.classify() 返回的就是这些小写字符串
# （router.CALC/PROOF/LEAN 分别等于 "calc"/"proof"/"lean"）。
EXTRACT_KINDS = {"calc", "proof", "lean"}

# 复习挑典型题的上限：每章最多几条、总共最多几条。
TYPICAL_PER_CHAPTER = 2
TYPICAL_MAX_TOTAL = 8

DEFAULT_DB_NAME = "study.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS subject (
    name TEXT PRIMARY KEY,
    outline TEXT NOT NULL,              -- JSON: [{"index":1,"chapter":"...","points":[...]}, ...]
    source TEXT NOT NULL DEFAULT 'builtin'  -- builtin | generated | user
);
CREATE TABLE IF NOT EXISTS record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    subject TEXT NOT NULL,
    chapter TEXT NOT NULL,
    chapter_index INTEGER NOT NULL,     -- 对应 outline 里的 index，缺口检测靠它
    kind TEXT NOT NULL,                 -- 'question' | 'concept' | 'note'
    question TEXT NOT NULL DEFAULT '',  -- 原始提问（kind=question 时）
    points TEXT NOT NULL DEFAULT '',    -- JSON 数组：涉及的知识点
    typical INTEGER NOT NULL DEFAULT 0, -- 是否典型题（复习时优先）
    summary TEXT NOT NULL DEFAULT ''    -- 一句话要点
);
CREATE INDEX IF NOT EXISTS idx_record_subject ON record(subject, chapter_index);
"""


def default_db_path() -> Path:
    """SQLite 库位置：优先 KURISU_DATA_DIR（桌面版 Electron 会传 userData），
    否则落到项目根 data/study.db（和 memory.db 在一起，data/ 已在 .gitignore）。"""
    env = os.getenv("KURISU_DATA_DIR", "").strip()
    if env:
        return Path(env) / DEFAULT_DB_NAME
    # 本文件在 core/，上一层就是项目根
    return Path(__file__).resolve().parent.parent / "data" / DEFAULT_DB_NAME


def should_extract(kind: str) -> bool:
    """省钱闸门：只有数学题（CALC/PROOF/LEAN）才触发抽取。"""
    return (kind or "").strip().lower() in EXTRACT_KINDS


def _now() -> int:
    return int(time.time())


def _model() -> str:
    """抽取用的模型。复用 config.SMALL_MODEL（省钱用小模型），拿不到就退 deepseek-chat。"""
    try:
        from config import SMALL_MODEL  # noqa: PLC0415
        return (SMALL_MODEL or "deepseek-chat").strip() or "deepseek-chat"
    except Exception:  # noqa: BLE001
        return os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat"


def _make_client():
    """惰性创建 DeepSeek 客户端。没配 key 就返回 None（调用方自行降级）。"""
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None
    from openai import OpenAI  # noqa: PLC0415

    return OpenAI(api_key=api_key, base_url="https://api.deepseek.com")


def _parse_json(text: str):
    """把模型输出解析成 JSON。容忍 ```json 代码块围栏和前后噪声。"""
    t = (text or "").strip()
    if not t:
        return None
    if t.startswith("```"):
        t = t.strip("`").strip()
        if t.startswith("json"):
            t = t[4:].strip()
    try:
        return json.loads(t)
    except (json.JSONDecodeError, TypeError):
        pass
    # 兜底：截取第一个 { 到最后一个 }，或第一个 [ 到最后一个 ]
    for a, b in (("{", "}"), ("[", "]")):
        i, j = t.find(a), t.rfind(b)
        if i >= 0 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except (json.JSONDecodeError, TypeError):
                pass
    return None


# ---------------------------------------------------------------- 模型调用（真实实现 DeepSeek）

_EXTRACT_SYSTEM = (
    "你是学习轨迹抽取器。根据用户问的数学题，判断它属于哪个学科、哪个章节，"
    "并列出涉及的知识点。只输出一个 JSON 对象，字段严格如下：\n"
    '{"subject":"学科名（从给定学科列表里选最接近的；都不合适就写一个新学科名）",'
    '"chapter":"章节名（尽量用给定学科里的章节名；对不上写一个合理的章节名）",'
    '"chapter_index":章节序号（从给定学科大纲里查；查不到写 0）,'
    '"points":["知识点1","知识点2"],'
    '"typical":true或false（是否典型题，适合复习时回顾）,'
    '"summary":"一句话要点"}'
)


def _format_subjects(subjects: list[dict]) -> str:
    lines = []
    for s in subjects or []:
        name = (s or {}).get("name", "")
        chapters = "、".join(str(c) for c in (s or {}).get("chapters", [])[:20])
        lines.append(f"- {name}：{chapters}")
    return "\n".join(lines) if lines else "（无内置学科，可自由给出新学科名）"


def extract_study_info(client, model: str, question: str, subjects: list[dict]) -> dict | None:
    """用模型从一道数学题里抽取 {subject, chapter, chapter_index, points, typical, summary}。

    client 是 OpenAI 兼容客户端（真实环境指向 DeepSeek）。失败返回 None，不抛异常。
    """
    q = (question or "").strip()
    if not q or client is None:
        return None
    user = f"题目：{q}\n\n可选的学科与章节：\n{_format_subjects(subjects)}"
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": _EXTRACT_SYSTEM},
                {"role": "user", "content": user},
            ],
            temperature=0.1,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content or ""
    except Exception:  # noqa: BLE001
        return None
    data = _parse_json(raw)
    return data if isinstance(data, dict) else None


_OUTLINE_SYSTEM = (
    "你是教材大纲生成器。为给定学科生成按国内主流教材顺序排列的章节大纲。"
    "只输出一个 JSON 数组，每项格式严格如下：\n"
    '{"index":1,"chapter":"章节名","points":["核心知识点1","知识点2"]}\n'
    "index 从 1 开始连续递增。"
)


def generate_outline(client, model: str, subject_name: str) -> list | None:
    """为未知学科生成一次大纲（之后复用，不再调用）。失败返回 None。"""
    name = (subject_name or "").strip()
    if not name or client is None:
        return None
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": _OUTLINE_SYSTEM},
                {"role": "user", "content": f"学科：{name}"},
            ],
            temperature=0.1,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content or ""
    except Exception:  # noqa: BLE001
        return None
    data = _parse_json(raw)
    if not isinstance(data, list):
        return None
    # 规整成 [{index, chapter, points}]，过滤坏项并补 index
    out: list[dict] = []
    for i, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            continue
        chapter = str(item.get("chapter", "")).strip()
        if not chapter:
            continue
        points = item.get("points") or []
        if isinstance(points, str):
            points = [points]
        out.append({
            "index": int(item.get("index") or i),
            "chapter": chapter,
            "points": [str(p).strip() for p in points if str(p).strip()],
        })
    return out or None


def _default_extract(question: str, subjects: list[dict]) -> dict | None:
    client = _make_client()
    if client is None:
        return None
    return extract_study_info(client, _model(), question, subjects)


def _default_outline_generator(subject_name: str) -> list | None:
    client = _make_client()
    if client is None:
        return None
    return generate_outline(client, _model(), subject_name)


# ---------------------------------------------------------------- StudyStore

class StudyStore:
    def __init__(self, db_path: Path | str | None = None,
                 extractor=None, outline_generator=None) -> None:
        """db_path 缺省用 data/study.db；extractor / outline_generator 可注入假实现。"""
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self.extractor = extractor if extractor is not None else _default_extract
        self.outline_generator = (outline_generator if outline_generator is not None
                                  else _default_outline_generator)
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------ 学科 / 大纲

    def set_outline(self, name: str, chapters: list[dict], source: str = "builtin") -> bool:
        """写入（或覆盖）一门学科的大纲。chapters 是 [{index, chapter, points}]。"""
        name = (name or "").strip()
        if not name or not chapters:
            return False
        if source not in {"builtin", "generated", "user"}:
            source = "generated"
        payload = json.dumps(chapters, ensure_ascii=False)
        with self._lock, closing(self._connect()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO subject (name, outline, source) VALUES (?, ?, ?)",
                (name, payload, source),
            )
            conn.commit()
        return True

    def get_subject(self, name: str) -> dict | None:
        """取一门学科：{name, source, outline:[{index,chapter,points}]}。"""
        name = (name or "").strip()
        if not name:
            return None
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM subject WHERE name = ?", (name,)).fetchone()
        if not row:
            return None
        outline = _parse_json(row["outline"]) or []
        if not isinstance(outline, list):
            outline = []
        return {"name": row["name"], "source": row["source"], "outline": outline}

    def list_subjects(self) -> list[dict]:
        """库里的学科清单（不含内置，内置在 study_outlines）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM subject ORDER BY name").fetchall()
        out = []
        for r in rows:
            chapters = _parse_json(r["outline"]) or []
            if not isinstance(chapters, list):
                chapters = []
            out.append({
                "name": r["name"],
                "source": r["source"],
                "chapter_count": len(chapters),
            })
        return out

    def ensure_subject(self, name: str, outline: list[dict] | None = None,
                       source: str = "builtin") -> dict | None:
        """保证学科大纲存在：库里已有→直接返回；否则内置→写入；否则用传入 outline。
        都不行返回 None（调用方可再用 outline_generator 生成一次）。"""
        existing = self.get_subject(name)
        if existing:
            return existing
        if outline is None:
            builtin = study_outlines.find_outline(name)
            if builtin:
                outline = builtin.get("outline") or []
                source = "builtin"
        if outline:
            self.set_outline(name, outline, source)
            return self.get_subject(name)
        return None

    # ------------------------------------------------------------ 记录

    def add_record(self, subject: str, chapter: str, chapter_index: int,
                   kind: str = "question", question: str = "", points=None,
                   typical: bool = False, summary: str = "", ts: int | None = None) -> dict:
        """写一条学习记录，返回带 id 的完整记录（JSON 可序列化）。"""
        subject = (subject or "").strip()
        if not subject:
            raise ValueError("subject 不能为空")
        if isinstance(points, str):
            points = [points]
        points = [str(p).strip() for p in (points or []) if str(p).strip()]
        payload = json.dumps(points, ensure_ascii=False)
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                """
                INSERT INTO record
                    (ts, subject, chapter, chapter_index, kind, question,
                     points, typical, summary)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(ts or _now()),
                    subject,
                    (chapter or "").strip(),
                    int(chapter_index or 0),
                    (kind or "question").strip(),
                    (question or "").strip(),
                    payload,
                    1 if typical else 0,
                    (summary or "").strip(),
                ),
            )
            conn.commit()
            rid = int(cur.lastrowid or 0)
        return self.get_record(rid)  # type: ignore[return-value]

    def get_record(self, record_id: int) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM record WHERE id = ?", (int(record_id),)).fetchone()
        return self._row_to_record(row) if row else None

    def records(self, subject: str) -> list[dict]:
        """某学科全部记录，按 chapter_index 升序（缺口检测依赖这个顺序）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM record WHERE subject = ? "
                "ORDER BY chapter_index ASC, ts ASC, id ASC",
                (subject,),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def recorded_chapters(self, subject: str) -> list[int]:
        """已记录（学过的）章节 index，升序去重。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT DISTINCT chapter_index FROM record WHERE subject = ? "
                "ORDER BY chapter_index ASC",
                (subject,),
            ).fetchall()
        return [int(r["chapter_index"]) for r in rows]

    def count_records(self, subject: str) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM record WHERE subject = ?",
                (subject,)).fetchone()
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------ 缺口检测

    def detect_gaps(self, subject: str, chapter_index: int) -> dict:
        """缺口检测：记录按 chapter_index 排序，问第 k 章时，
        若最早的已学章节 lo 之前有记录、而 lo+1..k-1 里有没记录过的章节 → 报缺口。

        返回（JSON 可序列化）：
            {subject, current_index, studied:[...], gaps:[{index, chapter}], has_gap}
        """
        recorded = self.recorded_chapters(subject)
        subj = self.get_subject(subject)
        outline = (subj or {}).get("outline") or []
        by_index = {c.get("index"): c for c in outline if isinstance(c, dict)}

        result = {
            "subject": subject,
            "current_index": int(chapter_index or 0),
            "studied": recorded,
            "gaps": [],
            "has_gap": False,
        }
        k = int(chapter_index or 0)
        if k <= 0 or not recorded:
            return result
        lo = min(recorded)
        if k <= lo:
            # 问的是最早已学章节或更早的，中间没有「跳过」可提示
            return result
        gap_indices = [i for i in range(lo + 1, k) if i not in set(recorded)]
        if not gap_indices:
            return result
        result["gaps"] = [
            {"index": i, "chapter": (by_index.get(i) or {}).get("chapter", "")}
            for i in gap_indices
        ]
        result["has_gap"] = True
        return result

    def gap_hint(self, gap_result: dict) -> str:
        """把 detect_gaps 的结果翻成一句人话（给技能/前端用，措辞不参与自检）。"""
        if not (gap_result or {}).get("has_gap"):
            return ""
        gaps = gap_result["gaps"]
        studied = gap_result["studied"]
        cur = gap_result["current_index"]
        names = "、".join(
            f"第 {g['index']} 章「{g['chapter']}」" for g in gaps
        )
        return (
            f"你已学过第 {min(studied)} 章，这题在第 {cur} 章。"
            f"中间 {names} 你还没接触过，需要我先补这块吗？"
        )

    # ------------------------------------------------------------ 复习

    def pick_typical(self, subject: str, per_chapter: int = TYPICAL_PER_CHAPTER,
                     max_total: int = TYPICAL_MAX_TOTAL) -> list[dict]:
        """挑典型题：typical=1 的记录，按章节顺序取，每章最多 per_chapter 条，
        总共最多 max_total 条。"""
        subj = self.get_subject(subject)
        outline = (subj or {}).get("outline") or []
        order = {c.get("index"): i for i, c in enumerate(outline) if isinstance(c, dict)}
        recs = [r for r in self.records(subject) if r.get("typical")]
        recs.sort(key=lambda r: (
            order.get(r["chapter_index"], 10 ** 9),
            r["chapter_index"],
            r["ts"],
        ))
        picked: list[dict] = []
        used: dict[int, int] = {}
        for r in recs:
            idx = r["chapter_index"]
            if used.get(idx, 0) >= per_chapter:
                continue
            picked.append(r)
            used[idx] = used.get(idx, 0) + 1
            if len(picked) >= max_total:
                break
        return picked

    def review(self, subject: str) -> dict:
        """考试复习汇总：已学章节（知识点去重）+ 典型题 + 未学章节（缺口）。"""
        subj = self.get_subject(subject)
        outline = (subj or {}).get("outline") or []
        by_index = {c.get("index"): c for c in outline if isinstance(c, dict)}
        recs = self.records(subject)

        grouped: dict[int, list[dict]] = {}
        for r in recs:
            grouped.setdefault(r["chapter_index"], []).append(r)

        studied_chapters: list[dict] = []
        all_points: list[str] = []
        seen_points: set[str] = set()
        for idx in sorted(grouped):
            rs = grouped[idx]
            pts: list[str] = []
            for r in rs:
                for p in r.get("points", []):
                    if p and p not in seen_points:
                        seen_points.add(p)
                        all_points.append(p)
                    if p and p not in pts:
                        pts.append(p)
            studied_chapters.append({
                "index": idx,
                "chapter": (by_index.get(idx) or {}).get("chapter") or rs[0]["chapter"],
                "points": pts,
                "record_count": len(rs),
            })

        studied_set = set(grouped)
        gap_chapters = [
            {"index": c["index"], "chapter": c["chapter"]}
            for c in outline
            if isinstance(c, dict) and c.get("index") not in studied_set
        ]

        textbook = ""
        builtin = study_outlines.find_outline(subject)
        if builtin:
            textbook = builtin.get("textbook", "")

        return {
            "subject": subject,
            "textbook": textbook,
            "total_records": len(recs),
            "studied_chapters": studied_chapters,
            "points": all_points,
            "typical_problems": self.pick_typical(subject),
            "gaps": gap_chapters,
        }

    # ------------------------------------------------------------ 编排（用模型）

    def _subject_candidates(self) -> list[dict]:
        """给抽取器看的学科候选（内置 + 库里已存的，去重）。"""
        names: list[str] = study_outlines.names()
        for s in self.list_subjects():
            if s["name"] not in names:
                names.append(s["name"])
        out: list[dict] = []
        for n in names:
            builtin = study_outlines.find_outline(n)
            if builtin:
                chapters = [c.get("chapter", "") for c in builtin.get("outline", [])]
            else:
                subj = self.get_subject(n)
                chapters = [c.get("chapter", "") for c in (subj or {}).get("outline", [])]
            out.append({"name": n, "chapters": chapters})
        return out

    def _resolve_index(self, subj: dict | None, chapter: str, chapter_index) -> int:
        idx = int(chapter_index or 0)
        outline = (subj or {}).get("outline") or []
        if idx and any(c.get("index") == idx for c in outline if isinstance(c, dict)):
            return idx
        ch = (chapter or "").strip()
        if ch:
            for c in outline:
                if not isinstance(c, dict):
                    continue
                cn = str(c.get("chapter", ""))
                if cn and (cn == ch or ch in cn or cn in ch):
                    return int(c.get("index", 0))
        return idx

    def record_question(self, question: str, kind: str = "calc",
                        client=None, model: str | None = None) -> dict | None:
        """数学题解答完成后的自动建档。非数学题直接跳过，不调模型。

        返回 {record, gaps}；不满足抽取条件时返回 {skipped: True, reason: ...}；
        抽取/解析失败返回 {error: ...}。
        """
        if not should_extract(kind):
            return {"skipped": True,
                    "reason": f"kind={kind} 不是数学题（CALC/PROOF/LEAN），不抽取"}
        q = (question or "").strip()
        if not q:
            return None

        subjects = self._subject_candidates()
        if client is not None and model:
            info = extract_study_info(client, model, q, subjects)
        else:
            info = self.extractor(q, subjects) if self.extractor else None
        if not info or not isinstance(info, dict):
            return {"error": "抽取失败（模型未返回有效结果）"}

        subject = str(info.get("subject") or "").strip()
        if not subject:
            return {"error": "抽取结果缺少 subject"}

        subj = self.ensure_subject(subject)
        if subj is None and self.outline_generator:
            chapters = self.outline_generator(subject)
            if chapters:
                subj = self.ensure_subject(subject, outline=chapters, source="generated")

        chapter = str(info.get("chapter") or "").strip()
        chapter_index = self._resolve_index(subj, chapter, info.get("chapter_index"))
        points = info.get("points") or []
        if isinstance(points, str):
            points = [points]
        points = [str(p).strip() for p in points if str(p).strip()]
        typical = bool(info.get("typical"))
        summary = str(info.get("summary") or "").strip()

        record = self.add_record(
            subject=subject,
            chapter=chapter,
            chapter_index=chapter_index,
            kind="question",
            question=q,
            points=points,
            typical=typical,
            summary=summary,
        )
        gaps = self.detect_gaps(subject, chapter_index)
        return {"record": record, "gaps": gaps}

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> dict:
        points = []
        raw = row["points"] or ""
        if raw:
            parsed = _parse_json(raw)
            if isinstance(parsed, list):
                points = [str(p) for p in parsed]
            else:
                points = [raw]
        return {
            "id": int(row["id"]),
            "ts": int(row["ts"]),
            "subject": row["subject"],
            "chapter": row["chapter"],
            "chapter_index": int(row["chapter_index"]),
            "kind": row["kind"],
            "question": row["question"],
            "points": points,
            "typical": bool(row["typical"]),
            "summary": row["summary"],
        }
