#!/usr/bin/env python3
"""知识库内容生成：调 DeepSeek API 生成总览和知识框架。

**这里没有写死任何内容**——定理、定义、重要度全是 DeepSeek 现场生成的。
本模块只负责「怎么问」，不负责「答案是什么」。
"""

from __future__ import annotations

import json
import os
import re

from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = os.getenv("KURISU_KB_MODEL", "deepseek-chat")


def _make_client():
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None
    from openai import OpenAI  # noqa: PLC0415
    return OpenAI(api_key=api_key, base_url="https://api.deepseek.com")


def extract_json(text: str):
    """从模型输出里抠出 JSON。DeepSeek 偶尔会包 markdown 围栏、加前言，甚至用单引号。"""
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 模型有时输出 Python 风格单引号 dict；ast.literal_eval 只解析字面量，安全
        import ast
        return ast.literal_eval(text)


_OVERVIEW_PROMPT = (
    "你是大学数学课程的整理助手。请为《{name}》写一份系统总览"
    "（给 AI 读，也给复习的人看）。\n\n"
    "要求（markdown 格式）：\n"
    "- 一句话定位这门课研究什么\n"
    "- 先修课程\n"
    "- 主要分支/板块\n"
    "- 章节脉络（各章讲什么、前后依赖关系）\n"
    "- 重点与难点\n\n"
    "控制在 350 字以内，条理清晰，用标题分层。"
)

_FRAMEWORK_PROMPT = (
    "你是大学数学课程的整理助手。请为《{name}》整理一份「精炼版知识框架」。\n\n"
    "要求：\n"
    "1. 列出这门课的主要章节（5~8 章，按国内通用教材的划分）\n"
    "2. 每章给出 8~15 条核心知识点（定义/定理/推论/引理），宁缺毋滥，"
    "只保留最核心、最能代表该章内容的\n"
    "3. 每条知识点：\n"
    "   - kind：definition / theorem / corollary / lemma / proposition\n"
    "   - name：规范中文名（如「拉格朗日定理」「群」）\n"
    "   - statement：精确陈述，数学符号用 LaTeX（$...$）\n"
    "   - importance：0~1 的小数，表示这条在这门课里的核心程度"
    "（基本定义和核心定理给 0.8 以上，边缘推论给 0.4 左右）\n\n"
    "只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块围栏。格式：\n"
    '{{"chapters":[{{"title":"第1章 群","items":['
    '{{"kind":"theorem","name":"拉格朗日定理",'
    '"statement":"设 $G$ 是有限群，$H$ 是其子群，则 $|G|=|H|[G:H]$。",'
    '"importance":0.85}}]}}]}}'
)


def generate_overview(subject_name: str, client=None, model: str = DEFAULT_MODEL) -> str:
    client = client or _make_client()
    if client is None:
        raise RuntimeError("没有 DEEPSEEK_API_KEY")
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user",
                   "content": _OVERVIEW_PROMPT.format(name=subject_name)}],
        temperature=0.3,
        max_tokens=900,
    )
    return (resp.choices[0].message.content or "").strip()


def generate_framework(subject_name: str, client=None, model: str = DEFAULT_MODEL) -> dict:
    """返回 {'chapters': [{title, items:[{kind,name,statement,importance}]}]}"""
    client = client or _make_client()
    if client is None:
        raise RuntimeError("没有 DEEPSEEK_API_KEY")
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user",
                   "content": _FRAMEWORK_PROMPT.format(name=subject_name)}],
        temperature=0.2,
        max_tokens=6000,
    )
    return extract_json(resp.choices[0].message.content or "")


_QUESTION_JUDGE_PROMPT = (
    "你在维护一个数学题库。现在要判断一道新题是否值得收进题库。\n\n"
    "新题（章节：{chapter}）：\n{statement}\n\n"
    "该章节已有的题：\n{existing}\n\n"
    "请判断：\n"
    "1. representativeness：0~1 的小数，表示这道题对该章节核心知识点的代表程度\n"
    "2. redundant：true/false，这道题是否和已有某题题型重合、且不如它有意义"
    "（重合且没有新价值就判 true）\n"
    "3. reason：一句话理由（中文）\n\n"
    "只输出 JSON（**键和字符串必须用双引号**），格式："
    '{{"representativeness":0.8,"redundant":false,"reason":"..."}}'
)


def judge_question(subject_name: str, chapter: str, statement: str,
                   existing: list[str], client=None,
                   model: str = DEFAULT_MODEL) -> dict:
    """判断新题的代表性和是否冗余。返回 {representativeness, redundant, reason}。"""
    client = client or _make_client()
    if client is None:
        raise RuntimeError("没有 DEEPSEEK_API_KEY")
    existing_text = "\n".join(f"- {s}" for s in existing) or "（还没有题）"
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": _QUESTION_JUDGE_PROMPT.format(
            chapter=chapter or "未标注", statement=statement,
            existing=existing_text)}],
        temperature=0.2,
        max_tokens=400,
    )
    data = extract_json(resp.choices[0].message.content or "")
    return {
        "representativeness": float(data.get("representativeness", 0.5)),
        "redundant": bool(data.get("redundant", False)),
        "reason": str(data.get("reason", "")),
    }
