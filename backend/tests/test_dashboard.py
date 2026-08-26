"""首页驾驶舱聚合测试。

规格依据：18.1（首屏）、18.5（未就绪时置灰）、最高原则 13（草稿不是事实）、
23.1（空态与错误都要说明发生了什么）。

## 这组测试主要防什么

驾驶舱最容易出的错不是崩，而是**数字看着合理但含义不对**：
- 今日新增把草稿算进去（草稿不是事实）；
- 「今天没写」与「算不出今日新增」都显示成 0；
- 未就绪却给出可以开写的结论；
- 换算进度条时把没填目标总字数的项目显示成 0%。

这几条每一条都有单独的断言。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from services.dashboard_service import _SLOT_LABELS
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _make_chapter(client: TestClient, project_id: str, *, title: str = "血月之夜") -> str:
    volume = client.post(
        f"/api/projects/{project_id}/volumes", json={"title": "魔域篇"}
    )
    assert volume.status_code == 201, volume.text
    chapter = client.post(
        f"/api/volumes/{volume.json()['volume_id']}/chapters", json={"title": title}
    )
    assert chapter.status_code == 201, chapter.text
    return chapter.json()["chapter_id"]


# ============================================================================
# 令牌门禁（规格 19.2）
# ============================================================================


def test_dashboard_requires_launch_token(token: str, temp_data_dir: Path) -> None:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as bare:
        assert bare.get("/api/dashboard").status_code == 401


# ============================================================================
# 空态
# ============================================================================


def test_empty_dashboard_opens_and_guides(client: TestClient) -> None:
    """没有项目时也要能打开，并告诉用户下一步做什么。"""
    response = client.get("/api/dashboard")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["projects"] == []
    assert body["suggested_project_id"] is None
    # 不是 0：没有任何项目时「今日新增」无从计算。
    assert body["today_words_total"] is None
    assert "新建" in body["message"]


def test_new_project_reports_unknown_today_words_not_zero(client: TestClient) -> None:
    """刚建的项目没有版本记录，今日新增必须是 null 而不是 0。

    「今天没写」和「算不出来」在界面上必须分开，否则用户会以为
    统计已经接上而且真的没写。
    """
    created = client.post("/api/projects", json={"title": "九天剑主"})
    assert created.status_code == 201, created.text

    card = client.get("/api/dashboard").json()["projects"][0]
    assert card["today_words"] is None
    assert card["today_words_note"] is not None
    assert "算不出" in card["today_words_note"]


# ============================================================================
# 今日新增字数
# ============================================================================


def test_today_words_counts_committed_prose_only(client: TestClient) -> None:
    """正文写入计入今日新增，草稿不计（最高原则 13）。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)

    # 写正文：产生一个版本，计入。
    # 字数排除标点（`state_manager._count_words`），所以「血月当空。」计 4 字。
    prose = "血月当空。" * 20            # 80 字
    assert client.put(f"/api/chapters/{chapter_id}", json={"content": prose}).status_code == 200

    after_prose = client.get("/api/dashboard").json()["projects"][0]
    assert after_prose["today_words"] == 80

    # 存草稿：不产生版本，今日新增不变。
    draft = "这是草稿。" * 50
    assert client.put(
        f"/api/chapters/{chapter_id}", json={"draft_content": draft}
    ).status_code == 200

    after_draft = client.get("/api/dashboard").json()["projects"][0]
    assert after_draft["today_words"] == 80, "草稿不该计入今日新增"


