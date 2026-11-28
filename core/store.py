#!/usr/bin/env python3
"""长期记忆存储：SQLite。

两条硬约束在这里用数据结构保证，而不是靠 prompt 祈祷：
  * 一条一事 —— 一行就是一个原子事实（topic + value + evidence）。
  * 冲突覆盖 —— UNIQUE(subject, topic)，同一个 topic 物理上只可能有一行。
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from config import DB_PATH, LTM_MAX_VALUE_CHARS, SUBJECT

# 事实来源
SOURCE_USER = "user_stated"        # 用户原话直说
SOURCE_INFERRED = "assistant_inferred"  # 助理推断
SOURCE_MANUAL = "manual"           # 用户用 /memory add 手工写的

# 状态
STATUS_CONFIRMED = "confirmed"
STATUS_PENDING = "pending"
STATUS_SUPERSEDED = "superseded"

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject       TEXT    NOT NULL DEFAULT 'user',
    topic         TEXT    NOT NULL,
    value         TEXT    NOT NULL,
    evidence      TEXT    NOT NULL DEFAULT '',
    source        TEXT    NOT NULL DEFAULT 'user_stated',
    status        TEXT    NOT NULL DEFAULT 'confirmed',
    importance    INTEGER NOT NULL DEFAULT 2,
    confidence    REAL    NOT NULL DEFAULT 0.5,
    turn_created  INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL DEFAULT 0,
    updated_at    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (subject, topic)
);
CREATE INDEX IF NOT EXISTS idx_facts_status  ON facts(subject, status);
CREATE INDEX IF NOT EXISTS idx_facts_updated ON facts(subject, updated_at);

-- 情节记忆：原始对话流。和 facts 分开存 —— facts 只放「稳定事实」，
-- 这里放「我们经历过什么」，用于跨会话连续性和按需回忆。
CREATE TABLE IF NOT EXISTS turns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            INTEGER NOT NULL,
    role          TEXT    NOT NULL,
    text          TEXT    NOT NULL,
    session       TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_turns_ts ON turns(ts);
"""


@dataclass
class Fact:
    id: int = 0
    subject: str = SUBJECT
    topic: str = ""
    value: str = ""
    evidence: str = ""
    source: str = SOURCE_USER
    status: str = STATUS_CONFIRMED
    importance: int = 2
    confidence: float = 0.5
    turn_created: int = 0
    created_at: int = 0
    updated_at: int = 0
    replaced: bool = field(default=False, compare=False)


def _now() -> int:
    return int(time.time())


def _clean(text: str, limit: int | None = None) -> str:
    """压掉空白与换行：长期记忆里不允许出现多行散文。"""
    out = " ".join((text or "").split())
    if limit and len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


