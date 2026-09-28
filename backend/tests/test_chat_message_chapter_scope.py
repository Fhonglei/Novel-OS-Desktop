"""历史消息的章节归属必须能从库里读出来。

## 这条缺陷的形状

「这句话是对哪一章说的」原先只活在前端内存里（`AiDock` 的 `messageChapters`
映射）。刷新页面或换一个会话，那份映射清空，历史消息的章节标签**集体消失**。

标签消失不会张冠李戴，所以它不是数据安全问题；但一个会话跨了好几章之后，
「这条建议当时是针对哪一章提的」是读旧对话时唯一的定位线索，没有它，用户只能
靠内容猜。

## 为什么不加列

章节归属其实已经在库里：`chat_messages.packet_id` 指向 `context_packets`，
而那张表有 `chapter_id`。加一列要动迁移、归档表清单与两份写死列表
（见 `test_phase9_architecture_guards.py` 的迁移守卫），代价远大于一次
LEFT JOIN。所以这里钉住的是「那条 JOIN 在，并且用的是 LEFT」。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.repositories import ChatRepository
from database.state_manager import StateManager, new_id, utcnow_iso
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def _packet(db: Database, chapter_id: str | None) -> str:
    """建一个上下文包。`chapter_id` 可空——非章节任务的包不挂章。"""
    packet_id = new_id()
    db.execute(
        """
        INSERT INTO context_packets
            (packet_id, job_id, chapter_id, total_tokens, budget_limit,
             content_hash, builder_version, built_at)
        VALUES (?, NULL, ?, ?, ?, ?, ?, ?)
        """,
        (packet_id, chapter_id, 100, 8000, "0" * 64, "1.0", utcnow_iso()),
    )
    return packet_id


def test_history_carries_chapter_scope(db: Database) -> None:
    """带上下文包的消息，读回来能看出它属于哪一章。"""
    state = StateManager(db)
    repo = ChatRepository(db)
    project = make_project(db, title="项目甲")
    volume = make_volume(db, project)
    first = make_chapter(db, project, volume, number=1)
    second = make_chapter(db, project, volume, number=2)

    session = state.create_chat_session(project_id=project, mode="chat")
    state.append_chat_message(
        session_id=session, role="assistant", content="对第一章的建议",
        packet_id=_packet(db, first),
    )
    state.append_chat_message(
        session_id=session, role="assistant", content="对第二章的建议",
        packet_id=_packet(db, second),
    )

    rows = repo.list_messages(session)
    assert [row["context_chapter_id"] for row in rows] == [first, second], (
        "历史消息读不出章节归属。前端只有内存映射，刷新后标签会全部消失。"
    )


def test_messages_without_packet_are_not_dropped(db: Database) -> None:
    """没有上下文包的消息仍然要返回。

    纯本地渲染的系统消息不经模型、没有包。用 INNER JOIN 会把它们整行滤掉——
    那不是「标签少一个」，是**消息本身在历史里消失**，比原缺陷严重得多。
    """
    state = StateManager(db)
    repo = ChatRepository(db)
    project = make_project(db, title="项目甲")
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, number=1)

    session = state.create_chat_session(project_id=project, mode="chat")
    state.append_chat_message(session_id=session, role="user", content="没有包的用户消息")
    state.append_chat_message(
        session_id=session, role="assistant", content="有包的回复",
        packet_id=_packet(db, chapter),
    )
    state.append_chat_message(session_id=session, role="system", content="本地渲染的系统消息")

    rows = repo.list_messages(session)
    assert len(rows) == 3, "缺包的消息被 JOIN 滤掉了，必须用 LEFT JOIN。"
    assert [row["content"] for row in rows] == [
        "没有包的用户消息", "有包的回复", "本地渲染的系统消息",
    ]
    # 缺包的那些归属为 None，前端据此不显示标签，而不是显示一个错的章。
    assert rows[0]["context_chapter_id"] is None
    assert rows[1]["context_chapter_id"] == chapter
    assert rows[2]["context_chapter_id"] is None


def test_packet_without_chapter_yields_no_scope(db: Database) -> None:
    """包本身不挂章时（项目级任务），归属是 None 而不是报错。"""
    state = StateManager(db)
    repo = ChatRepository(db)
    project = make_project(db, title="项目甲")

    session = state.create_chat_session(project_id=project, mode="chat")
    state.append_chat_message(
        session_id=session, role="assistant", content="项目级回复",
        packet_id=_packet(db, None),
    )

    rows = repo.list_messages(session)
    assert rows[0]["context_chapter_id"] is None


def test_paging_keeps_chapter_scope(db: Database) -> None:
    """往前翻页那条分支也要带上归属。

    两条 SQL 分支（有无 `before_seq`）容易只改一条——改漏的那条在翻页时
    才暴露，而翻页正是「读旧对话」的主要路径，也就是这个字段最需要的场景。
    """
    state = StateManager(db)
    repo = ChatRepository(db)
    project = make_project(db, title="项目甲")
    volume = make_volume(db, project)
    chapter = make_chapter(db, project, volume, number=1)

    session = state.create_chat_session(project_id=project, mode="chat")
    for index in range(3):
        state.append_chat_message(
            session_id=session, role="assistant", content=f"第 {index} 条",
            packet_id=_packet(db, chapter),
        )

    latest = repo.list_messages(session)
    earlier = repo.list_messages(session, before_seq=latest[-1]["seq"])
    assert len(earlier) == 2
    assert all(row["context_chapter_id"] == chapter for row in earlier), (
        "翻页分支漏了 JOIN——旧消息的章节归属读不出来。"
    )
