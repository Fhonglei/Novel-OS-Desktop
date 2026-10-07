"""W25 章节与选区 API 合同测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import hashlib

import pytest
from fastapi.testclient import TestClient

from database.repositories import ChapterRepository, JobRepository, ProjectRepository
from main import create_app, generate_launch_token
from schemas.jobs import JobStatus
from services.chapter_operations_service import (
    REQUIRED_GENERATION_AGENT_IDS,
    ChapterOperationsService,
)
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.blueprints: dict[str, dict[str, Any]] = {}

    def start_operation(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    def update_blueprint(self, **kwargs: Any) -> dict[str, Any]:
        blueprint = kwargs["blueprint"]
        self.blueprints[kwargs["job_id"]] = blueprint
        return blueprint


class RecordingReadinessGate:
    def __init__(self) -> None:
        self.agent_ids: list[str] | None = None

    def assert_ready_for(self, agent_ids: list[str]) -> None:
        self.agent_ids = agent_ids


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def api(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    recorder = RecordingExecutor()
    readiness_gate = RecordingReadinessGate()
    with TestClient(app) as client:
        client.headers.update({TOKEN_HEADER: token})
        db = app.state.db
        app.state.chapter_operations_service = ChapterOperationsService(
            chapter_repo=ChapterRepository(db),
            project_repo=ProjectRepository(db),
            job_repo=JobRepository(db),
            job_store=app.state.job_store,
            executor=recorder,
            generation_readiness_gate=readiness_gate,
        )
        yield client, app, recorder


@pytest.fixture
def chapter(api):
    client, _, _ = api
    project = client.post("/api/projects", json={"title": "测试项目"}).json()
    volume = client.post(
        f"/api/projects/{project['project_id']}/volumes",
        json={"title": "第一卷"},
    ).json()
    chapter = client.post(
        f"/api/volumes/{volume['volume_id']}/chapters",
        json={"title": "第一章"},
    ).json()
    return project["project_id"], chapter["chapter_id"]


def _assert_accepted(response, expected_type: str) -> str:
    assert response.status_code == 202
    body = response.json()
    assert body["job"]["job_type"] == expected_type
    assert body["job"]["status"] == "pending"
    assert body["stream_url"] == f"/api/jobs/{body['job']['job_id']}/stream"
    return body["job"]["job_id"]


def _seed_review_finding(client, app, project_id, chapter_id, text="已有的正文。"):
    from database.finding_store import FindingStore

    client.put(f"/api/chapters/{chapter_id}", json={"content": text})
    accepted = client.post(f"/api/chapters/{chapter_id}/review", json={"project_id": project_id}).json()
    job_id = accepted["job"]["job_id"]
    FindingStore(app.state.db).record_review(
        project_id=project_id, chapter_id=chapter_id, job_id=job_id, review_id="review-1",
        findings=[{"finding_id": "f1", "job_id": job_id, "chapter_id": chapter_id,
                   "source_agent": "reviewer_editor", "category": "logic", "severity": "major",
                   "finding_kind": "defect", "description": "人物动机缺少依据", "auto_fixable": True,
                   "revision_round": 0}],
        review_provenance={"review_batch_id": "batch-1", "source_draft_hash": hashlib.sha256(text.encode()).hexdigest(),
                           "revision_round": 0, "checked_sources": ["comprehensive_review"]},
    )


def test_generate_chapter_gate_receives_complete_agent_set(api, chapter):
    client, _, recorder = api
    project_id, chapter_id = chapter
    response = client.post(
        f"/api/chapters/{chapter_id}/generate",
        json={"project_id": project_id, "instruction": "生成章节"},
    )
    _assert_accepted(response, "chapter_generate")
    gate = client.app.state.chapter_operations_service.generation_readiness_gate
    assert gate.agent_ids == list(REQUIRED_GENERATION_AGENT_IDS)
    assert len(recorder.calls) == 1


def test_blueprint_preflight_only_needs_planning_model(api, chapter):
    client, app, _ = api
    project_id, chapter_id = chapter
    response = client.post(f"/api/chapters/{chapter_id}/blueprint", json={"project_id": project_id})
    _assert_accepted(response, "chapter_generate")
    assert app.state.chapter_operations_service.generation_readiness_gate.agent_ids == ["plot_planner"]


def test_zero_revision_generation_does_not_require_reviser_or_memory(api, chapter):
    client, app, _ = api
    project_id, chapter_id = chapter
    response = client.post(f"/api/chapters/{chapter_id}/generate", json={
        "project_id": project_id,
        "generation_params": {"candidate_count": 1, "revision_max_rounds": 0,
                              "chapter_target_words": 3000, "chapter_word_tolerance": 0.2},
        "specialist_checks": ["continuity"],
    })
    _assert_accepted(response, "chapter_generate")
    assert app.state.chapter_operations_service.generation_readiness_gate.agent_ids == [
        "plot_planner", "prose_writer", "reviewer_editor", "continuity_checker",
    ]


def test_generate_chapter_unready_is_503_without_job_or_executor_call(api, chapter):
    from models.resolver import ModelResolver

    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.chapter_operations_service.generation_readiness_gate = ModelResolver(app.state.db)
    before = app.state.db.query_scalar("SELECT COUNT(*) FROM jobs")

    response = client.post(
        f"/api/chapters/{chapter_id}/generate",
        json={"project_id": project_id, "instruction": "生成章节"},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "尚未绑定模型" in detail
    assert "模型设置" in detail
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM jobs") == before
    assert recorder.calls == []


def test_generate_chapter_accepts_opaque_id_and_preserves_input(api, chapter):
    """用户填的字段一个不改地传下去，并补齐工作流必需的确定性约束。

    不用整体相等断言：payload 里除了用户输入，还有服务层按规格 7.5 算好的
    约束（章号、近纲窗口、项目创作参数）。整体相等会把「新增一项约束」
    误报成「用户输入被改了」——这两件事的处置完全不同，得分开断言。
    """
    client, _, recorder = api
    project_id, chapter_id = chapter
    response = client.post(
        f"/api/chapters/{chapter_id}/generate",
        json={"project_id": project_id, "outline_reference": "v1c1"},
    )
    _assert_accepted(response, "chapter_generate")
    call = recorder.calls[-1]
    assert call["chapter_id"] == chapter_id
    assert call["intent_request"]["operation"] == "chapter_generate"
    payload = call["intent_request"]["payload"]
    # 用户输入原样透传，未填的保持 None，不许被约束覆盖成猜出来的值。
    assert payload["project_id"] == project_id
    assert payload["outline_reference"] == "v1c1"
    assert payload["instruction"] is None
    assert payload["blueprint_job_id"] is None


def test_generate_chapter_payload_carries_workflow_constraints(api, chapter):
    """节点不查库，所以 objective 与近纲窗口必须由服务层算进 payload。

    这条曾经是缺陷：`OutlineDirectorTask` 要求 objective 必填、近纲任务必须
    带覆盖范围，而这条路径原本什么都不给。少了它工作流在近纲节点直接失败。
    """
    client, _, recorder = api
    project_id, chapter_id = chapter
    response = client.post(
        f"/api/chapters/{chapter_id}/generate",
        json={"project_id": project_id},
    )
    _assert_accepted(response, "chapter_generate")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["chapter_number"] == 1
    assert payload["required_level"] == "near_term"
    # 窗口从本章开始，跨度取自冷启动那个唯一定义，不在测试里另抄一个数。
    from services.coldstart_service import NEAR_TERM_CHAPTER_COUNT

    assert payload["covers_from"] == 1
    assert payload["covers_to"] == NEAR_TERM_CHAPTER_COUNT
    # 章节没设目标时也得给出一句能执行的指令，不能是空串。
    assert payload["objective"].strip()


# ---------------------------------------------------------------------------
# 章节级目标字数进生成 payload（迁移 027）
#
# 写手只认 payload 里的 chapter_target_words。本章设过却没进 payload，写手就按
# 作品默认写，而详情页按本章设定判——用户看到的是「设了没用」。
# ---------------------------------------------------------------------------


def _generate_payload(client, recorder, project_id, chapter_id, **extra):
    response = client.post(
        f"/api/chapters/{chapter_id}/generate", json={"project_id": project_id, **extra}
    )
    _assert_accepted(response, "chapter_generate")
    return recorder.calls[-1]["intent_request"]["payload"]


def test_generate_uses_project_default_when_chapter_target_unset(api, chapter):
    client, _, recorder = api
    project_id, chapter_id = chapter
    assert _generate_payload(client, recorder, project_id, chapter_id)["chapter_target_words"] == 3000


def test_generate_uses_chapter_target_when_set(api, chapter):
    client, _, recorder = api
    project_id, chapter_id = chapter
    assert client.put(
        f"/api/chapters/{chapter_id}/target-words", json={"target_words": 1800}
    ).status_code == 200

    assert _generate_payload(client, recorder, project_id, chapter_id)["chapter_target_words"] == 1800

    # 回到跟随作品默认之后，下一次生成也跟着回去。
    client.put(f"/api/chapters/{chapter_id}/target-words", json={"target_words": None})
    assert _generate_payload(client, recorder, project_id, chapter_id)["chapter_target_words"] == 3000


def test_blueprint_generation_also_uses_chapter_target(api, chapter):
    """蓝图与正文走同一套约束：蓝图按 3000 字排场景、正文按 1800 字写，会写不完。"""
    client, _, recorder = api
    project_id, chapter_id = chapter
    client.put(f"/api/chapters/{chapter_id}/target-words", json={"target_words": 1800})
    response = client.post(
        f"/api/chapters/{chapter_id}/blueprint", json={"project_id": project_id}
    )
    _assert_accepted(response, "chapter_generate")
    assert recorder.calls[-1]["intent_request"]["payload"]["chapter_target_words"] == 1800


def test_one_off_generation_params_still_win_over_chapter_target(api, chapter):
    """向导里「本次生成」的临时覆盖优先级最高。"""
    client, _, recorder = api
    project_id, chapter_id = chapter
    client.put(f"/api/chapters/{chapter_id}/target-words", json={"target_words": 1800})
    payload = _generate_payload(
        client, recorder, project_id, chapter_id,
        generation_params={
            "candidate_count": 1, "revision_max_rounds": 1, "chapter_target_words": 4500,
            "chapter_word_tolerance": 0.2, "chapter_token_budget": None,
        },
    )
    assert payload["chapter_target_words"] == 4500


@pytest.mark.parametrize(
    ("path", "payload", "job_type", "operation"),
    [
        ("blueprint", {"force_regenerate": True}, "chapter_generate", "blueprint_generate"),
        ("review", {"scope": "quick"}, "chapter_review", "chapter_review"),
        ("revise", {"finding_ids": ["f1"]}, "chapter_revise", "chapter_revise"),
    ],
)
def test_chapter_operations_dispatch_all_parameters(
    api, chapter, path, payload, job_type, operation
):
    client, app, recorder = api
    project_id, chapter_id = chapter
    if path == "review":
        # 审校的是已有正文：空章节会被 409 拒掉（见 test_review_existing_draft）。
        client.put(f"/api/chapters/{chapter_id}", json={"content": "已有的正文。"})
    elif path == "revise":
        _seed_review_finding(client, app, project_id, chapter_id)
    response = client.post(
        f"/api/chapters/{chapter_id}/{path}",
        json={"project_id": project_id, **payload},
    )
    _assert_accepted(response, job_type)
    assert recorder.calls[-1]["intent_request"]["operation"] == operation
    for key, value in payload.items():
        assert recorder.calls[-1]["intent_request"]["payload"][key] == value


def test_revision_freezes_current_draft_and_selected_findings(api, chapter):
    client, app, recorder = api
    project_id, chapter_id = chapter
    _seed_review_finding(client, app, project_id, chapter_id)
    response = client.post(f"/api/chapters/{chapter_id}/revise", json={
        "project_id": project_id, "finding_ids": ["f1"], "instruction": "保留结尾，只补动机",
    })
    _assert_accepted(response, "chapter_revise")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["existing_draft"] == "已有的正文。"
    assert payload["instruction"] == "保留结尾，只补动机"
    assert payload["revision_findings"][0]["finding_id"] == "f1"
    assert payload["revision_max_rounds"] == 1
    assert app.state.chapter_operations_service.generation_readiness_gate.agent_ids == ["reviser", "reviewer_editor"]


@pytest.mark.parametrize("invalid_reason", ["changed_draft", "resolved", "superseded", "unknown"])
def test_revision_rejects_stale_or_unrelated_findings_without_starting_job(api, chapter, invalid_reason):
    from database.finding_store import FindingStore

    client, app, recorder = api
    project_id, chapter_id = chapter
    _seed_review_finding(client, app, project_id, chapter_id)
    if invalid_reason == "changed_draft":
        app.state.db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", ("已改变的正文", chapter_id))
    elif invalid_reason == "resolved":
        app.state.db.execute("UPDATE findings SET resolved = 1 WHERE finding_id = ?", ("f1",))
    elif invalid_reason == "superseded":
        FindingStore(app.state.db).supersede_for_job(recorder.calls[-1]["job_id"], reason="候选已变更")
    count = len(recorder.calls)
    response = client.post(f"/api/chapters/{chapter_id}/revise", json={
        "project_id": project_id, "finding_ids": ["other" if invalid_reason == "unknown" else "f1"],
    })
    assert response.status_code == 409
    assert len(recorder.calls) == count


@pytest.mark.parametrize("path", ["polish", "rewrite", "expand"])
def test_selection_operations_use_draft_and_preserve_range(api, chapter, path):
    client, app, recorder = api
    project_id, chapter_id = chapter
    client.put(f"/api/chapters/{chapter_id}", json={"content": "旧正文内容"})
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
        ("草稿正文用于选区", chapter_id),
    )
    response = client.post(
        f"/api/selection/{path}",
        json={
            "project_id": project_id,
            "chapter_id": chapter_id,
            "selection_start": 0,
            "selection_end": 4,
            "instruction": "保持语气",
        },
    )
    _assert_accepted(response, f"selection_{path}")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["source_kind"] == "draft"
    assert payload["selected_text"] == "草稿正文"
    assert payload["full_text"] == "草稿正文用于选区"
    assert payload["source_hash"]


@pytest.mark.parametrize("path", ["polish", "rewrite", "expand", "continue", "summarize"])
def test_selection_family_rechecks_explicit_cloud_consent(api, chapter, path):
    from types import SimpleNamespace
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute("UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", ("草稿正文用于选区", chapter_id))
    service = app.state.chapter_operations_service
    service.generation_readiness_gate = SimpleNamespace(
        assert_ready_for=lambda agents: None,
        operation_readiness=lambda operation: SimpleNamespace(ready=True, issues=[], requires_cloud_consent=True))
    payload = {"project_id": project_id, "chapter_id": chapter_id, "cloud_consented": False}
    if path == "continue":
        payload["cursor_offset"] = 2
    elif path != "summarize":
        payload.update(selection_start=0, selection_end=2)
    assert client.post(f"/api/selection/{path}", json=payload).status_code == 409
    assert recorder.calls == []
    service.generation_readiness_gate.operation_readiness = lambda operation: SimpleNamespace(ready=True, issues=[], requires_cloud_consent=False)
    assert client.post(f"/api/selection/{path}", json=payload).status_code == 202


def test_continue_slices_preceding_text_and_uses_zero_width_selection(api, chapter):
    """续写：前文在服务层切好，选区是零宽的。

    两件事各有理由：
    - 前文切片必须在服务层——Agent 与节点都不查库（规格 7.5、9.7）。
    - 选区零宽（start == end）是因为续写在光标处**插入**，不替换任何字符。
      补丁层按这个坐标落插入补丁。
    """
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
        ("前面的正文后面的正文", chapter_id),
    )
    response = client.post(
        "/api/selection/continue",
        json={"project_id": project_id, "chapter_id": chapter_id, "cursor_offset": 5},
    )
    _assert_accepted(response, "chapter_continue")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["preceding_text"] == "前面的正文"
    assert payload["selection_start"] == payload["selection_end"] == 5
    assert payload["selected_text"] == ""
    assert payload["source_hash"]


def test_start_failure_records_real_reason_not_a_fixed_sentence(api, chapter):
    """调度失败要把真实原因写进 error_detail，别只留一句「初始化失败」。

    这条尤其要紧，因为 `_map_error` 刻意把未预期异常收敛成一句不带内情的
    500「章节操作失败」——响应里查不到原因，库里这条记录就是唯一的出处。
    """
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", ("前面的正文", chapter_id)
    )

    def explode(**_kwargs):
        raise RuntimeError("线程池已关闭")

    recorder.start_operation = explode

    response = client.post(
        "/api/selection/continue",
        json={"project_id": project_id, "chapter_id": chapter_id, "cursor_offset": 3},
    )
    assert response.status_code == 500
    # 响应本身不带内情，所以下面那几条断言才是这个缺陷的唯一防线。
    assert "线程池" not in response.text

    row = app.state.db.query_one(
        "SELECT status, error_type, error_detail FROM jobs ORDER BY created_at DESC LIMIT 1"
    )
    assert row["status"] == "failed"
    assert row["error_type"] == "operation_start_failed"
    assert "线程池已关闭" in row["error_detail"]


def test_continue_rejects_cursor_beyond_text(api, chapter):
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?", ("短文", chapter_id)
    )
    response = client.post(
        "/api/selection/continue",
        json={"project_id": project_id, "chapter_id": chapter_id, "cursor_offset": 99},
    )
    assert response.status_code == 409
    assert "超出正文长度" in response.json()["detail"]


def test_continue_on_empty_chapter_says_what_to_do(api, chapter):
    """空章节续写要说清「先写下开头」，不是抛一句「没有正文」。"""
    client, app, recorder = api
    project_id, chapter_id = chapter
    # content 是 NOT NULL，空章节的表示是空串而不是 NULL。
    app.state.db.execute(
        "UPDATE chapters SET draft_content = NULL, content = '' WHERE chapter_id = ?",
        (chapter_id,),
    )
    response = client.post(
        "/api/selection/continue",
        json={"project_id": project_id, "chapter_id": chapter_id, "cursor_offset": 0},
    )
    assert response.status_code == 409
    assert "先写下开头" in response.json()["detail"]


def test_summarize_whole_chapter_passes_full_text(api, chapter):
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
        ("整章的全部正文", chapter_id),
    )
    response = client.post(
        "/api/selection/summarize",
        json={"project_id": project_id, "chapter_id": chapter_id},
    )
    _assert_accepted(response, "chapter_summarize")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["full_text"] == "整章的全部正文"
    # 整章时没有选区，selected_text 为空——节点据此选 full_text。
    assert payload["selected_text"] == ""


def test_summarize_selection_passes_only_that_span(api, chapter):
    client, app, recorder = api
    project_id, chapter_id = chapter
    app.state.db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
        ("前面这一段后面那一段", chapter_id),
    )
    response = client.post(
        "/api/selection/summarize",
        json={
            "project_id": project_id, "chapter_id": chapter_id,
            "selection_start": 0, "selection_end": 5,
        },
    )
    _assert_accepted(response, "chapter_summarize")
    payload = recorder.calls[-1]["intent_request"]["payload"]
    assert payload["selected_text"] == "前面这一段"
    # 选区总结不该顺带把整章塞进 payload。
    assert "full_text" not in payload


def test_summarize_rejects_half_given_range(api, chapter):
    """只给一半选区是「想总结选区但漏了一半」，静默按整章处理会给错东西。"""
    client, _, _ = api
    project_id, chapter_id = chapter
    response = client.post(
        "/api/selection/summarize",
        json={"project_id": project_id, "chapter_id": chapter_id, "selection_start": 2},
    )
    assert response.status_code == 422


def test_missing_chapter_returns_precise_404(api, chapter):
    client, _, _ = api
    project_id, _ = chapter
    response = client.post(
        "/api/chapters/missing/generate",
        json={"project_id": project_id},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "章节不存在：missing"


def test_cross_project_chapter_is_hidden_as_404(api, chapter):
    client, _, _ = api
    _, chapter_id = chapter
    other = client.post("/api/projects", json={"title": "其他项目"}).json()
    response = client.post(
        f"/api/chapters/{chapter_id}/review",
        json={"project_id": other["project_id"]},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("start", "end"),
    [(2, 2), (3, 2)],
)
def test_selection_rejects_empty_or_reverse_range(api, chapter, start, end):
    client, _, _ = api
    project_id, chapter_id = chapter
    response = client.post(
        "/api/selection/polish",
        json={
            "project_id": project_id,
            "chapter_id": chapter_id,
            "selection_start": start,
            "selection_end": end,
        },
    )
    assert response.status_code == 422


def test_selection_rejects_range_beyond_text(api, chapter):
    client, _, _ = api
    project_id, chapter_id = chapter
    client.put(f"/api/chapters/{chapter_id}", json={"content": "短文"})
    response = client.post(
        "/api/selection/rewrite",
        json={
            "project_id": project_id,
            "chapter_id": chapter_id,
            "selection_start": 0,
            "selection_end": 10,
        },
    )
    assert response.status_code == 409
    assert "超出正文长度" in response.json()["detail"]


def test_blueprint_update_validates_job_scope_and_persists_via_executor(api, chapter):
    client, app, recorder = api
    project_id, chapter_id = chapter
    accepted = client.post(
        f"/api/chapters/{chapter_id}/blueprint",
        json={"project_id": project_id},
    ).json()
    job_id = accepted["job"]["job_id"]
    app.state.job_store.transition(job_id, JobStatus.RUNNING)
    app.state.job_store.transition(job_id, JobStatus.PAUSED)
    blueprint = {
        "chapter_goal": "主角发现线索",
        "scene_list": [{"summary": "主角进入旧宅"}],
        "key_beats": ["发现墙上的名字"],
        "reader_pull": {
            "opening_hook": "门后传来三下敲击",
            "central_question": "敲门者是谁",
            "question_resolution": "escalated",
            "ending_hook": "失踪者的名字出现在墙上",
            "hook_type": "suspense",
            "expectation_curve": "从敲门声逐步升级到身份谜团",
        },
    }
    response = client.put(
        f"/api/chapters/{chapter_id}/blueprint",
        json={"project_id": project_id, "job_id": job_id, "blueprint": blueprint},
    )
    assert response.status_code == 200
    assert recorder.blueprints[job_id]["chapter_goal"] == "主角发现线索"


def test_unknown_fields_are_rejected(api, chapter):
    client, _, _ = api
    project_id, chapter_id = chapter
    response = client.post(
        f"/api/chapters/{chapter_id}/generate",
        json={"project_id": project_id, "typo": True},
    )
    assert response.status_code == 422


def test_generate_payload_carries_creative_params(api, chapter):
    """题材、视角、场景数、章末钩子进 payload（规格 29.2）。

    节点不查库：服务层不放，写手与规划就永远收不到，而设置页上的开关看起来是生效的。
    `hook_required` 在 SQLite 里是 0/1，必须转回布尔——渲染按 `is False` 判「不强制」，
    原样传 0 会让关掉的开关被当成「没设」。
    """
    client, _, recorder = api
    project_id, chapter_id = chapter
    client.put(f"/api/projects/{project_id}", json={
        "genre": "mystery", "pov_mode": "first", "hook_required": False,
        "scenes_per_chapter_min": 2, "scenes_per_chapter_max": 3,
    })

    payload = _generate_payload(client, recorder, project_id, chapter_id)

    assert payload["genre"] == "mystery"
    assert payload["pov_mode"] == "first"
    assert payload["hook_required"] is False
    assert (payload["scenes_per_chapter_min"], payload["scenes_per_chapter_max"]) == (2, 3)
