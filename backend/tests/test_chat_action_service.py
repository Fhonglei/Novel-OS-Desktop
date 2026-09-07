"""测试 ChatActionService：确认闸门与 10 类写操作。

规格依据：
- 第 4.3 节：10 类可触发操作全部需用户确认。
- 第 4.4 节：对话模式不得绕过 State Manager。
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from schemas.chapter_operations import SelectionOperation
from schemas.jobs import JobAcceptedResponse, JobStatus, JobType, JobView
from services.chat_action_service import MAX_INSTRUCTION_CHARS, ChatActionService
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume


@pytest.fixture
def db(tmp_path: Path) -> Database:
    """临时数据库。"""
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def state_mgr(db: Database) -> StateManager:
    """StateManager 实例。"""
    return StateManager(db)


@pytest.fixture
def project_id(db: Database) -> str:
    """测试项目 ID。"""
    return make_project(db, title="测试项目")


@pytest.fixture
def chapter_id(db: Database, project_id: str) -> str:
    """一个真实存在的章节。

    原先这一批用例全都写死 `"ch001"` —— 库里没有那一行。骨架实现不查库，
    所以假 id 一路畅通；接上真实通路后它会在下游报「章节不存在」，
    而那时看起来像是新代码的 bug。用真章节，让断言测的是真实通路。
    """
    volume_id = make_volume(db, project_id)
    return make_chapter(
        db, project_id, volume_id, number=1, content="她在驿站的火塘边坐下。" * 20
    )


@dataclass
class FakeChapterOps:
    """记录调用参数的章节操作替身。

    只记不做：真实 `ChapterOperationsService` 会起 job 并调工作流，那需要模型。
    本套用例要证明的是「参数翻译对不对、失败会不会被吞」，不是工作流本身。
    """

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    raises: Exception | None = None

    def _accept(self, name: str, payload: dict[str, Any]) -> JobAcceptedResponse:
        if self.raises is not None:
            raise self.raises
        self.calls.append((name, payload))
        #: 造真的 DTO 而不是替身对象：`job_id` 藏在 `job` 里一层
        #: （`JobAcceptedResponse.job.job_id`），用替身就测不出取错路径。
        now = "2026-08-29T00:00:00+00:00"
        return JobAcceptedResponse(
            job=JobView(
                job_id=f"job-{len(self.calls)}",
                project_id=str(payload.get("project_id") or ""),
                chapter_id=str(payload.get("chapter_id") or "") or None,
                job_type=JobType.CHAPTER_GENERATE,
                status=JobStatus.PENDING,
                thread_id=f"thread-{len(self.calls)}",
                created_at=now,
                updated_at=now,
            ),
            stream_url=f"/api/jobs/job-{len(self.calls)}/events",
        )

    def generate_chapter(self, chapter_id: str, request: Any) -> JobAcceptedResponse:
        return self._accept(
            "generate_chapter", {"chapter_id": chapter_id, **request.model_dump()}
        )

    def generate_blueprint(self, chapter_id: str, request: Any) -> JobAcceptedResponse:
        return self._accept(
            "generate_blueprint", {"chapter_id": chapter_id, **request.model_dump()}
        )

    def review_chapter(self, chapter_id: str, request: Any) -> JobAcceptedResponse:
        return self._accept(
            "review_chapter", {"chapter_id": chapter_id, **request.model_dump()}
        )

    def operate_selection(
        self, operation: SelectionOperation, request: Any
    ) -> JobAcceptedResponse:
        return self._accept(
            f"selection_{operation.value}", request.model_dump()
        )


@dataclass
class FakePostcommit:
    """提交后处理替身。`result` 为 None 表示「这一章没有这类待执行任务」。"""

    result: Any = None
    calls: list[dict[str, str]] = field(default_factory=list)

    def run_task_of_type(self, *, chapter_id: str, task_type: str) -> Any:
        self.calls.append({"chapter_id": chapter_id, "task_type": task_type})
        return self.result


@pytest.fixture
def chapter_ops() -> FakeChapterOps:
    return FakeChapterOps()


@pytest.fixture
def postcommit() -> FakePostcommit:
    return FakePostcommit()


@pytest.fixture
def action_service(
    db: Database,
    state_mgr: StateManager,
    chapter_ops: FakeChapterOps,
    postcommit: FakePostcommit,
) -> ChatActionService:
    """ChatActionService 实例，两个下游都注入替身。"""
    return ChatActionService(
        db, state_mgr, chapter_operations=chapter_ops, postcommit=postcommit
    )


@pytest.fixture
def bare_service(db: Database, state_mgr: StateManager) -> ChatActionService:
    """两个下游都不注入。用来验证「缺依赖时如实报错」。"""
    return ChatActionService(db, state_mgr)


def _confirmed(
    state_mgr: StateManager, project_id: str, action_type: str, payload: dict[str, Any]
) -> str:
    """建一条已确认的单据，返回 request_id。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type=action_type,
        summary=f"测试 {action_type}",
        payload=payload,
    )
    state_mgr.confirm_action_request(request_id)
    return request_id


