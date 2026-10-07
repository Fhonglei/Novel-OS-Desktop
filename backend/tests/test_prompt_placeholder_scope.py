"""占位符只许在 INPUT 段声明一次，不许在正文里当变量名引用。

## 这个缺陷长什么样

提示词渲染是无条件字符串替换。所以在 RULES 段写：

    3. 红线通常在 `{{context_packet}}` 的 Redline 部分明确列出。

作者的本意是「引用那个变量的名字」，实际效果是**把整份设定包再内联一遍**。
实测一次整章生成：23 次调用里有 7 次把设定包内联了两遍。

## 为什么这不只是浪费 token

设定包的体积随项目增长——第 1 章几百字符，第 100 章可能上万。重复内联把
全链最大的那份输入直接翻倍，撞模型窗口的风险也翻倍。而且渲染后的 `##`
小节标题会与提示词自身的 `## RULES`、`## ROLE` 同级，段落结构被打乱，
模型更难分清哪部分是设定、哪部分是给它的指令。

## 正确写法

- INPUT 段声明：``- `{{context_packet}}`：已确认的设定与正文上下文。``
- 正文里引用：``不编造 `context_packet` 中不存在的设定``（裸名，不带花括号）

后者是本仓库既有的写法（例如 prose_writer/v1.md 引用
`chapter_blueprint.scene_list` 时就是裸名）。
"""

from __future__ import annotations

import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"

#: INPUT 段的声明行形状：`- `{{name}}`：说明`。
_DECLARATION = re.compile(r"^\s*-\s+`\{\{(\w+)\}\}`[：:]")

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")

#: 会把大段内容内联进来的占位符。
#:
#: 只列「载荷型」的：这些变量的值是设定包、正文、蓝图这类可能很长且会随项目
#: 增长的东西，重复内联的代价随使用增长。像 `{{output_schema}}` 这种体积固定
#: 的不在此列——它在 OUTPUT 段被再次引用是既有写法，改动会波及全部 25 份
#: 提示词而收益有限，属于另一件事。
_PAYLOAD_PLACEHOLDERS = frozenset({
    "context_packet",
    "chapter_blueprint",
    "retrieved_data",
    "preceding_text",
    "source_text",
    "existing_outlines",
    "prose_draft",
    "findings",
})


def _is_delimited_summary_input(relative_path: str, lines: list[str], index: int) -> bool:
    """仅认可摘要v2的成对原文边界；它仍必须位于INPUT且全文只出现一次。

    保留原始换行和空格才能核对证据偏移，所以该输入不再夹在Markdown声明的反引号中。
    不豁免其他模板、字段或RULES里的重复内联。
    """
    if relative_path != "summarizer/v2.md" or not 0 < index < len(lines) - 1:
        return False
    if [line.strip() for line in lines[index - 1:index + 2]] != [
        "<summary_source_text>", "{{source_text}}", "</summary_source_text>",
    ]:
        return False
    headers = [line.strip() for line in lines[:index] if line.startswith("## ")]
    if not headers or headers[-1] != "## INPUT":
        return False
    return _PLACEHOLDER.findall("\n".join(lines)).count("source_text") == 1


def _offenders() -> list[str]:
    """返回所有「在非声明行内联载荷型占位符」的位点。"""
    found: list[str] = []
    for path in sorted(PROMPTS_DIR.rglob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        rel = path.relative_to(PROMPTS_DIR)
        for lineno, line in enumerate(lines, 1):
            if _DECLARATION.match(line):
                continue
            if _is_delimited_summary_input(rel.as_posix(), lines, lineno - 1):
                continue
            for match in _PLACEHOLDER.finditer(line):
                if match.group(1) in _PAYLOAD_PLACEHOLDERS:
                    rel = path.relative_to(PROMPTS_DIR)
                    found.append(f"{rel}:{lineno} 内联了 {{{{{match.group(1)}}}}}")
    return found


def test_payload_placeholders_appear_only_in_input_declarations() -> None:
    """载荷型占位符只许出现在 INPUT 段的声明行。

    这条红了，处置是把那一处的 `{{name}}` 改成裸名 `name`——不是把变量名
    加进 `_PAYLOAD_PLACEHOLDERS` 的豁免清单（那等于把缺陷改成配置）。
    """
    offenders = _offenders()
    assert not offenders, (
        "以下位置把载荷型占位符内联进了正文，会让整份内容重复出现一遍：\n  "
        + "\n  ".join(offenders)
        + "\n改成裸名引用（去掉花括号），例如 `context_packet`。"
    )


def test_guard_can_actually_see_violations(tmp_path: Path) -> None:
    """守卫本身要能认出违规，否则「零违规」可能只是正则写坏了。

    上一条断言的是「找不到违规」——而一个永远返回空列表的检测器也满足它。
    所以这里用一份人造的违规文本验证检测逻辑真的会命中。
    """
    sample = "\n".join([
        "## INPUT",
        "",
        "- `{{context_packet}}`：已确认的设定。",   # 声明行，不该命中
        "",
        "## RULES",
        "",
        "1. 依据 `{{context_packet}}` 判断。",       # 非声明行，该命中
        "2. 依据 `context_packet` 判断。",           # 裸名，不该命中
    ])
    hits = [
        lineno
        for lineno, line in enumerate(sample.splitlines(), 1)
        if not _DECLARATION.match(line)
        for match in _PLACEHOLDER.finditer(line)
        if match.group(1) in _PAYLOAD_PLACEHOLDERS
    ]
    assert hits == [7], f"检测逻辑应只命中第 7 行，实际命中 {hits}"


def test_summary_delimited_input_exception_is_narrow_and_unique() -> None:
    valid = ["## INPUT", "<summary_source_text>", "{{source_text}}", "</summary_source_text>"]
    assert _is_delimited_summary_input("summarizer/v2.md", valid, 2)
    assert not _is_delimited_summary_input("summarizer/v1.md", valid, 2)
    assert not _is_delimited_summary_input("prose_writer/v2.md", valid, 2)
    assert not _is_delimited_summary_input("summarizer/v2.md", ["## RULES", *valid[1:]], 2)
    assert not _is_delimited_summary_input("summarizer/v2.md", [*valid, "{{source_text}}"], 2)
    assert not _is_delimited_summary_input("summarizer/v2.md", valid[:-1], 2)
    assert not _is_delimited_summary_input("summarizer/v2.md", [*valid[:2], "引用{{source_text}}", valid[3]], 2)
