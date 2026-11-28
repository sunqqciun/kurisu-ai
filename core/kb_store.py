#!/usr/bin/env python3
"""知识库存储层：三表结构（kp / kp_stat / kp_touch）+ 归一化去重 + markdown 视图。

## 为什么三张表（结构层 / 观察层 / 提及日志分开）

一个知识点身上有两类信息，变化频率完全不同：

* **结构**（属于哪个学科、第几章、是定理还是定义）——几乎不变
* **观察**（重要度、被问过几次、上次出现时间）——每用一次就变

混在一行里，想重新校准重要度时会把结构信息一起搅乱。所以分成三张表。

`kp_touch` 是**提及日志**，让重要度**可解释、可重算**：
当 agent 说「这条重要度 0.85」，能答出「base 是 0.5，你明确问过 2 次，按公式算出 0.85」。
没有日志就只能说"库里存的 0.85"，说不出来历。

## 重要度公式

    importance = base + (1 - base) * (1 - 0.75 ** mention_count)

## 归一化去重（norm_key）

"Hahn-Banach定理"、"Hahn-Banach 定理"、"hahnbanach定理" 是同一个东西。
norm_key 做两层归一化：先中文→英文（cn2en），再小写 + 去掉空格/连字符差异。
所以「巴拿赫空间」「Banach 空间」「Banach space」都收敛到 "banachspace"。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path

import cn2en  # noqa: E402  中文数学术语 → 英文（norm_key 用）


def data_dir() -> Path:
    """运行期数据目录。优先 KURISU_DATA_DIR，否则项目根 data/（和 study.py 一致）。

    会自动创建目录，保证从空环境（没有 data/）也能直接建库。
    """
    env = os.getenv("KURISU_DATA_DIR", "").strip()
    base = Path(env) if env else (Path(__file__).resolve().parent.parent / "data")
    base.mkdir(parents=True, exist_ok=True)
    return base


DB_PATH = data_dir() / "kb.db"

# 6 门学科（中文名 → 英文 slug）
SUBJECTS: list[tuple[str, str]] = [
    ("近世代数", "abstract_algebra"),
    ("泛函分析", "functional_analysis"),
    ("微分几何", "differential_geometry"),
    ("数据图像处理", "image_data_processing"),
    ("量子计算的数学基础", "math_of_quantum_computing"),
    ("科学计算", "scientific_computing"),
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS subject (
    slug      TEXT PRIMARY KEY,
    name      TEXT NOT NULL,
    overview  TEXT NOT NULL DEFAULT '',
    built_at  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kp (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject       TEXT NOT NULL,
    chapter       TEXT NOT NULL,
    chapter_index INTEGER NOT NULL DEFAULT 0,
    name          TEXT NOT NULL,
    norm_key      TEXT NOT NULL,
    kind          TEXT NOT NULL,
    statement     TEXT NOT NULL DEFAULT '',
    aliases       TEXT NOT NULL DEFAULT '[]',
    created_at    INTEGER NOT NULL DEFAULT 0,
    UNIQUE(subject, norm_key)
);
CREATE INDEX IF NOT EXISTS idx_kp_subject ON kp(subject, chapter_index);

CREATE TABLE IF NOT EXISTS kp_stat (
    kp_id          INTEGER PRIMARY KEY REFERENCES kp(id) ON DELETE CASCADE,
    importance_base REAL   NOT NULL DEFAULT 0.5,
    mention_count  INTEGER NOT NULL DEFAULT 0,
    last_seen      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kp_touch (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    kp_id  INTEGER NOT NULL REFERENCES kp(id) ON DELETE CASCADE,
    ts     INTEGER NOT NULL,
    source TEXT    NOT NULL,
    weight REAL    NOT NULL DEFAULT 1.0
);
CREATE INDEX IF NOT EXISTS idx_kp_touch ON kp_touch(kp_id);

CREATE TABLE IF NOT EXISTS question (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    subject            TEXT NOT NULL,
    chapter            TEXT NOT NULL DEFAULT '',
    statement          TEXT NOT NULL,
    representativeness REAL NOT NULL DEFAULT 0.5,
    added_at           INTEGER NOT NULL DEFAULT 0
);
"""