def test_today_words_uses_version_delta(client: TestClient) -> None:
    """第二次写入只计增量，不是把整篇重复累加。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)

    client.put(f"/api/chapters/{chapter_id}", json={"content": "一" * 100})
    client.put(f"/api/chapters/{chapter_id}", json={"content": "一" * 180})

    card = client.get("/api/dashboard").json()["projects"][0]
    # 100（首版全计）+ 80（增量），不是 100 + 180。
    assert card["today_words"] == 180


def test_today_words_can_be_negative(client: TestClient) -> None:
    """今天删了字就是负增长。显示负数比显示 0 更接近事实。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)

    client.put(f"/api/chapters/{chapter_id}", json={"content": "一" * 200})
    client.put(f"/api/chapters/{chapter_id}", json={"content": "一" * 50})

    card = client.get("/api/dashboard").json()["projects"][0]
    assert card["today_words"] == 50   # 200 首版 + (50-200) 增量


# ============================================================================
# 进度条
# ============================================================================


def test_progress_ratio_is_null_without_target(client: TestClient) -> None:
    """没填目标总字数时不给比例，UI 不画进度条而不是显示 0%。"""
    client.post("/api/projects", json={"title": "九天剑主"})
    card = client.get("/api/dashboard").json()["projects"][0]
    assert card["target_total_words"] is None
    assert card["progress_ratio"] is None


def test_progress_ratio_counts_committed_only(client: TestClient) -> None:
    """进度分母是用户填的目标，分子只算已提交章节。

    未提交的正文不是 Canon，不该推高进度条。
    """
    project_id = client.post(
        "/api/projects", json={"title": "九天剑主", "target_total_words": 1000}
    ).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    client.put(f"/api/chapters/{chapter_id}", json={"content": "一" * 400})

    card = client.get("/api/dashboard").json()["projects"][0]
    assert card["target_total_words"] == 1000
    # 章节还是 drafting，没提交，所以已提交字数为 0。
    assert card["committed_words"] == 0
    assert card["progress_ratio"] == 0.0


# ============================================================================
# 就绪度（规格 18.5）
# ============================================================================


def test_readiness_blocks_when_required_slots_unbound(client: TestClient) -> None:
    """全新库里没有任何模型绑定，必须报未就绪并说出缺什么。"""
    body = client.get("/api/dashboard").json()
    readiness = body["readiness"]

    assert readiness["ready"] is False
    # 七个必需槽位（规格 3.1，REQUIRED_SLOTS）。
    assert readiness["unbound_required_count"] == 7
    # 两个可选：ai_style_detection 与 embedding。
    assert readiness["unbound_optional_count"] == 2
    # 文案必须给出具体槽位名，不能只说「未就绪」。
    assert "正文生成与精修" in readiness["message"]


def test_slot_labels_cover_all_nine_slots() -> None:
    """后端的槽位中文名必须覆盖全部九个（规格 3.1）。

    这条防的是新增槽位时只改了枚举与迁移、忘了改这里，
    导致就绪度文案里冒出一个英文 slot id。
    """
    from schemas.model_config import CapabilitySlot

    assert set(_SLOT_LABELS) == {slot.value for slot in CapabilitySlot}
    assert len(_SLOT_LABELS) == 9


# ============================================================================
# 待办
# ============================================================================


def test_awaiting_confirm_chapter_surfaces_as_needs_user(client: TestClient) -> None:
    """等确认提交的章节最容易被忘掉，必须出现在待办且标为需要用户处理。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    client.put(f"/api/chapters/{chapter_id}", json={"status": "awaiting_confirm"})

    body = client.get("/api/dashboard").json()
    chapter_tasks = [task for task in body["tasks"] if task["kind"] == "chapter"]
    assert len(chapter_tasks) == 1
    assert chapter_tasks[0]["needs_user"] is True
    assert "等你确认提交" in chapter_tasks[0]["label"]
    assert "等你处理" in body["message"]


def test_suggested_entry_points_at_chapter_in_progress(client: TestClient) -> None:
    """「继续写」要指向正在写的那一章。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id, title="血月之夜")
    client.put(f"/api/chapters/{chapter_id}", json={"status": "drafting"})

    body = client.get("/api/dashboard").json()
    assert body["suggested_project_id"] == project_id
    assert body["suggested_chapter_id"] == chapter_id
    assert "血月之夜" in body["suggested_chapter_label"]
