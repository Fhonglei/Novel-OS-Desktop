"""Memory Extractor Agent 与它的提交后闭环接线（规格 5.4、17.3、16 章第 2 项）。

## 这套用例在防什么

补上这个 Agent 之前，生产装配里 `memory_patch_extractor` 一直是 `None`，
十项提交后闭环的第 2 项**从未成功过一次**。所以这里的重点不是「模型输出好不好」
（那要真实模型才能评），而是三件结构性的事：

1. Agent 的产出能被 `PostcommitService._validate_memory_patch` 收下；
2. 已登记实体清单确实被喂进 prompt —— 缺了它，`updates.entity_id` 只能是编的，
   而编出来的 id 要到用户勾选、写入时才失败；
3. 提取结果止于 `memory_patches` 表，不碰 Canon（最高原则 12、13）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agents.envelope import AgentRunStatus
from agents.memory_extractor import MemoryExtractorAgent
from database.connection import Database
from providers.fake import FakeProvider, FakeProviderConfig
from database.repositories import BibleRepository
from schemas.commit import MemoryPatchProposal
from services.postcommit_service import PostcommitService
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)
from workflows.adapters import MemoryPatchExtractorAdapter, WorkflowDomainError

#: 一份合法产出。字段与 `MemoryPatchProposal` 一致。
GOOD_OUTPUT: dict[str, Any] = {
    "adds": [
        {
            "entity_name": "陌生剑修",
            "entity_id": None,
            "description": "本章新出现，持师门玉牌，拒绝说明来处。",
            "source": "他袖中滑出一枚玉牌。",
        }
    ],
    "updates": [
        {
            "entity_id": "ast-1",
            "field": "所在地",
            "old_value": "北境雪原",
            "new_value": "北境驿站",
            "source": "她在驿站的火塘边坐下。",
            "confidence": 1.0,
        }
    ],
    "removes": [],
    "conflicts": [],
}


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


def _agent(output: dict[str, Any] | None = None) -> MemoryExtractorAgent:
    return MemoryExtractorAgent(
        provider=FakeProvider(
            FakeProviderConfig(structured_response=output or GOOD_OUTPUT)
        ),
        model_id="fake/test",
    )


class TestMemoryExtractorAgent:
    def test_run_returns_memory_patch_proposal(self) -> None:
        envelope = _agent().extract(
            chapter_text="她在驿站的火塘边坐下。",
            chapter_label="第 1 章「北境」",
            known_entities="ast-1 | 姬夜璃 | 所在地: 北境雪原",
        )

        assert envelope.status is AgentRunStatus.OK
        assert envelope.agent_id == "memory_extractor"
        #: 槽位必须与库里 agents.memory_extractor 那一行一致（迁移 003）。
        #: 架构守卫也比对这一对，这里再钉一次是因为守卫只做静态字面量比对。
        assert envelope.capability_slot == "extraction_structured"
        assert isinstance(envelope.output, MemoryPatchProposal)
        assert envelope.output.updates[0].entity_id == "ast-1"

    def test_empty_result_is_valid(self) -> None:
        """四组全空是正常结果，不是失败。

        过渡章、纯对话章确实可能不产生任何事实变更。把空结果当失败会逼
        Agent 凑条目，而凑出来的每一条都要用户花时间判断有没有依据。
        """
        envelope = _agent(
            {"adds": [], "updates": [], "removes": [], "conflicts": []}
        ).extract(
            chapter_text="两人沉默地走了很久。",
            chapter_label="第 2 章",
            known_entities="（本项目还没有任何已确认的设定实体。）",
        )
        assert envelope.status is AgentRunStatus.OK
        assert envelope.output is not None
        assert envelope.output.updates == []

    def test_output_is_accepted_by_postcommit_validator(self) -> None:
        """产出能过 `_validate_memory_patch`。

        两边契约脱节的后果很隐蔽：Agent 跑成功了，闭环那一项照样 failed，
        而失败原因是「MemoryPatch 的 xxx 必须是列表」——看不出是 schema 不匹配。
        """
        envelope = _agent().extract(
            chapter_text="她在驿站的火塘边坐下。",
            chapter_label="第 1 章",
            known_entities="ast-1 | 姬夜璃 | 所在地: 北境雪原",
        )
        assert envelope.output is not None
        normalized = PostcommitService._validate_memory_patch(
            envelope.output.model_dump(mode="json"), {"chapter_id": "x"}
        )
        assert normalized["updates"][0]["entity_id"] == "ast-1"
        assert set(normalized) == {"adds", "updates", "removes", "conflicts"}


class TestMemoryPatchExtractorAdapter:
    def test_known_entities_carry_ids_and_current_values(self, db: Database) -> None:
        """清单必须带真实 asset_id 与当前字段值。

        这是 `updates` 可用的前提：`commit_service` 应用一条更新时会先查
        `bible_assets`，查不到就整条拒绝。Agent 不查库，清单是它唯一的来源。
        """
        project_id = make_project(db)
        asset_id = make_asset(
            db,
            project_id,
            asset_type="character",
            name="姬夜璃",
            payload={"identity": "主角", "所在地": "北境雪原"},
            status="canon",
        )
        captured: dict[str, Any] = {}

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    captured.update(kwargs)
                    return _ok_envelope()

            return _Agent()

        adapter = MemoryPatchExtractorAdapter(factory, BibleRepository(db))
        adapter({"project_id": project_id, "chapter_number": 3,
                 "title": "北境", "content": "她在驿站坐下。"})

        assert asset_id in captured["known_entities"]
        assert "姬夜璃" in captured["known_entities"]
        assert "北境雪原" in captured["known_entities"]
        assert captured["chapter_label"] == "第 3 章「北境」"

    def test_candidate_assets_are_not_fed(self, db: Database) -> None:
        """只喂 Canon。未确认设定不得影响后续产出（最高原则 17）。"""
        project_id = make_project(db)
        make_asset(
            db, project_id, name="随口提到的角色", status="candidate",
            asset_type="character", payload={"identity": "路人"},
        )
        captured: dict[str, Any] = {}

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    captured.update(kwargs)
                    return _ok_envelope()

            return _Agent()

        MemoryPatchExtractorAdapter(factory, BibleRepository(db))(
            {"project_id": project_id, "chapter_number": 1, "content": "正文。"}
        )
        assert "随口提到的角色" not in captured["known_entities"]

    def test_empty_entity_list_says_so_explicitly(self, db: Database) -> None:
        """一个实体都没有时要明说，不能给空串。

        空串会让 prompt 里那一节变成「已登记实体：」后面什么都没有，
        模型容易读成「这项输入缺失」而开始自行编 id。
        """
        project_id = make_project(db)
        captured: dict[str, Any] = {}

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    captured.update(kwargs)
                    return _ok_envelope()

            return _Agent()

        MemoryPatchExtractorAdapter(factory, BibleRepository(db))(
            {"project_id": project_id, "chapter_number": 1, "content": "正文。"}
        )
        assert captured["known_entities"].strip()
        assert "没有" in captured["known_entities"]

    def test_empty_chapter_does_not_call_the_model(self, db: Database) -> None:
        """正文为空时不调模型，直接报错。

        调了只会得到四个空数组，白付一次 token，而审计里会留下一条
        「提取成功、无变更」，掩盖了「这一章根本没内容」。
        """
        project_id = make_project(db)
        calls: list[Any] = []

        def factory(job_id: Any) -> Any:
            calls.append(job_id)
            raise AssertionError("正文为空时不应该构造 Agent")

        with pytest.raises(WorkflowDomainError, match="正文为空"):
            MemoryPatchExtractorAdapter(factory, BibleRepository(db))(
                {"project_id": project_id, "chapter_number": 1, "content": "   "}
            )
        assert calls == []

    def test_long_field_values_are_truncated(self, db: Database) -> None:
        """超长字段值要截断，否则清单会把正文顶出上下文。"""
        project_id = make_project(db)
        make_asset(
            db, project_id, name="背景很长的角色", status="canon",
            asset_type="character", payload={"背景": "很长的往事。" * 200},
        )
        captured: dict[str, Any] = {}

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    captured.update(kwargs)
                    return _ok_envelope()

            return _Agent()

        MemoryPatchExtractorAdapter(factory, BibleRepository(db))(
            {"project_id": project_id, "chapter_number": 1, "content": "正文。"}
        )
        assert "…" in captured["known_entities"]
        assert len(captured["known_entities"]) < 1000


class TestPostcommitIntegration:
    def test_extraction_writes_candidate_not_canon(self, db: Database) -> None:
        """跑完 memory_patch 那一项后，候选进 memory_patches，Canon 不动。

        最高原则 12、13：Agent 产出的是变更提案，落 Canon 要用户逐条确认。
        """
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        asset_id = make_asset(
            db, project_id, name="姬夜璃", status="canon",
            asset_type="character", payload={"所在地": "北境雪原"},
        )
        chapter_id = make_chapter(
            db, project_id, volume_id, number=1,
            content="她在驿站的火塘边坐下。", status="committed",
        )

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    return _ok_envelope(
                        {
                            "adds": [],
                            "updates": [
                                {
                                    "entity_id": asset_id,
                                    "field": "所在地",
                                    "old_value": "北境雪原",
                                    "new_value": "北境驿站",
                                    "source": "她在驿站的火塘边坐下。",
                                }
                            ],
                            "removes": [],
                            "conflicts": [],
                        }
                    )

            return _Agent()

        service = PostcommitService(
            db,
            memory_patch_extractor=MemoryPatchExtractorAdapter(
                factory, BibleRepository(db)
            ),
        )
        tasks = _schedule_all_tasks(db, chapter_id)
        result = service.run_task(tasks["memory_patch"])

        assert result.status == "completed", result.error
        patches = db.query_all(
            "SELECT * FROM memory_patches WHERE chapter_id = ?", (chapter_id,)
        )
        assert len(patches) == 1
        #: Canon 那一行的 payload 必须原样没动。
        payload = db.query_scalar(
            "SELECT payload FROM bible_assets WHERE asset_id = ?", (asset_id,)
        )
        assert "北境驿站" not in str(payload)

    def test_run_task_of_type_only_runs_that_type(self, db: Database) -> None:
        """定点触发只跑指定那一项，不连带跑掉其它九项。

        用户批准的只是「提取本章事实变更」这一件事。多跑的那几项同样会改数据，
        属于超出批准范围（规格 4.3、4.4）。
        """
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(
            db, project_id, volume_id, number=1,
            content="她在驿站的火塘边坐下。", status="committed",
        )
        tasks = _schedule_all_tasks(db, chapter_id)
        summary_task = tasks["summary"]

        def factory(job_id: Any) -> Any:
            class _Agent:
                def extract(self, **kwargs: Any) -> Any:
                    return _ok_envelope(
                        {"adds": [], "updates": [], "removes": [], "conflicts": []}
                    )

            return _Agent()

        service = PostcommitService(
            db,
            memory_patch_extractor=MemoryPatchExtractorAdapter(
                factory, BibleRepository(db)
            ),
        )
        result = service.run_task_of_type(
            chapter_id=chapter_id, task_type="memory_patch"
        )
        assert result is not None and result.status == "completed"

        still_pending = db.query_scalar(
            "SELECT status FROM postcommit_tasks WHERE task_id = ?", (summary_task,)
        )
        assert still_pending == "pending", "只批准了提取，摘要那一项不该被跑掉"

    def test_run_task_of_type_returns_none_when_absent(self, db: Database) -> None:
        """没有这类待执行任务时返回 None，与「执行失败」可区分。"""
        project_id = make_project(db)
        volume_id = make_volume(db, project_id)
        chapter_id = make_chapter(db, project_id, volume_id, number=1)
        service = PostcommitService(db)
        assert (
            service.run_task_of_type(chapter_id=chapter_id, task_type="memory_patch")
            is None
        )

    def test_run_task_of_type_rejects_unknown_type(self, db: Database) -> None:
        service = PostcommitService(db)
        with pytest.raises(ValueError, match="未知的提交后任务类型"):
            service.run_task_of_type(chapter_id="x", task_type="not_a_task")


# ============================================================================
# 辅助
# ============================================================================


def _ok_envelope(output: dict[str, Any] | None = None) -> Any:
    """构造一个 status=OK 的信封替身。

    只用到 `status` / `output` / `error_detail` 三个属性，因此不必造真 Envelope
    （那要 agent_id、capability_slot、usage 等一整套字段）。
    """

    class _Envelope:
        status = AgentRunStatus.OK
        error_detail = None

        def __init__(self) -> None:
            self.output = MemoryPatchProposal.model_validate(output or GOOD_OUTPUT)

    return _Envelope()


def _schedule_all_tasks(db: Database, chapter_id: str) -> dict[str, str]:
    """入队这一章的十项后处理任务，返回 `task_type → task_id`。

    走 `StateManager._schedule_postcommit_tasks` 而不是自己 INSERT：入队顺序与
    字段默认值都由那一层定义，手写一份等于把同一规则抄第二遍。

    不走完整提交流程：那还要草稿哈希、Canon 提案确认等一整套前置条件，
    而这套用例只需要「有待执行任务」这个前提。
    """
    from database.state_manager import StateManager as _SM
    from database.state_manager import utcnow_iso

    _SM(db)._schedule_postcommit_tasks(chapter_id, utcnow_iso())
    return {
        str(row["task_type"]): str(row["task_id"])
        for row in db.query_all(
            "SELECT task_id, task_type FROM postcommit_tasks WHERE chapter_id = ?",
            (chapter_id,),
        )
    }