class MemoryStore:
    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------ 情节记忆（turns）

    MAX_TURN_CHARS = 4000

    def append_turn(self, role: str, text: str, session: str = "",
                    ts: int | None = None) -> int:
        """记一条原始对话。图片/多模态内容只留文字部分。"""
        role = (role or "").strip()
        if role not in {"user", "assistant"}:
            return 0
        body = _clean(text, self.MAX_TURN_CHARS)
        if not body:
            return 0
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "INSERT INTO turns (ts, role, text, session) VALUES (?, ?, ?, ?)",
                (int(ts or _now()), role, body, session or ""),
            )
            conn.commit()
            return int(cur.lastrowid or 0)

    def recent_turns(self, limit: int = 40) -> list[dict]:
        """最近 N 条对话，按时间正序返回。"""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, ts, role, text FROM turns ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def last_turn_ts(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT MAX(ts) AS ts FROM turns").fetchone()
        return int(row["ts"] or 0) if row else 0

    def count_turns(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM turns").fetchone()
        return int(row["n"] or 0)

    def search_turns(self, query: str, limit: int = 3,
                     exclude_recent: int = 40,
                     max_age_days: int = 120) -> list[dict]:
        """按关键词在旧对话里找相关片段（排除最近 N 条，避免重复注入）。

        用 jieba 分词 + 词重合打分；纯本地、零 API。找不到就返回空。
        """
        q = (query or "").strip()
        if not q:
            return []
        try:
            import jieba
        except ImportError:
            return []

        def tokens(text: str) -> set[str]:
            return {t for t in jieba.lcut(text or "")
                    if len(t) >= 2 and not t.isspace()}

        q_tokens = tokens(q)
        if not q_tokens:
            return []
        cutoff = _now() - max(1, max_age_days) * 86400
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, ts, role, text FROM turns "
                "WHERE ts >= ? ORDER BY id DESC LIMIT 800",
                (cutoff,),
            ).fetchall()
        if not rows:
            return []
        recent_ids = {r["id"] for r in rows[:max(0, exclude_recent)]}
        scored = []
        for row in rows:
            if row["id"] in recent_ids:
                continue
            score = len(q_tokens & tokens(row["text"]))
            if score <= 0:
                continue
            scored.append((score, row["ts"], dict(row)))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [item[2] for item in scored[:max(1, int(limit))]]

    # ------------------------------------------------------------ 写入

    def upsert(self, fact: Fact, turn: int = 0) -> Fact:
        """写入一条事实。同一 topic 已存在则直接覆盖（清单第 3 条）。"""
        topic = _clean(fact.topic, 80)
        value = _clean(fact.value, LTM_MAX_VALUE_CHARS)
        if not topic or not value:
            raise ValueError("topic 和 value 都不能为空")

        now = _now()
        with self._lock, closing(self._connect()) as conn:
            existing = conn.execute(
                "SELECT id, value FROM facts WHERE subject = ? AND topic = ?",
                (fact.subject, topic),
            ).fetchone()

            replaced = bool(existing and existing["value"] != value)
            if existing:
                # 旧值被推翻：留痕后同一行覆盖，绝不留第二行。
                conn.execute(
                    """
                    UPDATE facts
                       SET value = ?, evidence = ?, source = ?, status = ?,
                           importance = ?, confidence = ?,
                           turn_created = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (
                        value,
                        _clean(fact.evidence, 200),
                        fact.source,
                        fact.status,
                        max(1, min(3, int(fact.importance))),
                        float(fact.confidence),
                        turn or fact.turn_created,
                        now,
                        existing["id"],
                    ),
                )
                fact.id = int(existing["id"])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO facts
                        (subject, topic, value, evidence, source, status,
                         importance, confidence, turn_created, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fact.subject,
                        topic,
                        value,
                        _clean(fact.evidence, 200),
                        fact.source,
                        fact.status,
                        max(1, min(3, int(fact.importance))),
                        float(fact.confidence),
                        turn,
                        now,
                        now,
                    ),
                )
                fact.id = int(cur.lastrowid)

            conn.commit()

        fact.topic = topic
        fact.value = value
        fact.replaced = replaced
        return fact

    def add_manual(self, topic: str, value: str) -> Fact:
        """用户手工写入 = 用户说的，直接算已确认事实。"""
        return self.upsert(
            Fact(
                topic=topic,
                value=value,
                evidence="(用户通过 /memory add 手工写入)",
                source=SOURCE_MANUAL,
                status=STATUS_CONFIRMED,
                importance=3,
                confidence=1.0,
            )
        )

    # ------------------------------------------------------------ 读取

    def all_facts(self, include_superseded: bool = False) -> list[Fact]:
        sql = "SELECT * FROM facts WHERE subject = ?"
        if not include_superseded:
            sql += " AND status != 'superseded'"
        sql += " ORDER BY importance DESC, updated_at DESC"
        with closing(self._connect()) as conn:
            return [self._row_to_fact(r) for r in conn.execute(sql, (SUBJECT,))]

    def injectable(self) -> list[Fact]:
        """可以进上下文的候选事实。

        清单第 1 条：助理推断的东西不算事实，永远不进注入池。

        已确认（confirmed）的事实全量进入候选，它们是「用户说过的事实」。

        待确认（pending）的事实**不在这里过滤掉**——这样问起来还能召回，
        但它们带的不确定性必须保留（清单第 6 条），所以由 retrieval 用一个
        更高的分数门槛来管：不容易被召回，召回了也会被标注成「你猜的」。
        """
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT * FROM facts
                 WHERE subject = ?
                   AND status IN ('confirmed', 'pending')
                   AND source != 'assistant_inferred'
                 ORDER BY importance DESC, updated_at DESC
                """,
                (SUBJECT,),
            ).fetchall()
        return [self._row_to_fact(r) for r in rows]

    def confirmed_only(self) -> list[Fact]:
        """只要已确认的事实，全部当作确定信息使用。"""
        return [f for f in self.injectable() if f.status == STATUS_CONFIRMED]

    def core_facts(self, min_importance: int = 3, limit: int = 8) -> list[Fact]:
        """核心身份信息：重要度高、已确认的事实。

        这些会让模型「一直认识你」，不参与关键词检索——
        因为「你还记得我吗」这种泛问关键词是命中不了的，
        如果只靠检索，模型就会答「我不记得」。
        """
        facts = [
            f for f in self.injectable()
            if f.status == STATUS_CONFIRMED and f.importance >= min_importance
        ]
        facts.sort(key=lambda f: (-f.importance, -f.updated_at))
        return facts[:limit]

    def get(self, fact_id: int) -> Fact | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM facts WHERE id = ? AND subject = ?", (fact_id, SUBJECT)
            ).fetchone()
        return self._row_to_fact(row) if row else None

    def count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM facts WHERE subject = ? AND status != 'superseded'",
                (SUBJECT,),
            ).fetchone()
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------ 修改

    def delete(self, fact_id: int) -> bool:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "DELETE FROM facts WHERE id = ? AND subject = ?", (fact_id, SUBJECT)
            )
            conn.commit()
            return cur.rowcount > 0

    def confirm(self, fact_id: int) -> bool:
        """把一条 pending 提为已确认事实（清单第 5 条：人来拍板）。"""
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                """
                UPDATE facts
                   SET status = 'confirmed', confidence = 1.0, source = 'user_stated',
                       updated_at = ?
                 WHERE id = ? AND subject = ?
                """,
                (_now(), fact_id, SUBJECT),
            )
            conn.commit()
            return cur.rowcount > 0

    def clear(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("DELETE FROM facts WHERE subject = ?", (SUBJECT,))
            conn.commit()
            return cur.rowcount

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _row_to_fact(row: sqlite3.Row) -> Fact:
        return Fact(
            id=int(row["id"]),
            subject=row["subject"],
            topic=row["topic"],
            value=row["value"],
            evidence=row["evidence"],
            source=row["source"],
            status=row["status"],
            importance=int(row["importance"]),
            confidence=float(row["confidence"]),
            turn_created=int(row["turn_created"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )
