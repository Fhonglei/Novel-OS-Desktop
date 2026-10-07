"""整章正文进向量索引前的长度闸（`_bounded_for_embedding`）。

## 这一层补的是什么

四档向量来源里只有 `chapter` 是整章正文。知识库那条路早就按 embedding 模型的
输入上限切块（`knowledge_chunker.plan_chunks`），小说这条路一直是全文原样交给
embedding 接口。

上限小的模型会直接 413：一整章索引不进去，界面上只显示「重建失败 1 条」，
而失败原因是上游报的英文长度错误。上限够但正文很长时问题更隐蔽——一整章压成
一个向量，那个向量是全章语义的质心，检索时既不像开头也不像结尾。

截断而不是切块的理由写在 `_bounded_for_embedding` 的文档里（outbox 的
`(project_id, source_type, source_id)` 是向量 id 唯一键，一对多要动契约）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.postcommit_store import PostcommitStore
from database.state_manager import utcnow_iso
from services.knowledge_chunker import DEFAULT_MAX_INPUT_TOKENS
from services.postcommit_service import InMemoryVectorIndex, PostcommitService
from tests.conftest_db import (
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path, "vector_chapter_bound.db")
    yield database
    database.close()


def _bind_embedding(db: Database, *, context_window: int) -> None:
    """把 embedding 槽位绑到一个声明了给定输入上限的模型配置上。

    走真实的两张表而不是打桩：闸门读的就是这条 JOIN，
    桩掉它等于把要测的东西测掉了。
    """
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO model_providers
            (provider_id, display_name, provider_type, base_url, enabled,
             created_at, updated_at)
        VALUES ('prov-1', '测试中转站', 'openai_compatible',
                'https://provider.example.com', 1, ?, ?)
        """,
        (now, now),
    )
    db.execute(
        """
        INSERT INTO model_configs
            (model_config_id, provider_id, model_name, context_window,
             supports_embedding, enabled, created_at, updated_at)
        VALUES ('mc-embed', 'prov-1', 'fake-embed-for-test', ?, 1, 1, ?, ?)
        """,
        (context_window, now, now),
    )
    db.execute(
        """
        INSERT INTO capability_bindings (capability_slot, model_config_id, updated_at)
        VALUES ('embedding', 'mc-embed', ?)
        ON CONFLICT(capability_slot) DO UPDATE SET model_config_id = 'mc-embed'
        """,
        (now,),
    )


def _enqueue_chapter(db: Database, *, content: str) -> tuple[str, str, str]:
    """建一章带正文的章节并直接排一条 upsert，返回 (project_id, chapter_id, outbox_id)。

    直接排 outbox 而不走 commit：这里测的是消费侧的长度闸，
    走完整提交流程会把十项闭环任务一起拖进来。
    """
    project_id = make_project(db, title="长章节索引测试")
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(
        db, project_id, volume_id, number=1, content=content, status="committed"
    )
    outbox_id = PostcommitStore(db).enqueue_vector_op(
        project_id=project_id,
        source_type="chapter",
        source_id=chapter_id,
        operation="upsert",
    )
    return project_id, chapter_id, outbox_id


def _indexed_text(db: Database, *, outbox_id: str) -> str:
    index = InMemoryVectorIndex()
    PostcommitService(db, vector_index=index).consume_vector_op(outbox_id)
    assert len(index.records) == 1
    return next(iter(index.records.values()))


