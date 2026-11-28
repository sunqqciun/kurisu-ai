#!/usr/bin/env python3
"""屏幕洞察存储：watch_insight 表（独立于长期记忆 facts，独立库 data/watch.db）。

为什么单独一个库、单独一张表：
  * facts 走 MemoryStore（memory.db），是「用户说过的稳定事实」，一条一事、
    冲突覆盖（UNIQUE(subject, topic)），要参与检索和注入；
  * 洞察是「从屏幕活动流里想出来的结论」，是时间序列上的观察，带 evidence
    （聚合了哪几条活动）和「已读」标记，不参与记忆检索/注入。
  两者混在一起会互相污染。
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

import config

# 洞察类型（和设计规格 watch_insight.kind 对应）
KIND_PATTERN = "pattern"        # 跨帧行为模式
KIND_SUGGESTION = "suggestion"  # 主动建议（值得通知）
KIND_CONCERN = "concern"        # 值得留意（分心 / 久坐 / 异常）

VALID_KINDS = {KIND_PATTERN, KIND_SUGGESTION, KIND_CONCERN}

# 库文件：和 memory.db 同目录（config.DATA_DIR），可用 KURISU_WATCH_DB 覆盖。
WATCH_DB_PATH = Path(os.getenv("KURISU_WATCH_DB", "") or (config.DATA_DIR / "watch.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_insight (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           INTEGER NOT NULL,              -- 生成时间
    kind         TEXT    NOT NULL,              -- pattern | suggestion | concern
    text         TEXT    NOT NULL,              -- 洞察/建议正文（一句）
    evidence     TEXT    NOT NULL DEFAULT '',   -- 依据：聚合了哪几条活动
    acknowledged INTEGER NOT NULL DEFAULT 0     -- 用户是否已读
);
CREATE INDEX IF NOT EXISTS idx_watch_insight_ack ON watch_insight(acknowledged, id);
CREATE INDEX IF NOT EXISTS idx_watch_insight_ts   ON watch_insight(ts);
"""


@dataclass
class Insight:
    id: int = 0
    ts: int = 0
    kind: str = KIND_PATTERN
    text: str = ""
    evidence: str = ""
    acknowledged: bool = False


def _now() -> int:
    return int(time.time())


def _clean(text: str, limit: int | None = None) -> str:
    out = " ".join((text or "").split())
    if limit and len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


def _normalize_kind(kind) -> str:
    k = str(kind or "").strip().lower()
    return k if k in VALID_KINDS else KIND_PATTERN


class WatchStore:
    """watch_insight 表的读写。SQLite，线程安全（RLock）。"""

    def __init__(self, db_path: Path | str = WATCH_DB_PATH) -> None:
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

    # ------------------------------------------------------------ 写入

    def add(self, kind: str, text: str, evidence: str = "",
            ts: int | None = None, acknowledged: bool = False) -> Insight:
        """插入一条洞察。返回带 id 的 Insight。"""
        body = _clean(text, 300)
        if not body:
            raise ValueError("洞察正文不能为空")
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "INSERT INTO watch_insight (ts, kind, text, evidence, acknowledged)"
                " VALUES (?, ?, ?, ?, ?)",
                (int(ts or _now()), _normalize_kind(kind), body,
                 _clean(evidence, 400), 1 if acknowledged else 0),
            )
            conn.commit()
            return Insight(id=int(cur.lastrowid or 0), ts=int(ts or _now()),
                           kind=_normalize_kind(kind), text=body,
                           evidence=_clean(evidence, 400),
                           acknowledged=bool(acknowledged))

    def add_many(self, items, ts: int | None = None, evidence: str = "") -> list[Insight]:
        """批量插入。items 为 (kind, text) 或 {'kind':..., 'text':...} 的列表。

        同批共用 evidence（本次思考聚合的那几条活动）。
        """
        saved: list[Insight] = []
        for item in items:
            if isinstance(item, dict):
                kind = item.get("kind", KIND_PATTERN)
                text = item.get("text") or item.get("value") or ""
                ev = item.get("evidence") or evidence
            else:
                kind, text = item[0], item[1]
                ev = evidence
            if not _clean(str(text or ""), 300):
                continue
            saved.append(self.add(kind, str(text), evidence=ev, ts=ts))
        return saved

    # ------------------------------------------------------------ 读取

    @staticmethod
    def _row_to_insight(row: sqlite3.Row) -> Insight:
        return Insight(
            id=int(row["id"]), ts=int(row["ts"]), kind=row["kind"],
            text=row["text"], evidence=row["evidence"],
            acknowledged=bool(row["acknowledged"]),
        )

    def recent(self, limit: int = 20, include_acknowledged: bool = True) -> list[Insight]:
        """最近 N 条，按时间正序返回。"""
        sql = "SELECT * FROM watch_insight"
        if not include_acknowledged:
            sql += " WHERE acknowledged = 0"
        sql += " ORDER BY id DESC LIMIT ?"
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
        return [self._row_to_insight(r) for r in reversed(rows)]

    def unacknowledged(self, limit: int = 20) -> list[Insight]:
        """未读的洞察（托盘清红点用）。"""
        return self.recent(limit=limit, include_acknowledged=False)

    def count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM watch_insight").fetchone()
        return int(row["n"] or 0)

    def count_unacknowledged(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM watch_insight WHERE acknowledged = 0"
            ).fetchone()
        return int(row["n"] or 0)

    def summary(self, recent_limit: int = 20) -> dict:
        """给查询 skill 用：最近洞察/建议 + 未读建议 + 计数（JSON 可序列化）。

        这是「我最近在干嘛 / 有什么建议」这类查询的权威数据来源，
        不掺活动日志（活动日志在 screen_watcher 的 ActivityLog，由 CLI 合并）。
        """
        recent = self.recent(limit=recent_limit)
        unread = self.unacknowledged(limit=recent_limit)

        def _d(i: Insight) -> dict:
            return {
                "id": i.id,
                "ts": i.ts,
                "time": time.strftime("%m-%d %H:%M", time.localtime(i.ts)),
                "kind": i.kind,
                "text": i.text,
                "evidence": i.evidence,
            }

        return {
            "insights": [_d(i) for i in recent if i.kind != KIND_SUGGESTION],
            "suggestions": [_d(i) for i in recent if i.kind == KIND_SUGGESTION],
            "unread_suggestions": [_d(i) for i in unread
                                   if i.kind == KIND_SUGGESTION],
            "counts": {
                "total": self.count(),
                "unread": self.count_unacknowledged(),
            },
        }

    # ------------------------------------------------------------ 修改

    def acknowledge(self, insight_id: int) -> bool:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE watch_insight SET acknowledged = 1 WHERE id = ?",
                (int(insight_id),),
            )
            conn.commit()
            return cur.rowcount > 0

    def acknowledge_all(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE watch_insight SET acknowledged = 1 WHERE acknowledged = 0"
            )
            conn.commit()
            return cur.rowcount

    def clear(self) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("DELETE FROM watch_insight")
            conn.commit()
            return cur.rowcount
