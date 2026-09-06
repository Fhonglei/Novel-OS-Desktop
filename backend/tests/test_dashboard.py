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


def _failed_job(client: TestClient, project_id: str, chapter_id: str, detail: str) -> None:
    """造一条失败任务。走 JobStore 而不是 HTTP：真实的失败发生在工作流执行中途。"""
    from database.job_store import JobStore
    from schemas.jobs import JobStatus, JobType

    store = JobStore(client.app.state.db)
    job = store.create(
        project_id=project_id,
        chapter_id=chapter_id,
        job_type=JobType.CHAPTER_CONTINUE,
        progress_note="任务已开始执行",
    )
    store.transition(job["job_id"], JobStatus.RUNNING)
    store.finish(
        job["job_id"],
        status=JobStatus.FAILED,
        error_type="workflow_exception",
        error_detail=detail,
    )


def test_failed_job_shows_error_detail_not_stale_progress_note(client: TestClient) -> None:
    """失败任务的待办文案要给失败原因，不能是启动时那句过期的进度提示。

    终态迁移只写 error_detail；progress_note 被 `COALESCE(?, progress_note)`
    原样保留，通常还停在 `start_operation` 写的「任务已开始执行」。取值顺序反了
    就会得到一行自相矛盾的字：「续写 · 已失败 · 任务已开始执行」——而真正的
    原因明明已经在库里。真实数据里这条踩了 7 次。
    """
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    _failed_job(
        client, project_id, chapter_id,
        "工作流异常：TruthEvent 的 chapter_id 必须与当前草稿章节一致。",
    )

    body = client.get("/api/dashboard").json()
    job_tasks = [task for task in body["tasks"] if task["kind"] == "job"]
    assert len(job_tasks) == 1
    label = job_tasks[0]["label"]
    assert "已失败" in label
    assert "TruthEvent" in label
    assert "任务已开始执行" not in label
    assert job_tasks[0]["needs_user"] is True