_SEP = re.compile(r"[\s\-_·\u2013\u2014\u2015]+")
# 名字里带这些词的，动态新建时算「定理」，否则算「概念」
_THEOREM_RE = re.compile(r"定理|引理|命题|推论|公式|不等式|判据|准则")


def norm_key(name: str) -> str:
    """归一化 key：先中文→英文，再小写 + 去掉空格/连字符等分隔符差异。

    "Hahn-Banach 定理" → "hahnbanachtheorem"
    "巴拿赫空间"        → "banachspace"
    "Banach 空间"      → "banachspace"
    "Banach space"     → "banachspace"
    """
    return _SEP.sub("", cn2en.to_english(name or "").lower())


def importance(base: float, mentions: int) -> float:
    """重要度：base + 递减增益。第一次提及涨最多，永远 ≤ 1.0。"""
    base = max(0.0, min(1.0, float(base)))
    mentions = max(0, int(mentions))
    return base + (1.0 - base) * (1.0 - 0.75 ** mentions)


# 学科别名：学习轨迹里可能叫「抽象代数」，知识库叫「近世代数」，是同一门课。
# 提到这两个名字时都归到近世代数。
_SUBJECT_ALIASES = {
    "抽象代数": "近世代数",
    "抽象代数基础": "近世代数",
}


def subject_slug(name: str) -> str | None:
    """把学习轨迹里的学科名解析成知识库 slug。找不到返回 None。"""
    n = (name or "").strip()
    cn = _SUBJECT_ALIASES.get(n, n)
    for chinese, slug in SUBJECTS:
        if chinese == cn:
            return slug
    return None


def kb_dir() -> Path:
    return data_dir() / "knowledge_base"


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    _migrate_if_needed(conn)
    conn.executescript(_SCHEMA)   # 先确保表存在（全新库时还没有 kp 表）
    _recompute_norm_keys(conn)    # 再重算 norm_key（中文→英文）
    return conn


def _migrate_if_needed(conn: sqlite3.Connection) -> None:
    """把旧单表（kp 直接带 importance_base）迁成三表。

    旧表检测：kp 表里有 importance_base 列（新版没有这一列）。
    """
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(kp)")]
    except sqlite3.OperationalError:
        return  # 还没有 kp 表，全新库
    if "importance_base" not in cols:
        return  # 已经是新结构

    # 旧表 → 备份 → 建新表 → 迁移 → 删备份
    conn.execute("ALTER TABLE kp RENAME TO kp_old")
    conn.executescript(_SCHEMA)
    rows = conn.execute(
        "SELECT subject, chapter, chapter_index, kind, name, statement, "
        "importance_base, mention_count FROM kp_old").fetchall()
    for r in rows:
        subject, chapter, ci, kind, name, statement, base, mentions = r
        cur = conn.execute(
            "INSERT INTO kp(subject, chapter, chapter_index, name, norm_key, "
            "kind, statement, aliases, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (subject, chapter, ci, name, norm_key(name), kind, statement,
             "[]", int(time.time())))
        kp_id = cur.lastrowid
        conn.execute(
            "INSERT INTO kp_stat(kp_id, importance_base, mention_count, "
            "last_seen) VALUES(?,?,?,0)",
            (kp_id, base, mentions))
    conn.execute("DROP TABLE kp_old")


def _recompute_norm_keys(conn: sqlite3.Connection) -> None:
    """把旧的中文 norm_key 升级成「中文→英文」的新 norm_key（幂等）。

    之前 norm_key 只做「小写+去分隔符」，中文名保持中文；现在加了 cn2en 中文→
    英文。检测到任何一条 kp 的 norm_key 和 norm_key(name) 不一致就重算整张表。
    """
    rows = conn.execute("SELECT id, name, norm_key FROM kp").fetchall()
    stale = [(i, n, k) for i, n, k in rows if norm_key(n) != k]
    if not stale:
        return
    changed = 0
    for kp_id, name, _ in stale:
        new_key = norm_key(name)
        try:
            conn.execute("UPDATE kp SET norm_key=? WHERE id=?", (new_key, kp_id))
            changed += 1
        except sqlite3.IntegrityError:
            # 同 subject 两个名字翻译后撞 key：保留先者（极罕见）。
            pass
    conn.commit()
    print(f"[kb] norm_key 中文→英文重算：{changed}/{len(stale)} 条")


