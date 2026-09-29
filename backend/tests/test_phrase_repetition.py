"""近几章反复出现的短语：统计口径，以及它确实送到了写手的提示词里。

真实模型 12 章长跑里「他没有回头」几乎是每章的最后一句，「落在老地方」「白了一线」
一章接一章地出现。单章审校看不出跨章的口头禅，所以由代码数出来交给写手。
"""

from __future__ import annotations

from pathlib import Path

from agents.prose_writer import _render_recurring_phrases
from services.phrase_repetition import find_recurring_phrases, recurring_phrases
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


def test_phrase_in_two_chapters_is_reported_once_at_full_length() -> None:
    texts = [
        "雾很重。他没有回头。桨压在水里。",
        "天亮了。灯灭了，他没有回头。",
        "船靠了岸，人上了桥。",
    ]
    found = find_recurring_phrases(texts)
    assert "他没有回头" in found
    # 互相包含的只留最长的那条。
    assert not any(p != "他没有回头" and p in "他没有回头" for p in found), found


def test_repetition_inside_one_chapter_does_not_count() -> None:
    """单章里重复是审校的事；这里只管跨章继承下来的口头禅。"""
    assert find_recurring_phrases(["落在老地方。落在老地方。落在老地方。", "别的内容写在这里。"]) == []


def test_phrases_do_not_cross_punctuation() -> None:
    found = find_recurring_phrases(["收尾往上挑，落在老地方。", "收尾往上挑，落在老地方。"])
    assert set(found) == {"收尾往上挑", "落在老地方"}


def test_ranked_by_chapter_spread_and_capped() -> None:
    common = "虎口那道旧疤"
    texts = [
        f"{common}。雾里有灯。重复句子甲乙丙。",
        f"{common}。岸上无人。重复句子甲乙丙。",
        f"{common}。水声很远。",
    ]
    found = find_recurring_phrases(texts, limit=1)
    assert found == [common]


def test_render_says_none_explicitly() -> None:
    assert "没有" in _render_recurring_phrases([])
    assert _render_recurring_phrases(["落在老地方", " "]) == "- 落在老地方"


def test_reads_only_committed_chapters_before_this_one(tmp_path: Path) -> None:
    db = make_test_db(tmp_path)
    try:
        project_id = make_project(db, title="口头禅")
        volume_id = make_volume(db, project_id, number=1, title="卷一")
        make_chapter(db, project_id, volume_id, number=1, content="他没有回头。", status="committed")
        make_chapter(db, project_id, volume_id, number=2, content="灯灭了，他没有回头。", status="committed")
        # 草稿不是事实（最高原则 13），更晚的章节也不该影响本章。
        make_chapter(db, project_id, volume_id, number=3, content="船头偏右。", status="drafting")
        target = make_chapter(db, project_id, volume_id, number=4, content="", status="planned")
        make_chapter(db, project_id, volume_id, number=5, content="船头偏右。", status="committed")

        assert recurring_phrases(db, target) == ["他没有回头"]
        assert recurring_phrases(db, None) == []
    finally:
        db.close()


def test_writer_prompt_carries_the_phrases() -> None:
    """变量登记了、模板引用了、写手渲染了——任一环断开，提示词里就是空的。"""
    from agents.prompt_loader import load_prompt

    rendered = load_prompt("prose_writer", {
        name: "" for name in (
            "context_packet", "chapter_blueprint", "pacing_plan", "foreshadow_plan",
            "character_constraints", "worldbuilding_constraints", "output_schema",
            "length_requirement", "creative_requirements", "author_preferences",
            "style_profile", "craft_reference",
        )
    } | {"recurring_phrases": _render_recurring_phrases(["落在老地方"])})
    assert "- 落在老地方" in rendered
