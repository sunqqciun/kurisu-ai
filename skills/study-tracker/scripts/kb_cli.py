#!/usr/bin/env python3
"""知识库 CLI。Kurisu 通过 run_program 调用，也可直接命令行跑。

子命令：
  build --subject 泛函分析        建某学科（总览 + 知识框架）
  build-all                       建全部 6 个学科
  add-question ...                追加一道题（去重）
  touch ...                       用户提及某定理 → 重要度提升
  review --subject 泛函分析       按重要度列出知识点
  list                            列出已建学科

运行（用项目解释器，不要用 python/python3，它们不在 PATH 上）：
  D:/anaconda3/envs/py310/python.exe skills/study-tracker/scripts/kb_cli.py build-all
"""

from __future__ import annotations

import sys
from pathlib import Path

_CORE = Path(__file__).resolve().parent
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))

import kb_generate  # noqa: E402
import kb_store  # noqa: E402


def _resolve(name: str) -> tuple[str, str]:
    """把「泛函分析」或「functional_analysis」解析成 (中文名, slug)。"""
    for cn, slug in kb_store.SUBJECTS:
        if name in (cn, slug):
            return cn, slug
    # 未知学科：直接当名字用
    return name, name


def cmd_build(name: str, client=None) -> int:
    cn, slug = _resolve(name)
    print(f"[总览] {cn} …")
    overview = kb_generate.generate_overview(cn, client=client)
    print(f"[框架] {cn} …")
    framework = kb_generate.generate_framework(cn, client=client)

    chapters = framework.get("chapters", [])
    kb_store.set_subject(slug, cn, overview)
    kb_store.clear_kp(slug)
    n_items = 0
    for i, ch in enumerate(chapters, 1):
        title = ch.get("title", f"第{i}章")
        for it in ch.get("items", []):
            kb_store.add_kp(
                slug, title, i,
                str(it.get("kind", "theorem")).lower(),
                str(it.get("name", "")).strip(),
                str(it.get("statement", "")).strip(),
                float(it.get("importance", 0.5)),
            )
            n_items += 1
    kb_store.write_all_views()
    print(f"完成：{cn} → {slug}/（{len(chapters)} 章，{n_items} 条）")
    return 0


def cmd_build_all() -> int:
    client = kb_generate._make_client()
    if client is None:
        print("错误：没有 DEEPSEEK_API_KEY（在 .env 里配一下）")
        return 1
    ok = 0
    for cn, slug in kb_store.SUBJECTS:
        print(f"\n===== {cn}（{slug}）=====")
        try:
            cmd_build(cn, client=client)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ {cn} 失败：{type(exc).__name__}: {exc}")
    print(f"\n建好 {ok}/{len(kb_store.SUBJECTS)} 个学科")
    return 0 if ok == len(kb_store.SUBJECTS) else 1


def cmd_add_question(subject: str, chapter: str, statement: str,
                     reps: float | None, judge: bool = True) -> int:
    cn, slug = _resolve(subject)
    # 开了 judge：让 DeepSeek 判断代表性 + 是否和已有题重合（重合且更没意义就不加）
    if judge and reps is None:
        try:
            existing = [q["statement"] for q in kb_store.list_questions(slug)]
            verdict = kb_generate.judge_question(cn, chapter, statement, existing)
            if verdict["redundant"]:
                print(f"未加入：{verdict['reason']}")
                return 1
            reps = verdict["representativeness"]
        except Exception as exc:  # noqa: BLE001
            print(f"  代表性判断失败（跳过，用默认值）：{type(exc).__name__}: {exc}")
            reps = 0.5
    if reps is None:
        reps = 0.5
    added = kb_store.add_question(slug, chapter, statement, reps)
    if added:
        kb_store.write_all_views()
        print(f"已加入 {cn} 题库（章节：{chapter or '未标'}，代表性 {reps:.2f}）")
    else:
        print("未加入：题库里已有完全相同的题目。")
    return 0


def cmd_search(subject: str, query: str, limit: int = 10) -> int:
    cn, slug = _resolve(subject)
    results = kb_store.search(slug, query, limit)
    if not results:
        print(f"{cn} 里没找到「{query}」相关的知识点。")
        return 1
    print(f"{cn} 里匹配「{query}」的 {len(results)} 条：")
    for r in results:
        print(f"  {r['importance']:.2f}  [{r['kind']:10}] {r['name']}"
              f"  （{r['chapter']}）")
    return 0


def cmd_touch(subject: str, name: str) -> int:
    cn, slug = _resolve(subject)
    hit = kb_store.touch_kp(slug, name)
    if hit:
        kb_store.write_all_views()
        print(f"已提升「{name}」的重要度（用户提及 +1）。")
    else:
        print(f"没找到「{name}」，重要度不变。")
    return 0 if hit else 1


def cmd_review(subject: str, top: int = 20) -> int:
    cn, slug = _resolve(subject)
    kps = sorted(kb_store.list_kp(slug),
                 key=lambda k: -k["importance"])[:top]
    if not kps:
        print(f"{cn} 还没有知识框架。先跑 build。")
        return 1
    print(f"{cn} 重要度最高的 {len(kps)} 条：")
    for k in kps:
        print(f"  {k['importance']:.2f}  [{k['kind']:10}] {k['name']}"
              f"  （{k['chapter']}）")
    return 0


def cmd_list() -> int:
    subs = kb_store.list_subjects()
    if not subs:
        print("还没有建任何学科。")
        return 0
    for s in subs:
        print(f"  {s['name']}  →  {s['slug']}/")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(__doc__)
        return 2

    cmd = args[0]
    rest = args[1:]

    def arg(flag: str, default: str = "") -> str:
        if flag in rest:
            i = rest.index(flag)
            return rest[i + 1] if i + 1 < len(rest) else default
        return default

    if cmd == "build":
        return cmd_build(arg("--subject"))
    if cmd == "build-all":
        return cmd_build_all()
    if cmd == "add-question":
        reps = arg("--reps")
        judge = "--no-judge" not in rest
        return cmd_add_question(
            arg("--subject"), arg("--chapter"), arg("--statement"),
            float(reps) if reps else None, judge=judge)
    if cmd == "touch":
        return cmd_touch(arg("--subject"), arg("--name"))
    if cmd == "review":
        top = arg("--top", "20")
        return cmd_review(arg("--subject"), int(top))
    if cmd == "search":
        limit = arg("--limit", "10")
        return cmd_search(arg("--subject"), arg("--query"), int(limit))
    if cmd == "list":
        return cmd_list()
    print(f"未知子命令：{cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
