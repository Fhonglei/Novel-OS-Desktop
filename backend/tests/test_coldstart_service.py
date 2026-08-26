"""测试 ColdstartService 的 8 步检测（规格 29.1）。

覆盖点：
1. 8 步按顺序检测，遇到第一个不满足的立即返回
2. 第 5、6、7 步的结构化 UI 提示（规格 29.1 末句）与 Phase 标注
3. 8 步全过时返回 ready
4. 项目不存在时抛专用异常（让 API 层能返回 404）

## 为什么用 make_asset 而不是 State Manager

这些测试搭的是「项目已经处于第 N 步」的前置状态，不是测写入路径。
`make_asset` 直接插库，能一步造出 candidate / plan / canon 任意分层；
走 State Manager 要先建 candidate 再迁移，噪声大且与本测试的关注点无关。
第 4 步用到的 canon 状态是例外情况的反面——它也只是前置状态。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from database.connection import Database
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    ProjectRepository,
)
from services.coldstart_service import (
    NEAR_TERM_CHAPTER_COUNT,
    TOTAL_STEPS,
    ColdstartProjectNotFoundError,
    ColdstartService,
)
from tests.conftest_db import (
    make_asset,
    make_chapter,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def service(db: Database) -> ColdstartService:
    return ColdstartService(
        project_repo=ProjectRepository(db),
        bible_repo=BibleRepository(db),
        chapter_repo=ChapterRepository(db),
    )


# ========================================================================
# 建数据辅助：按步骤逐层堆叠前置状态
# ========================================================================


def configured_project(db: Database) -> str:
    """第 1 步已满足的项目：四个基础参数都填了。"""
    return make_project(
        db,
        title="逆天剑主",
        genre="玄幻",
        target_total_words=1_500_000,
        chapter_target_words=3000,
    )


def add_seed(db: Database, project_id: str) -> str:
    """第 2 步 a 路径：一句话故事种子，落成 reference 资产。"""
    return make_asset(
        db,
        project_id,
        asset_type="reference",
        name="故事种子",
        payload={
            "content": "被逐出宗门的少年靠残缺功法逆袭",
            "reference_type": "seed",
        },
    )


def add_proposal_items(db: Database, project_id: str, *, status: str = "candidate") -> None:
    """第 3 步的五项：主角、初始处境、核心冲突、世界规则骨架、初始红线。"""
    make_asset(
        db,
        project_id,
        asset_type="character",
        name="林烬",
        payload={
            "role_type": "protagonist",
            "identity": "被青岚宗放逐的前任少主",
        },
        status=status,
    )
    make_asset(
        db,
        project_id,
        asset_type="narrative_line",
        name="夺回宗门",
        payload={"line_type": "main"},
        status=status,
    )
    make_asset(
        db,
        project_id,
        asset_type="world_rule",
        name="灵气修行体系",
        payload={"content": "灵气分九层，越阶不可跨越"},
        status=status,
    )
    make_asset(
        db,
        project_id,
        asset_type="redline",
        name="主角不得滥杀无辜",
        payload={"scope": "global"},
        status=status,
    )


def add_volume_outline(db: Database, project_id: str, *, status: str = "plan") -> str:
    """第 5 步：第一卷卷纲。"""
    return make_asset(
        db,
        project_id,
        asset_type="outline",
        name="第一卷卷纲",
        payload={
            "level": "volume",
            "volume_number": 1,
            "content": "从被逐出宗门到重返山门",
            "covers_from": 1,
            "covers_to": 30,
        },
        status=status,
    )


def add_near_term_outline(
    db: Database,
    project_id: str,
    *,
    covers_from: int = 1,
    covers_to: int = NEAR_TERM_CHAPTER_COUNT,
    status: str = "plan",
) -> str:
    """第 6 步：近纲。默认覆盖前 5 章。"""
    return make_asset(
        db,
        project_id,
        asset_type="outline",
        name=f"近纲 第 {covers_from}-{covers_to} 章",
        payload={
            "level": "near_term",
            "content": "开局被逐、拾得残卷、初次交手",
            "covers_from": covers_from,
            "covers_to": covers_to,
        },
        status=status,
    )


def add_style_profile(db: Database, project_id: str, *, status: str = "plan") -> str:
    """第 7 步：StyleProfile。"""
    return make_asset(
        db,
        project_id,
        asset_type="style_profile",
        name="冷硬简洁",
        payload={"dialogue_ratio": 0.4},
        status=status,
    )


def fully_ready_project(db: Database) -> str:
    """8 步全部满足的项目。"""
    project_id = configured_project(db)
    add_seed(db, project_id)
    add_proposal_items(db, project_id, status="canon")
    add_volume_outline(db, project_id)
    add_near_term_outline(db, project_id)
    add_style_profile(db, project_id)
    return project_id


def assert_step(result: dict[str, Any], step: int) -> None:
    """检测结果停在指定步骤，且共有字段齐全。"""
    assert result["step"] == step
    assert result["passed"] is False
    assert result["ready"] is False
    assert result["message"].strip()


# ========================================================================
# 第 1 步：新建项目并填写基础参数
# ========================================================================


class TestStep1ProjectParams:
    def test_missing_params_stops_at_step1(
        self, service: ColdstartService, db: Database
    ) -> None:
        """题材是占位值、总字数为空时停在第 1 步并列出缺失项。"""
        project_id = make_project(db, title="无名之书")

        result = service.check_and_guide(project_id)

        assert_step(result, 1)
        assert result["missing"] == ["题材", "预计总字数"]
        assert result["ui_hint"]["action"] == "open_project_settings"
        assert result["ui_hint"]["project_id"] == project_id

    def test_configured_project_passes_step1(
        self, service: ColdstartService, db: Database
    ) -> None:
        """四个参数齐全后越过第 1 步，落到第 2 步。"""
        project_id = configured_project(db)

        result = service.check_and_guide(project_id)

        assert_step(result, 2)

    def test_missing_project_raises(self, service: ColdstartService) -> None:
        """项目不存在时抛专用异常，让 API 层能返回 404。"""
        with pytest.raises(ColdstartProjectNotFoundError) as exc_info:
            service.check_and_guide("nonexistent")

        assert "不存在" in str(exc_info.value)


# ========================================================================
# 第 2 步：选择创作起点（三种方式任选）
# ========================================================================


class TestStep2StartingPoint:
    def test_no_starting_point_stops_at_step2(
        self, service: ColdstartService, db: Database
    ) -> None:
        project_id = configured_project(db)

        result = service.check_and_guide(project_id)

        assert_step(result, 2)
        assert result["ui_hint"]["action"] == "open_starting_point_picker"
        assert "故事种子" in result["message"]

    def test_story_seed_satisfies_step2(
        self, service: ColdstartService, db: Database
    ) -> None:
        """a 路径：一句话故事种子。"""
        project_id = configured_project(db)
        add_seed(db, project_id)

        result = service.check_and_guide(project_id)

        assert_step(result, 3)

    def test_imported_setting_satisfies_step2(
        self, service: ColdstartService, db: Database
    ) -> None:
        """b 路径：已有设定文档批量导入，落成设定类资产。"""
        project_id = configured_project(db)
        make_asset(
            db, project_id, asset_type="location", name="青岚宗", payload={}
        )

        result = service.check_and_guide(project_id)

        assert_step(result, 3)

    def test_imported_chapter_satisfies_step2(
        self, service: ColdstartService, db: Database
    ) -> None:
        """c 路径：导入前几章旧文。空壳章节不算，有正文才算。"""
        project_id = configured_project(db)
        volume_id = make_volume(db, project_id)
        make_chapter(db, project_id, volume_id, number=1)  # 空壳，不算起点

        assert_step(service.check_and_guide(project_id), 2)

        make_chapter(
            db,
            project_id,
            volume_id,
            number=2,
            content="他被逐出山门那天，天上落着雪。",
            status="committed",
        )

        assert_step(service.check_and_guide(project_id), 3)


# ========================================================================
# 第 3、4 步：初始设定提案与逐项确认写入 Canon
# ========================================================================


class TestStep3And4SettingProposal:
    def test_incomplete_proposal_stops_at_step3(
        self, service: ColdstartService, db: Database
    ) -> None:
        """五项缺三项时停在第 3 步，missing 列出缺的项。"""
        project_id = configured_project(db)
        add_seed(db, project_id)
        make_asset(
            db,
            project_id,
            asset_type="character",
            name="林烬",
            payload={"role_type": "protagonist", "identity": "前任少主"},
        )

        result = service.check_and_guide(project_id)

        assert_step(result, 3)
        assert result["missing"] == ["核心冲突", "世界规则骨架", "初始红线"]
        assert result["ui_hint"]["action"] == "open_setting_structurer"

    def test_candidate_proposal_passes_step3_but_stops_at_step4(
        self, service: ColdstartService, db: Database
    ) -> None:
        """提案齐全但停在 candidate：第 3 步过，第 4 步不过。

        这是规格 10.1 与「用户逐项确认」在检测上的体现——
        candidate 永不进 ContextPacket（最高原则 17）。
        """
        project_id = configured_project(db)
        add_seed(db, project_id)
        add_proposal_items(db, project_id, status="candidate")

        result = service.check_and_guide(project_id)

        assert_step(result, 4)
        assert result["missing"] == [
            "主角",
            "初始处境",
            "核心冲突",
            "世界规则骨架",
            "初始红线",
        ]
        assert result["ui_hint"]["action"] == "open_proposal_confirm_ui"

    def test_canon_proposal_passes_step4(
        self, service: ColdstartService, db: Database
    ) -> None:
        """五项都进 Canon 后越过第 4 步，落到第 5 步。"""
        project_id = configured_project(db)
        add_seed(db, project_id)
        add_proposal_items(db, project_id, status="canon")

        result = service.check_and_guide(project_id)

        assert_step(result, 5)


# ========================================================================
# 第 5、6、7 步：跳过提示的结构化返回（规格 29.1 末句）
# ========================================================================


class TestSkippableStepsReturnUiHints:
    @pytest.fixture
    def canon_project(self, db: Database) -> str:
        """前 4 步已满足的项目。"""
        project_id = configured_project(db)
        add_seed(db, project_id)
        add_proposal_items(db, project_id, status="canon")
        return project_id

    def test_step5_returns_outline_editor_hint(
        self, service: ColdstartService, canon_project: str
    ) -> None:
        """第 5 步（卷纲）：open_outline_editor + Phase 6 标注。"""
        result = service.check_and_guide(canon_project)

        assert_step(result, 5)
        assert result["ui_hint"] == {
            "action": "open_outline_editor",
            "project_id": canon_project,
        }
        assert result["skippable"] is True
        assert result["phase"] == "Phase 6"
        assert "Phase 6" in result["message"]

    def test_step6_returns_chapter_goal_wizard_hint(
        self, service: ColdstartService, canon_project: str, db: Database
    ) -> None:
        """第 6 步（前 5 章近纲）：open_chapter_goal_wizard + Phase 6 标注。"""
        add_volume_outline(db, canon_project)

        result = service.check_and_guide(canon_project)

        assert_step(result, 6)
        assert result["ui_hint"] == {
            "action": "open_chapter_goal_wizard",
            "project_id": canon_project,
        }
        assert result["skippable"] is True
        assert result["phase"] == "Phase 6"

    def test_step6_counts_partial_coverage_as_incomplete(
        self, service: ColdstartService, canon_project: str, db: Database
    ) -> None:
        """近纲只覆盖前 2 章时第 6 步不过，missing 列出没覆盖的章。

        只判「有没有近纲资产」会让这种情况误判为通过。
        """
        add_volume_outline(db, canon_project)
        add_near_term_outline(db, canon_project, covers_from=1, covers_to=2)

        result = service.check_and_guide(canon_project)

        assert_step(result, 6)
        assert result["missing"] == ["第 3 章", "第 4 章", "第 5 章"]

    def test_step6_ignores_candidate_outline(
        self, service: ColdstartService, canon_project: str, db: Database
    ) -> None:
        """停在 candidate 的近纲不算已确认（规格 10.1）。"""
        add_volume_outline(db, canon_project)
        add_near_term_outline(db, canon_project, status="candidate")

        result = service.check_and_guide(canon_project)

        assert_step(result, 6)
        assert result["missing"] == [
            f"第 {n} 章" for n in range(1, NEAR_TERM_CHAPTER_COUNT + 1)
        ]

    def test_step7_returns_chapter_creation_wizard_hint_and_baseline_warning(
        self, service: ColdstartService, canon_project: str, db: Database
    ) -> None:
        """第 7 步（StyleProfile）：open_chapter_creation_wizard + Phase 8 标注。

        规格 29.1 末句要求提示「跳过后 AI 味检测的统计层没有基线可比，
        只能跑规则层」，文案里必须有这句代价说明。
        """
        add_volume_outline(db, canon_project)
        add_near_term_outline(db, canon_project)

        result = service.check_and_guide(canon_project)

        assert_step(result, 7)
        assert result["ui_hint"] == {
            "action": "open_chapter_creation_wizard",
            "project_id": canon_project,
        }
        assert result["skippable"] is True
        assert result["phase"] == "Phase 8"
        assert "统计层" in result["message"]
        assert "规则层" in result["message"]

    def test_earlier_steps_are_not_skippable(
        self, service: ColdstartService, db: Database
    ) -> None:
        """第 1 到 4 步不带 skippable / phase：它们是硬前置。"""
        project_id = configured_project(db)

        result = service.check_and_guide(project_id)

        assert_step(result, 2)
        assert "skippable" not in result
        assert "phase" not in result


# ========================================================================
# 第 8 步：全部就绪
# ========================================================================


class TestStep8Ready:
    def test_all_steps_passed_returns_ready(
        self, service: ColdstartService, db: Database
    ) -> None:
        """8 步全过时返回 ready，且不带引导字段。"""
        project_id = fully_ready_project(db)

        result = service.check_and_guide(project_id)

        assert result["step"] == TOTAL_STEPS
        assert result["passed"] is True
        assert result["ready"] is True
        assert result["message"] == "项目已就绪，可以开始对话"
        assert "ui_hint" not in result
        assert "missing" not in result

    def test_check_returns_first_unsatisfied_step_only(
        self, service: ColdstartService, db: Database
    ) -> None:
        """遇到第一个不满足的立即返回：缺第 5 步时不报告第 6、7 步。

        逐步放开前置条件，验证返回的步骤号单调推进。
        """
        project_id = configured_project(db)
        assert service.check_and_guide(project_id)["step"] == 2

        add_seed(db, project_id)
        assert service.check_and_guide(project_id)["step"] == 3

        add_proposal_items(db, project_id, status="candidate")
        assert service.check_and_guide(project_id)["step"] == 4

        add_proposal_items(db, project_id, status="canon")
        assert service.check_and_guide(project_id)["step"] == 5

        add_volume_outline(db, project_id)
        assert service.check_and_guide(project_id)["step"] == 6

        add_near_term_outline(db, project_id)
        assert service.check_and_guide(project_id)["step"] == 7

        add_style_profile(db, project_id)
        assert service.check_and_guide(project_id)["ready"] is True


# ========================================================================
# API 层：GET /api/chat/coldstart/{project_id}
#
# 放在本文件而不是 test_chat_router.py：这个接口是冷启动的一部分，
# 与上面的判据测试改动同一份契约，分开放会让两处失去关联。
# ========================================================================


class TestColdstartEndpoint:
    @pytest.fixture
    def client(self, temp_data_dir: Path):
        from fastapi.testclient import TestClient

        from main import create_app, generate_launch_token
        from utils.auth import TOKEN_HEADER
        from utils.paths import RuntimePaths

        token = generate_launch_token()
        app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
        with TestClient(app) as test_client:
            test_client.headers.update({TOKEN_HEADER: token})
            yield test_client

    def test_endpoint_returns_guidance(self, client) -> None:
        """接口返回结构化引导：新建项目停在第 1 步。"""
        from database.state_manager import StateManager

        project_id = StateManager(client.app.state.db).create_project(title="测试项目")

        resp = client.get(f"/api/chat/coldstart/{project_id}")

        assert resp.status_code == 200
        data = resp.json()
        assert data["step"] == 1
        assert data["ready"] is False
        assert data["ui_hint"]["action"] == "open_project_settings"
        assert data["ui_hint"]["project_id"] == project_id

    def test_endpoint_returns_ready_when_all_steps_passed(self, client) -> None:
        """8 步全过时接口返回 ready。"""
        project_id = fully_ready_project(client.app.state.db)

        resp = client.get(f"/api/chat/coldstart/{project_id}")

        assert resp.status_code == 200
        data = resp.json()
        assert data["ready"] is True
        assert data["message"] == "项目已就绪，可以开始对话"

    def test_endpoint_returns_404_for_missing_project(self, client) -> None:
        """项目不存在返回 404，错误信息是中文（规格 23.1）。"""
        resp = client.get("/api/chat/coldstart/nonexistent")

        assert resp.status_code == 404
        assert "不存在" in resp.json()["detail"]