def _status(state_mgr: StateManager, request_id: str) -> str:
    return str(
        state_mgr._db.query_scalar(
            "SELECT status FROM chat_action_requests WHERE request_id = ?",
            (request_id,),
        )
    )


# ============================================================================
# 确认闸门流程测试
# ============================================================================


def test_action_request_lifecycle_confirmed(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """完整的确认流程：创建 -> 确认 -> 执行。"""
    # 1. 创建 action_request
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「张三」的设定提案",
        payload={"asset_type": "character", "name": "张三"},
    )

    # 2. 检查初始状态
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "pending"

    # 3. 用户确认
    state_mgr.confirm_action_request(request_id)
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "confirmed"

    # 4. 执行操作
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    # 5. 检查执行后状态
    row = state_mgr._db.query_one(
        "SELECT status, executed_at FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "executed"
    assert row["executed_at"] is not None


def test_action_request_lifecycle_rejected(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """拒绝流程：创建 -> 拒绝 -> 执行失败。"""
    # 1. 创建 action_request
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="保存剧情方案 A",
        payload={"content": "方案 A 内容"},
    )

    # 2. 用户拒绝
    state_mgr.reject_action_request(request_id, reason="用户不认可这个方案")

    # 3. 尝试执行应该失败
    with pytest.raises(CanonWriteError, match="已被拒绝"):
        action_service.execute_action(request_id)

    # 4. 检查状态仍为 rejected
    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"


def test_execute_action_pending_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """未确认时执行应失败。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「李四」的设定提案",
        payload={"asset_type": "character", "name": "李四"},
    )

    # 直接执行，应报错
    with pytest.raises(CanonWriteError, match="尚未确认"):
        action_service.execute_action(request_id)


def test_execute_action_already_executed_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """已执行过的请求不可重复执行。"""
    # 1. 创建并确认
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="打开 Canon 变更确认界面",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    # 2. 第一次执行成功
    result = action_service.execute_action(request_id)
    assert result["success"] is True

    # 3. 第二次执行应失败
    with pytest.raises(CanonWriteError, match="已执行过"):
        action_service.execute_action(request_id)


def test_execute_action_nonexistent_fails(action_service: ChatActionService) -> None:
    """不存在的请求 id 应失败。"""
    with pytest.raises(CanonWriteError, match="不存在"):
        action_service.execute_action("nonexistent_id")


# ============================================================================
# 10 类操作的骨架测试（W7 只测闸门，不测实际写库）
# ============================================================================


def test_execute_create_plan_proposal(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_plan_proposal 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="保存剧情方案为 Plan",
        payload={"content": "下一章的剧情安排"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "Plan 提案" in result["result_note"]


def test_execute_create_candidate_proposal(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 create_candidate_proposal 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「王五」的设定提案",
        payload={
            "asset_type": "character",
            "name": "王五",
            "payload": {"description": "主角的朋友"},
            "tags": ["主要角色"],
        },
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "Candidate 提案" in result["result_note"]


def test_execute_create_chapter_goal_draft(
    db: Database,
    state_mgr: StateManager,
    action_service: ChatActionService,
    project_id: str,
    chapter_id: str,
) -> None:
    """章节目标真的落进 chapter_goal_items，不是只回一句成功。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "create_chapter_goal_draft",
        {"chapter_id": chapter_id, "goal_text": "展示主角的日常生活"},
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert result["result_ref"]
    row = db.query_one(
        "SELECT text FROM chapter_goal_items WHERE item_id = ?", (result["result_ref"],)
    )
    assert row is not None, "目标没有落库——骨架实现就是这样『成功』的"
    assert row["text"] == "展示主角的日常生活"


def test_execute_create_chapter_goal_draft_rejects_empty(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str,
    chapter_id: str,
) -> None:
    """空目标不写库，且失败信息说清缺什么。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "create_chapter_goal_draft",
        {"chapter_id": chapter_id, "goal_text": "   "},
    )
    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "空" in result["result_note"]


def test_execute_create_blueprint_draft(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """Blueprint 草案发起真实生成任务，用户那段话进 instruction。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "create_blueprint_draft",
        {"chapter_id": chapter_id, "blueprint_content": "开场 -> 日常 -> 转折"},
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert result["result_ref"] == "job-1"
    name, payload = chapter_ops.calls[0]
    assert name == "generate_blueprint"
    assert payload["chapter_id"] == chapter_id
    assert payload["project_id"] == project_id
    assert payload["instruction"] == "开场 -> 日常 -> 转折"


def test_execute_start_chapter_creation(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """创作触发的是章节生成任务，goal 作为 instruction 传下去。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "start_chapter_creation",
        {"chapter_id": chapter_id, "goal": "展示主角的日常生活"},
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    name, payload = chapter_ops.calls[0]
    assert name == "generate_chapter"
    assert payload["instruction"] == "展示主角的日常生活"
    #: 结果落草稿而不是直接成为正文（最高原则 13），文案要说到这件事。
    assert "草稿" in result["result_note"]


def test_execute_start_review_workflow(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """审校发起真实任务；scope 缺省交给 DTO 默认值。"""
    request_id = _confirmed(
        state_mgr, project_id, "start_review_workflow", {"chapter_id": chapter_id}
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    name, payload = chapter_ops.calls[0]
    assert name == "review_chapter"
    assert payload["scope"] == "full"


def test_execute_start_review_workflow_honours_scope(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """payload 里给了 scope 就照给的走。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "start_review_workflow",
        {"chapter_id": chapter_id, "scope": "quick"},
    )
    action_service.execute_action(request_id)
    assert chapter_ops.calls[0][1]["scope"] == "quick"


@pytest.mark.parametrize(
    ("action_type", "expected_call", "label"),
    [
        ("start_polish_workflow", "selection_polish", "润色"),
        ("start_rewrite_workflow", "selection_rewrite", "重写"),
    ],
)
def test_execute_selection_workflow_translates_span_field_names(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
    action_type: str,
    expected_call: str,
    label: str,
) -> None:
    """卡片的 span_start/span_end 要翻译成 DTO 的 selection_start/selection_end。

    两边字段名不同。直接展开 payload 会被 `extra="forbid"` 拒掉，
    而那个报错看起来像「参数非法」而不是「字段名对不上」。
    """
    request_id = _confirmed(
        state_mgr,
        project_id,
        action_type,
        {
            "chapter_id": chapter_id,
            "span_start": 10,
            "span_end": 30,
            "instruction": "节奏再快一些",
        },
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True, result["result_note"]
    name, payload = chapter_ops.calls[0]
    assert name == expected_call
    assert payload["selection_start"] == 10
    assert payload["selection_end"] == 30
    assert payload["instruction"] == "节奏再快一些"
    assert label in result["result_note"]


def test_execute_selection_workflow_without_span_fails_clearly(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """缺选区偏移不调下游，且失败信息告诉用户要重新选中。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "start_polish_workflow",
        {"chapter_id": chapter_id, "instruction": "改一改"},
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "选中" in result["result_note"]
    assert chapter_ops.calls == [], "参数不全就不该把任务发下去"


def test_execute_extract_memory_patch(
    state_mgr: StateManager,
    action_service: ChatActionService,
    postcommit: FakePostcommit,
    project_id: str,
    chapter_id: str,
) -> None:
    """事实变更提取跑的是这一章的 memory_patch 那一项，不是全部十项。"""
    postcommit.result = _FakeRunResult(task_id="task-1", status="completed")
    request_id = _confirmed(
        state_mgr, project_id, "extract_memory_patch", {"chapter_id": chapter_id}
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert result["result_ref"] == "task-1"
    assert postcommit.calls == [
        {"chapter_id": chapter_id, "task_type": "memory_patch"}
    ]
    #: 提取结果是候选，文案必须说清它不会自动进正式设定（原则 12、13）。
    assert "候选" in result["result_note"]


def test_execute_extract_memory_patch_without_task_is_honest(
    state_mgr: StateManager,
    action_service: ChatActionService,
    postcommit: FakePostcommit,
    project_id: str,
    chapter_id: str,
) -> None:
    """没有待执行任务时如实报错，不报「触发成功」。

    这是骨架实现最坏的一种表现：它对任何输入都回「提取触发成功」，
    用户以为事实变更已经在等他确认了。
    """
    postcommit.result = None
    request_id = _confirmed(
        state_mgr, project_id, "extract_memory_patch", {"chapter_id": chapter_id}
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "提交" in result["result_note"]


def test_execute_extract_memory_patch_surfaces_task_failure(
    state_mgr: StateManager,
    action_service: ChatActionService,
    postcommit: FakePostcommit,
    project_id: str,
    chapter_id: str,
) -> None:
    """底层任务失败要浮出来，不能被算成成功。"""
    postcommit.result = _FakeRunResult(
        task_id="task-2", status="failed", error="提取器未配置"
    )
    request_id = _confirmed(
        state_mgr, project_id, "extract_memory_patch", {"chapter_id": chapter_id}
    )

    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "提取器未配置" in result["result_note"]


@dataclass
class _FakeRunResult:
    """`PostcommitRunResult` 的最小替身：只用到这三个字段。"""

    task_id: str
    status: str
    error: str | None = None


# ============================================================================
# 缺依赖、缺参数、可重试
# ============================================================================


@pytest.mark.parametrize(
    ("action_type", "payload"),
    [
        ("create_blueprint_draft", {"blueprint_content": "x"}),
        ("start_chapter_creation", {"goal": "x"}),
        ("start_review_workflow", {}),
        ("start_polish_workflow", {"span_start": 1, "span_end": 2}),
        ("start_rewrite_workflow", {"span_start": 1, "span_end": 2}),
        ("extract_memory_patch", {}),
        ("create_chapter_goal_draft", {"goal_text": "x"}),
    ],
)
def test_missing_chapter_id_fails_with_actionable_message(
    state_mgr: StateManager,
    action_service: ChatActionService,
    project_id: str,
    action_type: str,
    payload: dict[str, Any],
) -> None:
    """缺 chapter_id 时报「是哪一章」，不是把空串传给下游。"""
    request_id = _confirmed(state_mgr, project_id, action_type, payload)
    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "哪一章" in result["result_note"]


def test_missing_chapter_operations_reports_honestly(
    state_mgr: StateManager,
    bare_service: ChatActionService,
    project_id: str,
    chapter_id: str,
) -> None:
    """下游服务没注入时如实报错，不降级、不假装成功（规格 18.5）。"""
    request_id = _confirmed(
        state_mgr, project_id, "start_review_workflow", {"chapter_id": chapter_id}
    )
    result = bare_service.execute_action(request_id)
    assert result["success"] is False
    assert "未就绪" in result["result_note"]


def test_overlong_instruction_is_rejected_not_truncated(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """超长要求当场拒绝。截断会悄悄改掉用户交代的约束。"""
    request_id = _confirmed(
        state_mgr,
        project_id,
        "start_chapter_creation",
        {"chapter_id": chapter_id, "goal": "改" * (MAX_INSTRUCTION_CHARS + 1)},
    )
    result = action_service.execute_action(request_id)
    assert result["success"] is False
    assert "太长" in result["result_note"]
    assert chapter_ops.calls == []


def test_instruction_limit_matches_dto() -> None:
    """本模块的上限常量必须与 DTO 的 max_length 一致。

    抄了一份数字就得有东西钉住它。不一致的后果是本层放过一条 DTO 会拒的要求，
    然后 pydantic 抛一个面向开发者的英文校验错。
    """
    from schemas.chapter_operations import GenerateChapterRequest

    limit = GenerateChapterRequest.model_fields["instruction"].metadata
    max_lengths = [
        getattr(item, "max_length") for item in limit if hasattr(item, "max_length")
    ]
    assert max_lengths == [MAX_INSTRUCTION_CHARS]


def test_failed_execution_stays_retryable(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """执行失败后状态留在 confirmed，修好原因可以再点一次。

    原先失败会标成 executed —— 那是终态，于是一次失败把这条批准永久烧掉：
    用户再点得到「已执行过，不可重复执行」，而那件事一次都没成。
    """
    chapter_ops.raises = RuntimeError("上游超时")
    request_id = _confirmed(
        state_mgr, project_id, "start_review_workflow", {"chapter_id": chapter_id}
    )

    first = action_service.execute_action(request_id)
    assert first["success"] is False
    assert first["retryable"] is True
    assert _status(state_mgr, request_id) == "confirmed"

    # 修好原因后重试，同一条单据这次成功。
    chapter_ops.raises = None
    second = action_service.execute_action(request_id)
    assert second["success"] is True
    assert _status(state_mgr, request_id) == "executed"


def test_failure_note_is_recorded(
    state_mgr: StateManager,
    action_service: ChatActionService,
    chapter_ops: FakeChapterOps,
    project_id: str,
    chapter_id: str,
) -> None:
    """失败原因要落在单据上，不能只进日志。"""
    chapter_ops.raises = RuntimeError("上游超时")
    request_id = _confirmed(
        state_mgr, project_id, "start_review_workflow", {"chapter_id": chapter_id}
    )
    action_service.execute_action(request_id)

    note = state_mgr._db.query_scalar(
        "SELECT result_note FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert "上游超时" in str(note)


def test_record_failure_rejects_non_confirmed(
    state_mgr: StateManager, project_id: str
) -> None:
    """只有 confirmed 才能记失败。别的状态说明调用方搞错了阶段。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="测试",
        payload={"content": "x"},
    )
    with pytest.raises(CanonWriteError, match="不是待执行状态"):
        state_mgr.record_action_request_failure(request_id, result_note="失败")


def test_execute_open_canon_confirm_ui(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """测试 open_canon_confirm_ui 操作。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="打开第 1 章的 Canon 变更确认界面",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)

    result = action_service.execute_action(request_id)
    assert result["success"] is True
    assert "确认界面" in result["result_note"]
    assert result["result_ref"] == "ch001"


# ============================================================================
# 边界测试
# ============================================================================


def test_unknown_action_type_fails(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """未知的 action_type 应在插入时就被数据库拒绝。"""
    # 数据库外键约束会拒绝未知 action_type
    with pytest.raises(Exception):  # SQLite IntegrityError
        state_mgr._db.execute(
            """
            INSERT INTO chat_action_requests
                (request_id, project_id, action_type, status, payload, summary, created_at)
            VALUES (?, ?, ?, 'pending', '{}', '测试', datetime('now'))
            """,
            ("test_req", project_id, "unknown_action"),
        )


def test_confirm_twice_is_idempotent(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """重复确认同一个请求应该是幂等的（当前实现会报错，测试预期行为）。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="测试重复确认",
        payload={"asset_type": "character", "name": "测试"},
    )

    # 第一次确认
    state_mgr.confirm_action_request(request_id)

    # 第二次确认应失败（当前状态已是 confirmed）
    with pytest.raises(CanonWriteError, match="无法确认"):
        state_mgr.confirm_action_request(request_id)


def test_reject_after_confirm(
    state_mgr: StateManager, project_id: str
) -> None:
    """确认后还可以拒绝（后悔）。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_plan_proposal",
        summary="测试确认后拒绝",
        payload={"content": "测试内容"},
    )

    # 先确认
    state_mgr.confirm_action_request(request_id)

    # 后悔，拒绝
    state_mgr.reject_action_request(request_id, reason="用户改主意了")

    row = state_mgr._db.query_one(
        "SELECT status FROM chat_action_requests WHERE request_id = ?",
        (request_id,),
    )
    assert row["status"] == "rejected"


def test_cannot_reject_after_executed(
    state_mgr: StateManager, action_service: ChatActionService, project_id: str
) -> None:
    """已执行的请求不可拒绝。"""
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="open_canon_confirm_ui",
        summary="测试执行后拒绝",
        payload={"chapter_id": "ch001"},
    )
    state_mgr.confirm_action_request(request_id)
    action_service.execute_action(request_id)

    # 尝试拒绝已执行的请求
    with pytest.raises(CanonWriteError, match="已被处理过"):
        state_mgr.reject_action_request(request_id, reason="想反悔")


# ============================================================================
# 批量 candidate 提案（工具循环的 propose_settings）
#
# ## 这一组为什么存在
#
# `propose_settings` 工具产出的卡带的是 `payload.items`（一个列表），而
# `_execute_create_candidate_proposal` 原先只认单条形状。批次落到那条路上时
# **不会报错**：`payload.get("asset_type")` 取不到值，于是造出一条名叫
# 「未命名提案」、类型 `term` 的资产，而用户卡面上写的是「确认导入 5 条设定」。
#
# 五条设定变成一条垃圾记录，界面显示操作成功。这正是本仓库反复出现的那种
# 「两端各自符合契约、中间没接上」的缺陷，而它是在 e2e 步骤里被发现的。
# ============================================================================


def _batch_item(name: str, asset_type: str = "character") -> dict[str, Any]:
    return {
        "asset_type": asset_type,
        "name": name,
        "content": f"{name} 的设定正文，长度足够被后续写作引用。",
        "rationale": "作者在上一轮说过这一点。",
    }


def _run_batch(
    state_mgr: StateManager,
    action_service: ChatActionService,
    project_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary=f"确认导入 {len(items)} 条设定",
        payload={"items": items},
    )
    state_mgr.confirm_action_request(request_id)
    return action_service.execute_action(request_id)


def test_batch_creates_every_item(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """批次里每条都要落成一条 candidate。

    断言库里的**条数**，不是「执行成功」——执行成功正是那个缺陷的表现。
    """
    items = [_batch_item(f"角色{i}") for i in range(5)]
    result = _run_batch(state_mgr, action_service, project_id, items)

    assert result["success"] is True
    rows = db.query_all(
        "SELECT name, asset_type, status FROM bible_assets WHERE project_id = ?",
        (project_id,),
    )
    names = sorted(row["name"] for row in rows)
    assert names == [f"角色{i}" for i in range(5)], (
        f"批次里 5 条设定只落了 {len(rows)} 条：{names}"
    )
    assert {row["status"] for row in rows} == {"candidate"}, (
        "批量提案必须落 candidate，不能直接进 canon（最高原则 13、17）"
    )


def test_batch_preserves_asset_types(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """每条的类型要各自保留。

    落到单条那条路上时全部会变成 `term` —— 而类型错了，这条设定在设定库里
    就出现在错误的分类下，用户找不到它。
    """
    items = [
        _batch_item("林越", "character"),
        _batch_item("觉醒纪元", "world_rule"),
        _batch_item("不滥杀", "redline"),
    ]
    _run_batch(state_mgr, action_service, project_id, items)

    rows = db.query_all(
        "SELECT name, asset_type FROM bible_assets WHERE project_id = ?",
        (project_id,),
    )
    by_name = {row["name"]: row["asset_type"] for row in rows}
    assert by_name == {
        "林越": "character", "觉醒纪元": "world_rule", "不滥杀": "redline",
    }


def test_batch_keeps_rationale_out_of_summary(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """依据不得进 summary。

    `summary` 会进 ContextPacket 喂给写作 Agent。把「作者说过这一点」混进去，
    模型会把它当成设定内容的一部分写进正文。
    """
    _run_batch(state_mgr, action_service, project_id, [_batch_item("林越")])

    row = db.query_one(
        "SELECT summary, payload FROM bible_assets WHERE project_id = ? AND name = ?",
        (project_id, "林越"),
    )
    assert "作者在上一轮说过" not in (row["summary"] or ""), (
        "依据混进了 summary，它会随上下文包进入写作提示词"
    )
    # 但依据本身要留着 —— 用户在设定库里审批时仍然需要它。
    assert "作者在上一轮说过" in str(row["payload"])


def test_batch_partial_failure_keeps_the_good_ones(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """一条坏的不该让整批丢掉。

    整批回滚的代价：二十条里有一条类型不合法，用户点了确认，什么都没发生，
    而他不知道是哪一条的问题。逐条落之后他可以只补那两条。

    对 candidate 层这是安全的：它们不影响后续生成（规格 10.1）。
    """
    items = [
        _batch_item("好的那条"),
        {"asset_type": "character", "name": "", "content": "缺名字", "rationale": "x"},
        _batch_item("另一条好的"),
    ]
    result = _run_batch(state_mgr, action_service, project_id, items)

    assert result["success"] is True
    names = sorted(
        row["name"] for row in db.query_all(
            "SELECT name FROM bible_assets WHERE project_id = ?", (project_id,)
        )
    )
    assert names == ["另一条好的", "好的那条"]
    # 失败的那条要在回执里说清楚，否则用户不知道少了什么。
    assert "失败" in str(result.get("result_note") or ""), (
        f"部分失败没有出现在回执里：{result.get('result_note')!r}"
    )


def test_batch_with_no_valid_item_fails_loudly(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """一条都落不下时必须报失败，且这条批准要能重试。

    静默「成功」会让用户以为设定存好了 —— 而那正是这一组要防的形状。

    ## 为什么断言的是返回值而不是抛异常

    `execute_action` 刻意把执行异常兜成 `success=False` + `retryable=True`，
    状态留在 `confirmed` 而不转终态 `executed` —— 那是它既有的设计：一次失败
    不该把这条批准永久烧掉（见该方法里的注释）。批量分支必须落在这套语义里，
    而不是让异常穿透出去。
    """
    items = [{"asset_type": "", "name": "", "content": "", "rationale": ""}]
    result = _run_batch(state_mgr, action_service, project_id, items)

    assert result["success"] is False
    assert "一条都没能创建" in str(result.get("result_note") or "")
    assert result.get("retryable") is True, (
        "这条批准必须还能再点：一次失败烧掉批准会让用户无法重试"
    )
    # 什么都不该落库。
    assert db.query_all(
        "SELECT name FROM bible_assets WHERE project_id = ?", (project_id,)
    ) == []


def test_single_item_payload_still_works(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """单条形状不能被批次分支破坏。

    历史卡片与「整理为设定」那条路发的都是单条载荷。加批次支持时把它弄坏，
    表现是那几张卡确认后落不下东西。
    """
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="创建角色「单条」的设定提案",
        payload={"asset_type": "character", "name": "单条"},
    )
    state_mgr.confirm_action_request(request_id)
    result = action_service.execute_action(request_id)

    assert result["success"] is True
    row = db.query_one(
        "SELECT name, status FROM bible_assets WHERE project_id = ? AND name = ?",
        (project_id, "单条"),
    )
    assert row is not None and row["status"] == "candidate"


def test_empty_items_list_falls_back_to_single(
    db: Database, state_mgr: StateManager, action_service: ChatActionService,
    project_id: str,
) -> None:
    """`items` 是空列表时走单条路径，不是「批次里零条」。

    空列表在契约层已经被拦住（`ProposeSettingsArgs` 要求至少 1 条），
    这里守的是「万一有一张旧卡带着空 items」时不要抛「一条都没能创建」——
    那个错误文案会让人以为批次逻辑坏了，而真实情况是这张卡本来就是单条的。
    """
    request_id = state_mgr.create_action_request(
        project_id=project_id,
        action_type="create_candidate_proposal",
        summary="旧卡",
        payload={"items": [], "asset_type": "character", "name": "回落单条"},
    )
    state_mgr.confirm_action_request(request_id)
    result = action_service.execute_action(request_id)

    assert result["success"] is True
    assert db.query_one(
        "SELECT name FROM bible_assets WHERE project_id = ? AND name = ?",
        (project_id, "回落单条"),
    ) is not None