def test_long_error_detail_is_marked_as_truncated(client: TestClient) -> None:
    """超长失败原因截断后要留省略号，别让半句话看着像完整信息。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    _failed_job(client, project_id, chapter_id, "工作流异常：" + "很长的原因" * 30)

    body = client.get("/api/dashboard").json()
    label = [task for task in body["tasks"] if task["kind"] == "job"][0]["label"]
    assert label.endswith("…")


def test_short_error_detail_keeps_no_ellipsis(client: TestClient) -> None:
    """没被截断就不该加省略号——那会让人以为还有没显示出来的内容。"""
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    _failed_job(client, project_id, chapter_id, "上游返回 503")

    body = client.get("/api/dashboard").json()
    label = [task for task in body["tasks"] if task["kind"] == "job"][0]["label"]
    assert label.endswith("上游返回 503")


def test_needs_user_tasks_are_newest_first(client: TestClient) -> None:
    """同组内按时间倒序：旧失败不能压在新失败前面。

    原先两趟 sort 叠出来的是「由旧到新」，与上游 SQL 的 `ORDER BY updated_at DESC`
    正好相反。真实库里 7 条失败任务全来自同一天，最早那条排在最前——而用户想
    先看到的是最近发生的那次。
    """
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    for index in range(3):
        _failed_job(client, project_id, chapter_id, f"第 {index} 次失败")

    body = client.get("/api/dashboard").json()
    job_tasks = [task for task in body["tasks"] if task["kind"] == "job"]
    assert len(job_tasks) == 3
    stamps = [task["updated_at"] for task in job_tasks]
    assert stamps == sorted(stamps, reverse=True)
    # 最后失败的那次排最前。
    assert "第 2 次失败" in job_tasks[0]["label"]


def test_awaiting_confirm_outranks_newer_failed_jobs(client: TestClient) -> None:
    """等确认提交的章节要压过更晚发生的失败任务。

    正文已经写完审完、只差点一下确认，卡在这里最容易被忘掉；失败任务重跑一次
    就行。只按时间排的话，一串新失败会把它顶到列表底下，甚至被 MAX_TASKS 截掉。
    """
    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)
    client.put(f"/api/chapters/{chapter_id}", json={"status": "awaiting_confirm"})

    # 章节之后再造失败任务，保证它们的 updated_at 更晚。
    for _ in range(2):
        _failed_job(client, project_id, chapter_id, "上游返回 503")

    body = client.get("/api/dashboard").json()
    assert body["tasks"][0]["kind"] == "chapter"
    assert "等你确认提交" in body["tasks"][0]["label"]


def test_running_job_still_shows_progress_note(client: TestClient) -> None:
    """非失败态仍以进度提示为主：那时 error_detail 可能是上一轮重试的残留。"""
    from database.job_store import JobStore
    from schemas.jobs import JobStatus, JobType

    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)

    store = JobStore(client.app.state.db)
    job = store.create(
        project_id=project_id,
        chapter_id=chapter_id,
        job_type=JobType.CHAPTER_CONTINUE,
    )
    store.transition(job["job_id"], JobStatus.RUNNING, progress_note="正在生成正文")

    body = client.get("/api/dashboard").json()
    job_tasks = [task for task in body["tasks"] if task["kind"] == "job"]
    assert len(job_tasks) == 1
    assert "正在生成正文" in job_tasks[0]["label"]
    assert job_tasks[0]["needs_user"] is False


def test_failed_job_without_any_detail_shows_type_and_status_only(client: TestClient) -> None:
    """
    error_detail 和 progress_note 都为空时，至少要显示类型与状态，不能整行空白。

    虽然正常流程不太会出现这种情况（finish 总是传 error_detail，创建总是有
    progress_note 或自动填 NULL），但 DB 层面没有 NOT NULL 约束，所以兜底要在。
    """
    from database.job_store import JobStore
    from schemas.jobs import JobStatus, JobType

    project_id = client.post("/api/projects", json={"title": "九天剑主"}).json()["project_id"]
    chapter_id = _make_chapter(client, project_id)

    store = JobStore(client.app.state.db)
    job = store.create(
        project_id=project_id,
        chapter_id=chapter_id,
        job_type=JobType.CHAPTER_CONTINUE,
        progress_note=None,  # 显式传 None
    )
    store.transition(job["job_id"], JobStatus.RUNNING)
    # finish 不传 error_detail，DB 里就是 NULL
    db = client.app.state.db
    db.execute(
        "UPDATE jobs SET status = ?, error_type = ? WHERE job_id = ?",
        (JobStatus.FAILED.value, "unknown_error", job["job_id"]),
    )

    body = client.get("/api/dashboard").json()
    job_tasks = [task for task in body["tasks"] if task["kind"] == "job"]
    assert len(job_tasks) == 1
    # 至少有类型与状态，label 不是空的
    assert "续写" in job_tasks[0]["label"]
    assert "失败" in job_tasks[0]["label"]
    # 但没有尾巴的详情段（没有第二个 ·）
    parts = job_tasks[0]["label"].split(" · ")
    assert len(parts) == 2  # 「章节续写 · 失败」，没有第三段


def test_job_type_labels_cover_every_job_type() -> None:
    """任务类型中文名必须覆盖 JobType 全部取值。

    与槽位那条同一个理由：`.get(key, key)` 兜底不会报错，缺一个键就在待办里
    显示成英文 `chapter_summarize`。加任务类型时最容易漏掉这份映射——迁移与
    枚举有守卫盯着（见 JobType 的说明），这份文案表此前没有。
    """
    from schemas.jobs import JobType
    from services.dashboard_service import _JOB_TYPE_LABELS

    assert set(_JOB_TYPE_LABELS) == {job_type.value for job_type in JobType}


def test_job_status_labels_cover_every_queried_status() -> None:
    """待办 SQL 会取哪些状态，就必须有哪些状态的中文名。

    completed / cancelled 刻意不在表里：那两种进不了待办查询。这条断言把
    「查询条件」与「文案表」钉在一起，改了 WHERE 却忘了加文案会直接红。
    """
    from services.dashboard_service import _JOB_STATUS_LABELS, _NEEDS_USER_STATUSES

    queried = {"pending", "running", "paused", "awaiting_user", "failed"}
    assert set(_JOB_STATUS_LABELS) == queried
    # 需要用户处理的那几档必须是被查出来的子集，否则永远不会出现在首屏。
    assert set(_NEEDS_USER_STATUSES) <= queried
