#!/usr/bin/env python3
"""study.py —— 学习轨迹的命令行入口（供 run_program 调用，JSON 输出）。

它只做薄薄一层：把子命令翻译成 core/study.py 的调用，结果打到 stdout。
**所有逻辑都在 core/study.py**，这里不含业务判断。

子命令：
    subjects              列出内置 + 库里已存的学科
    outline  <学科>       看某学科的大纲
    records  <学科>       看某学科的学习记录
    review   <学科>       复习汇总（已学章节/知识点/典型题/缺口）
    gaps     <学科> <序号> 问第 N 章时检测缺口
    add      ...          手工加一条记录（确定性，不调模型）

退出码：0 = 成功；2 = 输入非法 / 参数缺失。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 强制 stdout 用 UTF-8：Windows 控制台默认 GBK，会把中文 JSON 打成乱码，
# 下游（run_program / 自检）按 UTF-8 解码就会出错。这里统一成 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# 被测代码在 core/（脚本在 skills/study-tracker/scripts/，往上三层是项目根）
_CORE = Path(__file__).resolve().parents[3] / "core"
if _CORE.is_dir() and str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

import study  # noqa: E402


def emit(payload: dict, code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="学习轨迹数据层命令行入口")
    ap.add_argument("--db", default=None,
                    help="SQLite 库路径（默认 data/study.db）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("subjects", help="列出学科")

    p = sub.add_parser("outline", help="看某学科大纲")
    p.add_argument("name")

    p = sub.add_parser("records", help="看某学科学习记录")
    p.add_argument("name")

    p = sub.add_parser("review", help="复习汇总")
    p.add_argument("name")

    p = sub.add_parser("gaps", help="问第 N 章时检测缺口")
    p.add_argument("name")
    p.add_argument("index", type=int)

    p = sub.add_parser("add", help="手工加一条记录（确定性）")
    p.add_argument("--subject", required=True)
    p.add_argument("--chapter", required=True)
    p.add_argument("--index", type=int, default=0, dest="chapter_index")
    p.add_argument("--kind", default="question")
    p.add_argument("--question", default="")
    p.add_argument("--points", nargs="*", default=[])
    p.add_argument("--typical", action="store_true")
    p.add_argument("--summary", default="")
    return ap


def handle(args: argparse.Namespace, store: study.StudyStore) -> dict:
    cmd = args.cmd
    if cmd == "subjects":
        return {
            "builtin": study.study_outlines.names(),
            "stored": store.list_subjects(),
        }
    if cmd == "outline":
        subj = store.get_subject(args.name)
        if subj is None:
            builtin = study.study_outlines.find_outline(args.name)
            if builtin:
                return {"name": builtin["name"], "textbook": builtin.get("textbook", ""),
                        "source": "builtin", "outline": builtin.get("outline", [])}
            return {"error": f"没有学科「{args.name}」的大纲", "name": args.name}
        return subj
    if cmd == "records":
        return {"subject": args.name, "records": store.records(args.name)}
    if cmd == "review":
        return store.review(args.name)
    if cmd == "gaps":
        return store.detect_gaps(args.name, args.index)
    if cmd == "add":
        record = store.add_record(
            subject=args.subject,
            chapter=args.chapter,
            chapter_index=args.chapter_index,
            kind=args.kind,
            question=args.question,
            points=args.points,
            typical=args.typical,
            summary=args.summary,
        )
        return {"record": record}
    return {"error": f"未知子命令 {cmd}"}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = study.StudyStore(args.db)
    try:
        payload = handle(args, store)
    except ValueError as exc:
        return emit({"error": str(exc)}, 2)
    return emit(payload)


if __name__ == "__main__":
    sys.exit(main())