# ---------------------------------------------------------------- 写入


def set_subject(slug: str, name: str, overview: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO subject(slug, name, overview, built_at) "
            "VALUES(?,?,?,?) "
            "ON CONFLICT(slug) DO UPDATE SET name=excluded.name, "
            "overview=excluded.overview, built_at=excluded.built_at",
            (slug, name, overview, int(time.time())),
        )


def clear_kp(slug: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM kp WHERE subject = ?", (slug,))


def add_kp(slug: str, chapter: str, chapter_index: int, kind: str,
           name: str, statement: str, importance_base: float) -> None:
    """建档一条知识点。norm_key 重复则覆盖（幂等重建）。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO kp(subject, chapter, chapter_index, name, norm_key, "
            "kind, statement, aliases, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(subject, norm_key) DO UPDATE SET "
            "chapter=excluded.chapter, chapter_index=excluded.chapter_index, "
            "kind=excluded.kind, statement=excluded.statement",
            (slug, chapter, chapter_index, name, norm_key(name), kind,
             statement, "[]", int(time.time())),
        )
        kp_id = conn.execute(
            "SELECT id FROM kp WHERE subject=? AND norm_key=?",
            (slug, norm_key(name))).fetchone()[0]
        conn.execute(
            "INSERT INTO kp_stat(kp_id, importance_base, mention_count, "
            "last_seen) VALUES(?,?,0,0) "
            "ON CONFLICT(kp_id) DO UPDATE SET importance_base=excluded.importance_base",
            (kp_id, float(importance_base)),
        )


def add_question(slug: str, chapter: str, statement: str,
                 representativeness: float) -> bool:
    """追加一道题。statement 完全相同则跳过（精确去重）。返回是否加入。"""
    with connect() as conn:
        dup = conn.execute(
            "SELECT 1 FROM question WHERE subject=? AND statement=?",
            (slug, statement)).fetchone()
        if dup:
            return False
        conn.execute(
            "INSERT INTO question(subject, chapter, statement, "
            "representativeness, added_at) VALUES(?,?,?,?,?)",
            (slug, chapter, statement, float(representativeness),
             int(time.time())),
        )
        return True


def _find_kp_id(conn: sqlite3.Connection, slug: str, name: str) -> int | None:
    """按分级策略把一个提及的名字映射到库里某条知识点。

    用户提「Hahn-Banach 定理」，库里可能叫「Hahn-Banach 定理（实形式）」，
    所以不能只做精确匹配。策略（从准到宽）：
      1. 精确 norm_key 相等
      2. 前缀：库里的 norm_key 以「提及的 norm_key」开头（取最短、最接近的）
      3. 包含：提及的 norm_key 包含库里的 norm_key（提及更具体，取最长）
    """
    nk = norm_key(name)
    if not nk:
        return None

    row = conn.execute(
        "SELECT id FROM kp WHERE subject=? AND norm_key=?", (slug, nk)).fetchone()
    if row:
        return row[0]

    rows = conn.execute(
        "SELECT id, norm_key FROM kp WHERE subject=? AND norm_key LIKE ?",
        (slug, nk + "%")).fetchall()
    if rows:
        rows.sort(key=lambda r: len(r[1]))
        return rows[0][0]

    if len(nk) >= 4:
        rows = conn.execute(
            "SELECT id, norm_key FROM kp WHERE subject=? AND ? LIKE '%'||norm_key||'%'",
            (slug, nk)).fetchall()
        if rows:
            rows.sort(key=lambda r: -len(r[1]))
            return rows[0][0]
    return None


def _ensure_subject(conn: sqlite3.Connection, slug: str) -> None:
    """确保 subject 表里有这一科（动态知识库：第一次提到某科时建）。"""
    cn = next((c for c, s in SUBJECTS if s == slug), slug)
    conn.execute(
        "INSERT INTO subject(slug, name, overview, built_at) "
        "VALUES(?,?,?,?) ON CONFLICT(slug) DO NOTHING",
        (slug, cn, f"# {cn}\n\n（知识库随使用自动积累，暂无预置总览。）",
         int(time.time())),
    )


def _create_kp(conn: sqlite3.Connection, slug: str, name: str) -> int | None:
    """新建一条知识点（动态知识库：问到没见过的知识点就建一条）。

    kind 从名字推断；chapter 用「未分类」占位（后续可从题目里带章节）。
    """
    _ensure_subject(conn, slug)
    kind = "theorem" if _THEOREM_RE.search(name or "") else "concept"
    try:
        cur = conn.execute(
            "INSERT INTO kp(subject, chapter, chapter_index, name, norm_key, "
            "kind, statement, aliases, created_at) "
            "VALUES(?,?,0,?,?,?,?,?,?)",
            (slug, "未分类", name, norm_key(name), kind, "", "[]",
             int(time.time())),
        )
        kp_id = cur.lastrowid
        conn.execute(
            "INSERT INTO kp_stat(kp_id, importance_base, mention_count, "
            "last_seen) VALUES(?,0.5,0,0)", (kp_id,),
        )
        return kp_id
    except sqlite3.IntegrityError:
        # UNIQUE(subject, norm_key) 冲突：并发/重复，下次 touch 会命中
        return None


def touch_kp(slug: str, name: str, source: str = "user_question") -> bool:
    """用户提到某知识点 → 有则更新重要度、无则新建，再写一条提及日志。

    动态知识库：不预置 415 条，问到什么才建什么、再问就涨重要度。
    日志是「为什么重要度是 X」的唯一证据来源，所以必须写。
    """
    with connect() as conn:
        kp_id = _find_kp_id(conn, slug, name)
        if kp_id is None:
            kp_id = _create_kp(conn, slug, name)
        if kp_id is None:
            return False
        conn.execute(
            "INSERT INTO kp_touch(kp_id, ts, source, weight) "
            "VALUES(?,?,?,1.0)", (kp_id, int(time.time()), source))
        conn.execute(
            "UPDATE kp_stat SET mention_count = mention_count + 1, "
            "last_seen = ? WHERE kp_id = ?",
            (int(time.time()), kp_id))
        return True


def touch_kp_by_names(slug: str, names: list[str],
                      source: str = "user_question") -> int:
    """批量提及（从题目里识别出的多个定理名）。返回命中的条数。"""
    hit = 0
    for n in names:
        if touch_kp(slug, n, source):
            hit += 1
    return hit


# ---------------------------------------------------------------- 查询


def list_subjects() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT slug, name, built_at FROM subject ORDER BY slug").fetchall()
    return [{"slug": r[0], "name": r[1], "built_at": r[2]} for r in rows]


def list_kp(slug: str) -> list[dict]:
    """按章节返回知识点，每条带计算后的重要度。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT k.chapter, k.chapter_index, k.kind, k.name, k.statement, "
            "s.importance_base, s.mention_count, s.last_seen, k.id "
            "FROM kp k JOIN kp_stat s ON s.kp_id = k.id "
            "WHERE k.subject = ? ORDER BY k.chapter_index, k.id",
            (slug,)).fetchall()
    out = []
    for r in rows:
        out.append({
            "chapter": r[0],
            "chapter_index": r[1],
            "kind": r[2],
            "name": r[3],
            "statement": r[4],
            "importance_base": r[5],
            "mention_count": r[6],
            "last_seen": r[7],
            "id": r[8],
            "importance": round(importance(r[5], r[6]), 3),
        })
    return out