class TestBoundIsApplied:
    def test_long_chapter_is_truncated_to_the_model_limit(self, db: Database) -> None:
        _bind_embedding(db, context_window=512)
        # 一万字：网文里常见的章节长度，按 1.6 token/字算是 1.6 万 token。
        content = "血月当空，林烬握紧了断剑。" * 800
        _, _, outbox_id = _enqueue_chapter(db, content=content)

        indexed = _indexed_text(db, outbox_id=outbox_id)
        assert len(indexed) < len(content)
        # 512 × 0.8 × (1/1.6) = 256 字符。
        assert len(indexed) == 256

    def test_short_chapter_is_untouched(self, db: Database) -> None:
        """不长的章节必须一字不改进索引——闸门不该顺手改写正常数据。"""
        _bind_embedding(db, context_window=8192)
        content = "第一段正文。\n\n第二段交代黑风谷的来历。"
        _, _, outbox_id = _enqueue_chapter(db, content=content)

        assert _indexed_text(db, outbox_id=outbox_id) == content

    def test_head_is_kept_not_tail(self, db: Database) -> None:
        """保留开头。这一档的用途是「定位到是哪一章」，开头有场景与人物交代。

        （「这章讲了什么」由摘要那一档回答，它是完整的、不受这道闸影响。）
        """
        _bind_embedding(db, context_window=512)
        content = "开头：黑风谷。" + "中段。" * 500 + "结尾：断剑碎了。"
        _, _, outbox_id = _enqueue_chapter(db, content=content)

        indexed = _indexed_text(db, outbox_id=outbox_id)
        assert indexed.startswith("开头：黑风谷。")
        assert "结尾：断剑碎了。" not in indexed

    def test_bigger_window_keeps_more_text(self, db: Database) -> None:
        """上限是真的读进来了，不是写死的常数。"""
        content = "血月当空。" * 2000

        _bind_embedding(db, context_window=512)
        _, _, small_op = _enqueue_chapter(db, content=content)
        small = _indexed_text(db, outbox_id=small_op)

        db.execute("UPDATE model_configs SET context_window = 8192")
        _, _, big_op = _enqueue_chapter(db, content=content)
        big = _indexed_text(db, outbox_id=big_op)

        assert len(big) > len(small)


class TestFallback:
    def test_unbound_embedding_uses_the_conservative_default(self, db: Database) -> None:
        """没绑 embedding 时按最小常见上限截。

        猜大了的代价是真实模型上 413，猜小了只是索引粒度粗一点。
        """
        content = "血月当空。" * 2000
        _, _, outbox_id = _enqueue_chapter(db, content=content)

        indexed = _indexed_text(db, outbox_id=outbox_id)
        assert len(indexed) == int(DEFAULT_MAX_INPUT_TOKENS * 0.8 / 1.6)

    def test_empty_chapter_passes_through_unchanged(self, db: Database) -> None:
        """空正文原样交给索引层，闸门不插手。

        「空文本 = 删除该条」是索引层的口径（`ChromaVectorIndex.upsert`），
        不是这道闸的职责。这里断言的是闸门没把空串改成别的东西——
        真要断言删除语义，得用 Chroma 而不是内存桩。
        """
        _bind_embedding(db, context_window=512)
        _, _, outbox_id = _enqueue_chapter(db, content="")

        assert _indexed_text(db, outbox_id=outbox_id) == ""


class TestOtherTiersUnaffected:
    """另外三档天然是短文本，不该被这道闸碰到。"""

    def test_summary_tier_is_not_truncated(self, db: Database) -> None:
        from database.state_manager import StateManager
        from utils.summary_evidence import render_memory, text_hash, verify_evidence

        _bind_embedding(db, context_window=512)
        # 已核对的完整原文证据超过小模型窗口时也不能任意尾切，避免丢掉限定语。
        source = "他没有离开黑风谷。" + "冲突仍在黑风谷内继续。" * 60
        summary = "冲突仍在黑风谷内继续。"
        project_id = make_project(db, title="摘要不截测试")
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(
            db, project_id, volume_id, number=1, content=source, status="committed"
        )
        StateManager(db).save_chapter_summary(
            chapter_id, summary, evidence=[{"quote": source}], source_content_hash=text_hash(source),
        )
        outbox_id = PostcommitStore(db).enqueue_vector_op(
            project_id=project_id,
            source_type="summary",
            source_id=chapter_id,
            operation="upsert",
        )

        assert _indexed_text(db, outbox_id=outbox_id) == render_memory(verify_evidence(source, [{"quote": source}]))
