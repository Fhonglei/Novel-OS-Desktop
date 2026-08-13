"""Story Bible Service 层测试。

规格依据：第 10 章、第 10.1 节、第 26.3 节、最高原则 12、17。

这一层负责：按 asset_type 分派契约校验、分层迁移的业务侧闸门、
提案流程、组装对外视图（含 `allowed_transitions` 与 `affects_generation`）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest_db import make_test_db
from database.connection import Database
from schemas.bible import AssetLifecycle, AssetStatus, AssetType
from schemas.project import ProjectCreateRequest
from services.bible_service import (
    AssetNotFoundError,
    BibleService,
    BibleServiceError,
)
from services.project_service import ProjectService


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def service(db: Database) -> BibleService:
    return BibleService(db)


@pytest.fixture
def project_id(db: Database) -> str:
    return ProjectService(db).create_project(ProjectCreateRequest(title="黑焰纪")).project_id


def make_character(service: BibleService, project_id: str, **overrides) -> object:
    payload = {
        "project_id": project_id,
        "asset_type": AssetType.CHARACTER,
        "name": "林烬",
        "payload": {"identity": "被青岚宗放逐的前任少主"},
    }
    payload.update(overrides)
    return service.create_asset(**payload)


# ============================================================================
# 契约校验分派
# ============================================================================


class TestPayloadValidationDispatch:
    """「单表 + 类型化 JSON」能站住，靠的就是这一层按类型分派校验。"""

    def test_valid_payload_is_accepted(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        assert asset.payload["identity"] == "被青岚宗放逐的前任少主"

    def test_wrong_type_field_is_rejected(
        self, service: BibleService, project_id: str
    ) -> None:
        """角色的字段放进世界规则会被拦下。"""
        with pytest.raises(BibleServiceError) as exc:
            service.create_asset(
                project_id=project_id,
                asset_type=AssetType.WORLD_RULE,
                name="灵力法则",
                payload={"identity": "这是角色的字段"},
            )
        assert "不认识这个字段" in str(exc.value)

    def test_missing_required_field_is_rejected(
        self, service: BibleService, project_id: str
    ) -> None:
        with pytest.raises(BibleServiceError) as exc:
            service.create_asset(
                project_id=project_id,
                asset_type=AssetType.WORLD_RULE,
                name="灵力法则",
                payload={},
            )
        assert "description" in str(exc.value)

    def test_update_validates_against_actual_type(
        self, service: BibleService, project_id: str
    ) -> None:
        """修改时按资产**实际**类型校验，不信调用方说的类型。"""
        asset = make_character(service, project_id)
        with pytest.raises(BibleServiceError, match="不认识这个字段"):
            service.update_asset(asset.asset_id, payload={"description": "世界规则的字段"})

    def test_payload_is_normalized_on_write(
        self, service: BibleService, project_id: str
    ) -> None:
        """落库的是校验后的模型，含默认值——不是用户原样提交的字典。

        这让读出来的 payload 形状稳定，Context Builder 不必对每个字段
        做 `.get(key, default)`。
        """
        asset = make_character(service, project_id)
        assert asset.payload["role_type"] == "supporting"
        assert asset.payload["custom_fields"] == {}
        assert asset.payload["aliases"] == []

    def test_custom_fields_survive_round_trip(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(
            service,
            project_id,
            payload={"custom_fields": {"灵根纯度": "九成"}},
        )
        assert service.get_asset(asset.asset_id).payload["custom_fields"] == {
            "灵根纯度": "九成"
        }

    def test_nonexistent_project_is_rejected(self, service: BibleService) -> None:
        with pytest.raises(BibleServiceError, match="不存在"):
            service.create_asset(
                project_id="no-such-project",
                asset_type=AssetType.CHARACTER,
                name="林烬",
                payload={},
            )


# ============================================================================
# 对外视图
# ============================================================================


class TestAssetView:
    def test_candidate_view_offers_canon_and_plan(
        self, service: BibleService, project_id: str
    ) -> None:
        """`allowed_transitions` 由后端算好。

        让前端自己判断意味着迁移规则存在两份，一旦不同步就会出现
        「按钮能点但请求被拒」。
        """
        asset = make_character(service, project_id)
        assert asset.status is AssetStatus.CANDIDATE
        assert set(asset.allowed_transitions) == {AssetStatus.CANON, AssetStatus.PLAN}

    def test_canon_view_offers_no_transitions(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        accepted = service.accept_proposal(asset.asset_id, reason="确认")
        assert accepted.allowed_transitions == []

    def test_affects_generation_matches_layer(
        self, service: BibleService, project_id: str
    ) -> None:
        """规格 10.1 表格第 4 列。"""
        candidate = make_character(service, project_id)
        assert candidate.affects_generation is False

        as_plan = service.accept_proposal(
            candidate.asset_id, target_status=AssetStatus.PLAN
        )
        assert as_plan.affects_generation is True

        as_canon = service.accept_proposal(
            candidate.asset_id, target_status=AssetStatus.CANON, reason="确认"
        )
        assert as_canon.affects_generation is True

    def test_archived_asset_has_no_transitions_and_no_generation_effect(
        self, service: BibleService, project_id: str
    ) -> None:
        """已移除的资产不该被当作还在生效。"""
        asset = make_character(service, project_id, status=AssetStatus.CANON,
                               confirmed_by="user")
        deleted = service.delete_asset(asset.asset_id, reason="误建")

        assert deleted.lifecycle is AssetLifecycle.DELETED
        assert deleted.allowed_transitions == []
        assert deleted.affects_generation is False

    def test_view_carries_proposal_provenance(
        self, service: BibleService, project_id: str
    ) -> None:
        """任何 Canon 记录都能追溯到「哪个 Agent 在哪次运行中提议」。"""
        asset = make_character(
            service,
            project_id,
            proposed_by_agent="setting_structurer",
            proposed_in_run="run-42",
        )
        accepted = service.accept_proposal(asset.asset_id, reason="确认")
        assert accepted.proposed_by_agent == "setting_structurer"
        assert accepted.proposed_in_run == "run-42"

    def test_tags_are_returned(self, service: BibleService, project_id: str) -> None:
        asset = make_character(service, project_id, tags=["林烬", "黑焰"])
        assert set(asset.tags) == {"林烬", "黑焰"}


# ============================================================================
# 提案流程
# ============================================================================


class TestProposalFlow:
    def test_agent_proposal_defaults_to_candidate(
        self, service: BibleService, project_id: str
    ) -> None:
        """规格最高原则 12、17：Agent 输出只能进 candidate。"""
        asset = make_character(service, project_id, proposed_by_agent="setting_structurer")
        assert asset.status is AssetStatus.CANDIDATE
        assert asset.affects_generation is False

    def test_creating_canon_requires_confirmation(
        self, service: BibleService, project_id: str
    ) -> None:
        with pytest.raises(BibleServiceError, match="用户确认"):
            service.create_asset(
                project_id=project_id,
                asset_type=AssetType.CHARACTER,
                name="林烬",
                payload={},
                status=AssetStatus.CANON,
            )

    def test_user_can_create_canon_directly(
        self, service: BibleService, project_id: str
    ) -> None:
        """规格 5.1：用户手动表单录入可以直接建 Canon。"""
        asset = make_character(
            service, project_id, status=AssetStatus.CANON, confirmed_by="user"
        )
        assert asset.status is AssetStatus.CANON

    def test_accept_as_plan(self, service: BibleService, project_id: str) -> None:
        """规格 10.1 允许 candidate → plan：接受为计划而非事实。"""
        asset = make_character(service, project_id)
        result = service.accept_proposal(
            asset.asset_id, target_status=AssetStatus.PLAN, reason="先记为计划"
        )
        assert result.status is AssetStatus.PLAN

    def test_accept_with_inline_payload_edit(
        self, service: BibleService, project_id: str
    ) -> None:
        """用户在确认界面改几个字后直接确认是常见操作。

        不该迫使他先调修改接口再调接受接口。
        """
        asset = make_character(service, project_id)
        result = service.accept_proposal(
            asset.asset_id,
            payload={"identity": "青岚宗前任少主", "appearance": "左眼有黑焰印记"},
            reason="确认时顺手修正称号",
        )
        assert result.status is AssetStatus.CANON
        assert result.payload["identity"] == "青岚宗前任少主"

    def test_accept_with_invalid_inline_payload_is_rejected(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        with pytest.raises(BibleServiceError, match="不认识这个字段"):
            service.accept_proposal(asset.asset_id, payload={"乱填": "x"})
        # 失败后仍是 candidate。
        assert service.get_asset(asset.asset_id).status is AssetStatus.CANDIDATE

    def test_accept_records_canon_since_chapter(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        result = service.accept_proposal(
            asset.asset_id, canon_since_chapter=12, reason="第 12 章确认"
        )
        assert result.canon_since_chapter == 12

    def test_reject_requires_reason(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        with pytest.raises(BibleServiceError, match="必须填写原因"):
            service.reject_proposal(asset.asset_id, reason="   ")

    def test_rejected_proposal_leaves_pending_list(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        assert len(service.list_pending_proposals(project_id)) == 1

        service.reject_proposal(asset.asset_id, reason="与世界规则冲突")

        assert service.list_pending_proposals(project_id) == []

    def test_rejected_proposal_is_visible_in_archive(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        service.reject_proposal(asset.asset_id, reason="不合设定")

        archived = service.list_archived(project_id, lifecycle=AssetLifecycle.REJECTED)
        assert [a.asset_id for a in archived] == [asset.asset_id]

    def test_accepting_rejected_proposal_requires_restore_first(
        self, service: BibleService, project_id: str
    ) -> None:
        """被拒绝的提案不能直接接受——先恢复，用户才会意识到自己曾否掉它。"""
        asset = make_character(service, project_id)
        service.reject_proposal(asset.asset_id, reason="否掉")

        with pytest.raises(AssetNotFoundError):
            service.accept_proposal(asset.asset_id)

        service.restore_asset(asset.asset_id, reason="再想想")
        assert service.accept_proposal(asset.asset_id, reason="确认").status is AssetStatus.CANON

    def test_pending_list_can_filter_by_type(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id)
        service.create_asset(
            project_id=project_id,
            asset_type=AssetType.REDLINE,
            name="血脉红线",
            payload={"statement": "第 50 章前不得暴露真实血脉"},
        )

        only_redlines = service.list_pending_proposals(
            project_id, asset_type=AssetType.REDLINE
        )
        assert [a.name for a in only_redlines] == ["血脉红线"]


# ============================================================================
# 分层迁移的业务侧错误信息
# ============================================================================


class TestTransitionErrorMessages:
    """规格 23.1：面向用户的错误信息必须说明发生了什么、可以怎么做。"""

    def test_canon_demotion_message_names_the_asset(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        service.accept_proposal(asset.asset_id, reason="确认")

        with pytest.raises(BibleServiceError) as exc:
            service.accept_proposal(asset.asset_id, target_status=AssetStatus.CANDIDATE)

        message = str(exc.value)
        assert "林烬" in message
        assert "修改" in message and "删除" in message

    def test_reference_canon_message_explains_why(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = service.create_asset(
            project_id=project_id,
            asset_type=AssetType.REFERENCE,
            name="灵感片段",
            payload={"content": "某段环境描写"},
        )
        with pytest.raises(BibleServiceError) as exc:
            service.accept_proposal(asset.asset_id)
        assert "外部素材" in str(exc.value)

    def test_missing_asset_message_mentions_archive(
        self, service: BibleService
    ) -> None:
        with pytest.raises(AssetNotFoundError, match="回收站"):
            service.get_asset("no-such-asset")


# ============================================================================
# 检索
# ============================================================================


class TestRetrieval:
    def test_list_assets_returns_all_layers_by_default(
        self, service: BibleService, project_id: str
    ) -> None:
        """设定库浏览器要让用户看到待确认提案。"""
        make_character(service, project_id, name="已确认", status=AssetStatus.CANON,
                       confirmed_by="user")
        make_character(service, project_id, name="待确认")

        names = {a.name for a in service.list_assets(project_id, AssetType.CHARACTER)}
        assert names == {"已确认", "待确认"}

    def test_list_for_generation_excludes_candidate(
        self, service: BibleService, project_id: str
    ) -> None:
        """Phase 4 的 Context Builder 会用这个入口。"""
        make_character(service, project_id, name="已确认", status=AssetStatus.CANON,
                       confirmed_by="user")
        make_character(service, project_id, name="待确认")

        names = [a.name for a in service.list_for_generation(project_id, AssetType.CHARACTER)]
        assert names == ["已确认"]

    def test_filter_by_status(self, service: BibleService, project_id: str) -> None:
        make_character(service, project_id, name="已确认", status=AssetStatus.CANON,
                       confirmed_by="user")
        make_character(service, project_id, name="待确认")

        found = service.list_assets(
            project_id, AssetType.CHARACTER, status=AssetStatus.CANDIDATE
        )
        assert [a.name for a in found] == ["待确认"]

    def test_filter_by_name_substring(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id, name="林烬")
        make_character(service, project_id, name="苏挽")

        found = service.list_assets(project_id, AssetType.CHARACTER, name_contains="林")
        assert [a.name for a in found] == ["林烬"]

    def test_like_wildcards_are_escaped(
        self, service: BibleService, project_id: str
    ) -> None:
        """用户搜「50%」不该匹配任意内容。"""
        make_character(service, project_id, name="进度50%的角色")
        make_character(service, project_id, name="别的角色")

        found = service.list_assets(project_id, AssetType.CHARACTER, name_contains="50%")
        assert [a.name for a in found] == ["进度50%的角色"]

    def test_tag_search_any_vs_all(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id, name="林烬", tags=["青岚宗", "黑焰"])
        make_character(service, project_id, name="苏挽", tags=["青岚宗"])

        any_hit = service.search_by_tags(project_id, ["青岚宗", "黑焰"], status=None)
        assert {a.name for a in any_hit} == {"林烬", "苏挽"}

        all_hit = service.search_by_tags(
            project_id, ["青岚宗", "黑焰"], status=None, match_all=True
        )
        assert [a.name for a in all_hit] == ["林烬"]

    def test_tag_search_across_types(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id, name="林烬", tags=["黑焰"])
        service.create_asset(
            project_id=project_id,
            asset_type=AssetType.ITEM,
            name="黑焰刃",
            payload={},
            tags=["黑焰"],
        )

        found = service.search_by_tags(project_id, ["黑焰"], status=None)
        assert {a.asset_type for a in found} == {AssetType.CHARACTER, AssetType.ITEM}

    def test_tag_search_can_narrow_to_one_type(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id, name="林烬", tags=["黑焰"])
        service.create_asset(
            project_id=project_id,
            asset_type=AssetType.ITEM,
            name="黑焰刃",
            payload={},
            tags=["黑焰"],
        )

        found = service.search_by_tags(
            project_id, ["黑焰"], status=None, asset_type=AssetType.ITEM
        )
        assert [a.name for a in found] == ["黑焰刃"]

    def test_tag_list_counts_usage(self, service: BibleService, project_id: str) -> None:
        make_character(service, project_id, name="林烬", tags=["青岚宗", "黑焰"])
        make_character(service, project_id, name="苏挽", tags=["青岚宗"])

        tags = {t.tag: t.asset_count for t in service.list_tags(project_id)}
        assert tags == {"青岚宗": 2, "黑焰": 1}

    def test_summarize_returns_all_sixteen_types(
        self, service: BibleService, project_id: str
    ) -> None:
        """设定树要显示所有分类入口，含数量为 0 的。"""
        make_character(service, project_id)
        summary = service.summarize_types(project_id)

        assert len(summary) == 16
        assert all(s.label for s in summary)

        characters = next(s for s in summary if s.asset_type is AssetType.CHARACTER)
        assert characters.candidate_count == 1
        assert characters.canon_count == 0
        assert characters.total == 1

    def test_summary_counts_split_by_layer(
        self, service: BibleService, project_id: str
    ) -> None:
        make_character(service, project_id, name="已确认", status=AssetStatus.CANON,
                       confirmed_by="user")
        make_character(service, project_id, name="待确认")
        plan_asset = make_character(service, project_id, name="计划中")
        service.accept_proposal(plan_asset.asset_id, target_status=AssetStatus.PLAN)

        summary = service.summarize_types(project_id)
        characters = next(s for s in summary if s.asset_type is AssetType.CHARACTER)
        assert (characters.canon_count, characters.plan_count, characters.candidate_count) == (
            1,
            1,
            1,
        )

    def test_archive_rejects_active_filter(
        self, service: BibleService, project_id: str
    ) -> None:
        """回收站只列已移除的。传 active 是调用方理解错了，要明确报错。"""
        with pytest.raises(BibleServiceError, match="回收站"):
            service.list_archived(project_id, lifecycle=AssetLifecycle.ACTIVE)


# ============================================================================
# 变更历史
# ============================================================================


class TestHistory:
    def test_full_lifecycle_is_recorded(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        service.accept_proposal(asset.asset_id, reason="确认为事实")
        service.update_asset(
            asset.asset_id, payload={"identity": "改了"}, reason="修正称号"
        )
        service.delete_asset(asset.asset_id, reason="其实不需要")

        history = service.get_history(asset.asset_id)
        # 倒序返回：最新在前。
        assert [h.change_type for h in history] == [
            "delete",
            "update",
            "status_change",
            "create",
        ]

    def test_status_change_records_both_ends(
        self, service: BibleService, project_id: str
    ) -> None:
        asset = make_character(service, project_id)
        service.accept_proposal(asset.asset_id, reason="确认")

        entry = next(
            h for h in service.get_history(asset.asset_id) if h.change_type == "status_change"
        )
        assert entry.old_status is AssetStatus.CANDIDATE
        assert entry.new_status is AssetStatus.CANON
        assert entry.changed_by == "user"
        assert entry.reason == "确认"

    def test_payload_changed_flag(self, service: BibleService, project_id: str) -> None:
        """前端据此决定是否显示 diff 入口。"""
        asset = make_character(service, project_id)
        service.accept_proposal(asset.asset_id, reason="确认")
        service.update_asset(
            asset.asset_id, payload={"identity": "换了内容"}, reason="修正"
        )

        history = service.get_history(asset.asset_id)
        status_change = next(h for h in history if h.change_type == "status_change")
        update = next(h for h in history if h.change_type == "update")

        assert status_change.payload_changed is False
        assert update.payload_changed is True

    def test_history_available_after_deletion(
        self, service: BibleService, project_id: str
    ) -> None:
        """「它当时为什么被删」正是用户最需要查的信息。"""
        asset = make_character(service, project_id, status=AssetStatus.CANON,
                               confirmed_by="user")
        service.delete_asset(asset.asset_id, reason="与另一条重复")

        history = service.get_history(asset.asset_id)
        assert history[0].change_type == "delete"
        assert history[0].reason == "与另一条重复"

    def test_history_of_missing_asset_raises(self, service: BibleService) -> None:
        with pytest.raises(AssetNotFoundError):
            service.get_history("no-such-asset")

    def test_chapter_id_is_recorded(
        self, db: Database, service: BibleService, project_id: str
    ) -> None:
        """规格 18.4 的 Canon 变更确认界面要显示「来源：第 12 章第 3 场景」。"""
        from schemas.project import ChapterCreateRequest, VolumeCreateRequest

        projects = ProjectService(db)
        volume = projects.create_volume(project_id, VolumeCreateRequest(title="第一卷"))
        chapter = projects.create_chapter(
            volume.volume_id, ChapterCreateRequest(title="第十二章")
        )

        asset = make_character(service, project_id)
        service.accept_proposal(
            asset.asset_id, chapter_id=chapter.chapter_id, reason="第 12 章确认"
        )

        entry = next(
            h for h in service.get_history(asset.asset_id) if h.change_type == "status_change"
        )
        assert entry.chapter_id == chapter.chapter_id