def list_questions(slug: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT chapter, statement, representativeness FROM question "
            "WHERE subject = ? ORDER BY id", (slug,)).fetchall()
    return [{"chapter": r[0], "statement": r[1],
             "representativeness": r[2]} for r in rows]


def touch_log(slug: str, limit: int = 20) -> list[dict]:
    """某学科的提及日志（可追溯）。返回 [(name, ts, source), ...]"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT k.name, t.ts, t.source FROM kp_touch t "
            "JOIN kp k ON k.id = t.kp_id WHERE k.subject = ? "
            "ORDER BY t.ts DESC LIMIT ?", (slug, limit)).fetchall()
    return [{"name": r[0], "ts": r[1], "source": r[2]} for r in rows]


def search(slug: str, query: str, limit: int = 10) -> list[dict]:
    """按名字/陈述关键词搜索知识点。"""
    q = (query or "").strip()
    if not q:
        return []
    with connect() as conn:
        rows = conn.execute(
            "SELECT k.name, k.chapter, k.kind, k.statement, "
            "s.importance_base, s.mention_count "
            "FROM kp k JOIN kp_stat s ON s.kp_id = k.id "
            "WHERE k.subject = ? AND (k.name LIKE ? OR k.statement LIKE ?) "
            "ORDER BY k.chapter_index LIMIT ?",
            (slug, f"%{q}%", f"%{q}%", limit)).fetchall()
    return [{"name": r[0], "chapter": r[1], "kind": r[2],
             "statement": r[3], "importance": round(importance(r[4], r[5]), 3)}
            for r in rows]


# ---------------------------------------------------------------- 渲染


_KIND_CN = {
    "definition": "定义", "theorem": "定理", "corollary": "推论",
    "lemma": "引理", "proposition": "命题",
}


def render_framework(slug: str, name: str) -> str:
    kps = list_kp(slug)
    if not kps:
        return f"# {name} · 知识框架\n\n（暂无知识点，随使用自动积累。）\n"
    lines = [f"# {name} · 知识框架", ""]
    cur_chapter = None
    for k in kps:
        if k["chapter"] != cur_chapter:
            cur_chapter = k["chapter"]
            lines += ["", f"## {cur_chapter}", ""]
        kind = _KIND_CN.get(k["kind"], k["kind"])
        mention = (f"，提及 {k['mention_count']} 次"
                   if k["mention_count"] else "")
        lines.append(f"- **{k['name']}**（{kind}，重要度 {k['importance']:.2f}{mention}）")
        if k["statement"]:
            lines.append(f"  {k['statement']}")
    lines.append("")
    return "\n".join(lines)


def render_questions(slug: str, name: str) -> str:
    qs = list_questions(slug)
    lines = [f"# {name} · 题库", ""]
    if not qs:
        lines.append("（还没有题目。你给一道，这里加一道。）")
        lines.append("")
        return "\n".join(lines)
    cur_chapter = None
    for q in qs:
        if q["chapter"] and q["chapter"] != cur_chapter:
            cur_chapter = q["chapter"]
            lines += ["", f"## {cur_chapter}", ""]
        lines.append(f"- [代表性 {q['representativeness']:.2f}] {q['statement']}")
    lines.append("")
    return "\n".join(lines)


def render_index() -> str:
    subjects = list_subjects()
    lines = ["# 知识库 Knowledge Base", "", "以下学科已建立知识库：", ""]
    for s in subjects:
        lines.append(f"- **{s['name']}** → `{s['slug']}/`")
    if not subjects:
        lines.append("（尚未建立任何学科）")
    lines += ["", "结构：每个学科文件夹下有 `_overview.md`（总览）、"
              "`_framework.md`（知识框架）、`_questions.md`（题库）。"]
    return "\n".join(lines) + "\n"


def write_all_views() -> None:
    """把 SQLite 里的内容渲染成 markdown 文件（含根索引）。"""
    root = kb_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / "_INDEX.md").write_text(render_index(), encoding="utf-8")

    for name, slug in SUBJECTS:
        subj_dir = root / slug
        with connect() as conn:
            row = conn.execute(
                "SELECT overview FROM subject WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            continue
        subj_dir.mkdir(parents=True, exist_ok=True)
        (subj_dir / "_overview.md").write_text(row[0], encoding="utf-8")
        (subj_dir / "_framework.md").write_text(
            render_framework(slug, name), encoding="utf-8")
        (subj_dir / "_questions.md").write_text(
            render_questions(slug, name), encoding="utf-8")
