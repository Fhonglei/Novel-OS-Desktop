"""W23 任务 1、2：ChapterWorkflowState 与规划主干 8 节点。

规格依据：8.1（十七步主干前 9 步）、9.1（网关）、9.2（检查点与续跑）、9.6。

测试库一律用 tmp_path 临时库，不触碰运行库。
"""

from __future__ import annotations

import pytest

from database.migrations.runner import init_database
from schemas.workflow import (
    WORKFLOW_STATE_CONTRACT_VERSION,
    ChapterWorkflowState,
    GateDecision,
    empty_usage,
)
from services.job_execution import CancellationRegistry, JobCancellationRequested
from workflows.graph import WorkflowDependencies, build_chapter_workflow_graph
from workflows.ports import (
    GateRejectedError,
    NotWiredConstraintKeeper,
    NotWiredForeshadowTracker,
    NotWiredOutlineDirector,
    NotWiredPacingController,
    NotWiredPlanningCrew,
    WorkflowDependencyNotWiredError,
)

# ============================================================================
# Fake 依赖：满足端口形状，返回可预测数据，不查库不调网络
# ============================================================================


class FakeContextBuilder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def build(self, *, project_id, chapter_id, job_id):
        self.calls.append(
            {"project_id": project_id, "chapter_id": chapter_id, "job_id": job_id}
        )
        return {
            "packet_id": "pkt_fake_1",
            "total_tokens": 1234,
            "truncated_sources": ["recent_chapters"],
        }


class FakeOutlineDirector:
    def update_outline(self, *, context, job_id, node_name):
        return {"updated": True, "summary": "把第 12 章的冲突提前到第 11 章"}


class FakePlanningCrew:
    def plan_chapter(self, *, context, job_id, node_name):
        return {
            "scene_list": [{"scene_id": 1, "summary": "开场"}],
            "key_beats": ["主角发现线索"],
            "chapter_goal": "推进主线并埋下伏笔",
            "reader_pull": {
                "opening_hook": "测试开场钩子",
                "central_question": "测试中心问题",
                "question_resolution": "ongoing",
                "ending_hook": "测试结尾钩子",
                "hook_type": "suspense",
                "expectation_curve": "紧张上升",
            },
        }


class FakePacingController:
    def plan_pacing(self, *, context, job_id, node_name):
        return {
            "tension_curve": [0.2, 0.5, 0.9],
            "hook": "章末反转",
            "hook_assessment": {
                "strength": "strong",
                "same_type_streak": 1,
            },
        }


class FakeForeshadowTracker:
    def plan_foreshadow(self, *, context, job_id, node_name):
        return {"plant": ["信封"], "payoff": []}


class FakeConstraintKeeper:
    def __init__(self, items: list[dict]) -> None:
        self._items = items
        self.calls: list[str] = []

    def collect(self, *, context, job_id, node_name):
        self.calls.append(node_name)
        return self._items


class FakeProseWriter:
    def write(self, *, context, job_id, node_name):
        return "测试正文。"


class FakeReviewer:
    def review(self, *, context, job_id, node_name):
        return []


class FakeChecker:
    def check(self, *, context, job_id, node_name):
        return []


class FakeAiStyleDetector:
    def detect(self, *, prose_draft, job_id, node_name):
        return {"rule_hits": []}


class FakeDraftRevisor:
    def revise(self, *, context, job_id, node_name):
        return {"edits": []}


def make_deps(*, cancellation: CancellationRegistry | None = None, **overrides):
    """构造一套全 Fake 的依赖，可按需覆盖单个端口。"""
    deps = {
        "context_builder": FakeContextBuilder(),
        "outline_director": FakeOutlineDirector(),
        "planning_crew": FakePlanningCrew(),
        "pacing_controller": FakePacingController(),
        "foreshadow_tracker": FakeForeshadowTracker(),
        "character_keeper": FakeConstraintKeeper([{"kind": "character", "rule": "A"}]),
        "worldbuilding_keeper": FakeConstraintKeeper([{"kind": "world", "rule": "B"}]),
        "prose_writer": FakeProseWriter(),
        "reviewer_reader": FakeReviewer(),
        "reviewer_professional": FakeReviewer(),
        "reviewer_editor": FakeReviewer(),
        "continuity_checker": FakeChecker(),
        "redline_checker": FakeChecker(),
        "ai_style_detector": FakeAiStyleDetector(),
        "draft_revisor": FakeDraftRevisor(),
        "cancellation": cancellation or CancellationRegistry(),
    }
    deps.update(overrides)
    return WorkflowDependencies(**deps)


def initial_state(**overrides) -> dict:
    base = {
        "job_id": "job_w23",
        "project_id": "proj_w23",
        "thread_id": "thread_w23",
        "chapter_id": "chap_w23",
        "intent_request": {"mode": "generate", "target_words": 3000},
    }
    base.update(overrides)
    return base


# ============================================================================
# 任务 1：ChapterWorkflowState
# ============================================================================


class TestChapterWorkflowState:
    def test_minimal_construction_and_defaults(self):
        state = ChapterWorkflowState(
            job_id="j", project_id="p", thread_id="t"
        )
        assert state.chapter_id is None
        assert state.current_node is None
        assert state.completed_nodes == []
        assert state.revision_round == 0
        assert state.findings == []
        assert state.usage == empty_usage()
        assert state.contract_version == WORKFLOW_STATE_CONTRACT_VERSION

    def test_extra_fields_are_rejected(self):
        """拼错字段名必须当场失败，不能静默丢弃。"""
        with pytest.raises(Exception):
            ChapterWorkflowState(
                job_id="j", project_id="p", thread_id="t", typo_field=1
            )

    def test_findings_reducer_accumulates(self):
        from schemas.workflow import _merge_findings

        left = [{"id": 1}]
        right = [{"id": 2}]
        assert _merge_findings(left, right) == [{"id": 1}, {"id": 2}]
        assert _merge_findings(None, right) == [{"id": 2}]
        assert _merge_findings(left, None) == [{"id": 1}]

    def test_usage_reducer_accumulates_all_four_keys(self):
        from schemas.workflow import _merge_usage

        merged = _merge_usage(
            {"tokens_in": 10, "tokens_out": 5, "cached_tokens": 1, "cost": 0.5},
            {"tokens_in": 20, "tokens_out": 7, "cached_tokens": 2, "cost": 1.5},
        )
        assert merged == {
            "tokens_in": 30,
            "tokens_out": 12,
            "cached_tokens": 3,
            "cost": 2.0,
        }

    def test_usage_reducer_tolerates_missing_keys(self):
        from schemas.workflow import _merge_usage

        merged = _merge_usage({"tokens_in": 5}, {"cost": 0.25})
        assert merged["tokens_in"] == 5
        assert merged["cost"] == 0.25
        assert merged["tokens_out"] == 0
        assert merged["cached_tokens"] == 0

    def test_constraints_reducer_accumulates(self):
        from schemas.workflow import _merge_constraints

        assert _merge_constraints([{"a": 1}], [{"b": 2}]) == [{"a": 1}, {"b": 2}]

    def test_state_is_serializable(self):
        """state 必须能序列化——否则第一次写检查点就会失败（规格 9.6）。"""
        state = ChapterWorkflowState(**initial_state())
        dumped = state.model_dump(mode="json")
        assert dumped["job_id"] == "job_w23"
        restored = ChapterWorkflowState.model_validate(dumped)
        assert restored == state

    def test_no_resource_handles_in_state_fields(self):
        """state 不得声明 Database / Repository / Provider 类型的字段。"""
        forbidden = {
            "Database", "StateManager", "ChapterRepository",
            "BibleRepository", "ModelProvider", "SecretStore",
        }
        for name, field in ChapterWorkflowState.model_fields.items():
            annotation = str(field.annotation)
            for bad in forbidden:
                assert bad not in annotation, f"字段 {name} 引用了资源句柄 {bad}"


class TestGateDecision:
    def test_passed_gate_has_no_reason(self):
        gate = GateDecision(passed=True)
        assert gate.reason is None

    def test_rejected_gate_require_reason_returns_chinese(self):
        gate = GateDecision(passed=False, reason="蓝图缺少节奏计划")
        assert gate.require_reason() == "蓝图缺少节奏计划"

    def test_require_reason_on_passed_gate_is_programming_error(self):
        with pytest.raises(ValueError):
            GateDecision(passed=True).require_reason()

    def test_rejected_gate_without_reason_still_says_something(self):
        assert "未给出理由" in GateDecision(passed=False).require_reason()


# ============================================================================
# 任务 2：图装配与 8 节点
# ============================================================================


class TestGraphStructure:
    def test_graph_contains_complete_w26_nodes(self):
        graph = build_chapter_workflow_graph(make_deps())
        nodes = set(graph.get_graph().nodes) - {"__start__", "__end__"}
        assert nodes == {
            # 整章生成链（规格 8.1）。
            "confirm_intent", "build_context", "update_outline", "plan_chapter",
            "plan_pacing", "plan_foreshadow", "collect_constraints",
            "quality_gate_blueprint", "write_prose", "review_editorial",
            "check_continuity", "check_redline", "detect_ai_style",
            "aggregate_findings", "quality_gate_revision", "revise_draft",
            "apply_revision", "reset_review_cycle", "human_review_gate",
            "prepare_canon_proposals",
            # 选区 / 光标分支（规格 6：选区扩写、润色、重写是创作模式的入口）。
            # 检查节点另起名字而不是复用整章那两个：同名节点在一张图里只能有
            # 一个实例，复用会让整章链的边与选区链的边接到同一个节点上，
            # 于是选区改写跑完会流向 aggregate_findings 进而进入整章的审校循环。
            "confirm_selection_intent", "build_selection_context",
            "rewrite_selection", "continue_prose", "summarize_selection",
            "check_selection_redline", "check_selection_continuity",
            "persist_selection_patch",
        }

    def test_graph_has_revision_and_human_review_routes(self):
        graph = build_chapter_workflow_graph(make_deps())
        edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}
        assert ("quality_gate_revision", "revise_draft") in edges
        assert ("quality_gate_revision", "human_review_gate") in edges
        assert ("human_review_gate", "prepare_canon_proposals") in edges
        assert ("human_review_gate", "revise_draft") in edges

    def test_selection_branch_is_isolated_from_chapter_chain(self):
        """选区分支不能流进整章的审校循环。

        这是这条分支最容易出的错：如果选区改写之后接的是整章那个
        `check_redline` / `check_continuity`，它跑完会沿着已有的边流向
        `aggregate_findings` → `quality_gate_revision` → 修订循环，
        于是「润色一句话」变成跑一遍整章审校与自动修订。

        所以选区分支用自己的检查节点，且终点必须是 END。
        """
        graph = build_chapter_workflow_graph(make_deps())
        edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}

        # 选区的检查只流向补丁落库，不流向整章的汇总。
        assert ("check_selection_redline", "persist_selection_patch") in edges
        assert ("check_selection_continuity", "persist_selection_patch") in edges
        assert ("check_selection_redline", "aggregate_findings") not in edges
        assert ("check_selection_continuity", "aggregate_findings") not in edges

        # 两条终点边。
        assert ("persist_selection_patch", "__end__") in edges
        assert ("summarize_selection", "__end__") in edges

        # 改写与续写都要过两个检查（规格 7.3：红线是 blocker 级）。
        for producer in ("rewrite_selection", "continue_prose"):
            assert (producer, "check_selection_redline") in edges
            assert (producer, "check_selection_continuity") in edges

        # 总结不过检查：它不产生新正文，没有可检查的对象。
        assert ("summarize_selection", "check_selection_redline") not in edges

    def test_entry_point_is_unconditional(self):
        """入口必须是无条件边，分流放在 confirm_intent 之后（回归锁）。

        用 `set_conditional_entry_point` 做分流会坏掉 `update_state`：
        LangGraph 求值 `__start__` 上的分支路由时，要先把**增量更新字典**强制转成
        `ChapterWorkflowState`（vendor `graph/state.py::_coerce_state`），
        而增量字典里没有 job_id / project_id / thread_id 三个必填字段，
        直接 ValidationError。

        实测后果：候选切换端点与 Blueprint 修改端点双双回 500
        （两者都走 update_state）。这条锁住入口形状，避免「顺手改整齐」时
        把分流挪回入口。
        """
        graph = build_chapter_workflow_graph(make_deps())
        edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}
        # __start__ 只有一条出边，且直达 confirm_intent。
        from_start = {target for source, target in edges if source == "__start__"}
        assert from_start == {"confirm_intent"}, (
            f"入口应无条件进 confirm_intent，实际有 {from_start}"
        )

    def test_entry_routes_by_operation(self):
        """入口按 operation 分流，两条链的第一个节点不同。"""
        from workflows.graph import SELECTION_OPERATIONS, _entry_route
        from schemas.workflow import ChapterWorkflowState

        def route(operation: str) -> str:
            return _entry_route(ChapterWorkflowState(
                job_id="j1", project_id="p1", thread_id="t1",
                intent_request={"operation": operation},
            ))

        assert route("chapter_generate") == "chapter"
        assert route("") == "chapter"
        for operation in SELECTION_OPERATIONS:
            assert route(operation) == "selection", f"{operation} 应走选区分支"

    def test_selection_route_splits_three_ways(self):
        from workflows.graph import _selection_route
        from schemas.workflow import ChapterWorkflowState

        def route(operation: str) -> str:
            return _selection_route(ChapterWorkflowState(
                job_id="j1", project_id="p1", thread_id="t1",
                selection_operation=operation,
            ))

        assert route("chapter_summarize") == "summarize"
        assert route("chapter_continue") == "continue"
        for operation in ("selection_polish", "selection_rewrite", "selection_expand"):
            assert route(operation) == "rewrite"


class TestHappyPath:
    def test_production_graph_reaches_human_review(self):
        deps = make_deps()
        graph = build_chapter_workflow_graph(deps)
        result = graph.invoke(initial_state())
        assert result["__interrupt__"]
        assert result["prose_draft"] == "测试正文。"
        assert result["current_node"] == "quality_gate_revision"
        assert result["intent_gate"].passed is True
        assert result["blueprint_gate"].passed is True


    def test_build_context_receives_ids_from_state(self):
        builder = FakeContextBuilder()
        graph = build_chapter_workflow_graph(make_deps(context_builder=builder))
        graph.invoke(initial_state())

        assert builder.calls == [
            {
                "project_id": "proj_w23",
                "chapter_id": "chap_w23",
                "job_id": "job_w23",
            }
        ]

    def test_collect_constraints_calls_both_keepers(self):
        character = FakeConstraintKeeper([{"kind": "character"}])
        world = FakeConstraintKeeper([{"kind": "world"}])
        graph = build_chapter_workflow_graph(
            make_deps(character_keeper=character, worldbuilding_keeper=world)
        )

        final = graph.invoke(initial_state())

        assert character.calls == ["collect_constraints.character"]
        assert world.calls == ["collect_constraints.worldbuilding"]
        assert final["character_constraints"] == [{"kind": "character"}]
        assert final["worldbuilding_constraints"] == [{"kind": "world"}]


class TestGates:
    def test_blueprint_gate_accepts_optional_null_hook_assessment(self):
        class OptionalHookPacing(FakePacingController):
            def plan_pacing(self, **kwargs):
                return {**super().plan_pacing(**kwargs), "hook_assessment": None}

        graph = build_chapter_workflow_graph(make_deps(pacing_controller=OptionalHookPacing()))
        result = graph.invoke(initial_state())
        assert result["blueprint_gate"].passed is True
        assert result["__interrupt__"]

    def test_confirm_intent_rejects_empty_request_with_chinese_reason(self):
        graph = build_chapter_workflow_graph(make_deps())

        with pytest.raises(GateRejectedError) as excinfo:
            graph.invoke(initial_state(intent_request={}))

        assert excinfo.value.node_name == "confirm_intent"
        assert "意图" in excinfo.value.reason

    def test_blueprint_gate_rejects_when_pacing_missing(self):
        class NoPacing:
            def plan_pacing(self, *, context, job_id, node_name):
                return {}

        graph = build_chapter_workflow_graph(make_deps(pacing_controller=NoPacing()))

        with pytest.raises(GateRejectedError) as excinfo:
            graph.invoke(initial_state())

        assert excinfo.value.node_name == "quality_gate_blueprint"
        assert "节奏计划" in excinfo.value.reason

    def test_blueprint_gate_lists_every_missing_field(self):
        class Empty:
            def plan_chapter(self, *, context, job_id, node_name):
                return {}

            def plan_pacing(self, *, context, job_id, node_name):
                return {}

            def plan_foreshadow(self, *, context, job_id, node_name):
                return {}

        empty = Empty()
        graph = build_chapter_workflow_graph(
            make_deps(
                planning_crew=empty,
                pacing_controller=empty,
                foreshadow_tracker=empty,
                character_keeper=FakeConstraintKeeper([]),
                worldbuilding_keeper=FakeConstraintKeeper([]),
            )
        )

        with pytest.raises(GateRejectedError) as excinfo:
            graph.invoke(initial_state())

        reason = excinfo.value.reason
        for expected in ("章节蓝图", "节奏计划", "伏笔计划", "角色或世界观约束"):
            assert expected in reason

    def test_gate_rejection_is_not_silent_pass(self):
        """网关拒绝必须抛异常中断图，不能让后续节点继续跑。"""
        builder = FakeContextBuilder()
        graph = build_chapter_workflow_graph(make_deps(context_builder=builder))

        with pytest.raises(GateRejectedError):
            graph.invoke(initial_state(intent_request={}))

        # confirm_intent 就拒了，build_context 不该被调用
        assert builder.calls == []


class TestCancellation:
    def test_cancel_stops_at_next_node_boundary(self):
        registry = CancellationRegistry()
        builder = FakeContextBuilder()
        graph = build_chapter_workflow_graph(
            make_deps(cancellation=registry, context_builder=builder)
        )

        registry.request("job_w23", reason="用户取消")

        with pytest.raises(JobCancellationRequested):
            graph.invoke(initial_state())

        # build_context 在入口 check，取消后不执行组装
        assert builder.calls == []

    def test_cancel_midway_stops_later_nodes(self):
        registry = CancellationRegistry()

        class CancellingOutline:
            def update_outline(self, *, context, job_id, node_name):
                registry.request(job_id, reason="跑到一半取消")
                return {"updated": False, "summary": None}

        crew = FakePlanningCrew()
        calls: list[str] = []

        class TrackingCrew:
            def plan_chapter(self, *, context, job_id, node_name):
                calls.append(node_name)
                return crew.plan_chapter(
                    context=context, job_id=job_id, node_name=node_name
                )

        graph = build_chapter_workflow_graph(
            make_deps(
                cancellation=registry,
                outline_director=CancellingOutline(),
                planning_crew=TrackingCrew(),
            )
        )

        with pytest.raises(JobCancellationRequested):
            graph.invoke(initial_state())

        assert calls == [], "取消后 plan_chapter 不应执行"

    def test_no_cancellation_lets_graph_finish(self):
        registry = CancellationRegistry()
        graph = build_chapter_workflow_graph(make_deps(cancellation=registry))
        final = graph.invoke(initial_state())
        assert len(final["completed_nodes"]) >= 8


class TestNotWiredPlaceholders:
    """未接线依赖必须抛中文异常，不得静默返回空结果（规格 16）。"""

    @pytest.mark.parametrize(
        "override",
        [
            {"outline_director": NotWiredOutlineDirector()},
            {"planning_crew": NotWiredPlanningCrew()},
            {"pacing_controller": NotWiredPacingController()},
            {"foreshadow_tracker": NotWiredForeshadowTracker()},
            {"character_keeper": NotWiredConstraintKeeper("character_keeper")},
            {"worldbuilding_keeper": NotWiredConstraintKeeper("worldbuilding_keeper")},
        ],
    )
    def test_each_placeholder_raises_instead_of_returning_empty(self, override):
        graph = build_chapter_workflow_graph(make_deps(**override))

        with pytest.raises(WorkflowDependencyNotWiredError) as excinfo:
            graph.invoke(initial_state())

        message = str(excinfo.value)
        assert "尚未接线" in message
        assert "规格 16" in message

    def test_placeholder_is_also_a_not_implemented_error(self):
        assert issubclass(WorkflowDependencyNotWiredError, NotImplementedError)

    def test_placeholder_names_the_planned_phase(self):
        with pytest.raises(WorkflowDependencyNotWiredError) as excinfo:
            NotWiredPlanningCrew().plan_chapter(
                context={}, job_id="j", node_name="plan_chapter"
            )
        assert excinfo.value.planned_phase


# ============================================================================
# 任务 2 的检查点部分：图跑完后检查点确实落库（规格 9.2）
# ============================================================================


class TestCheckpointsWrittenPerNode:
    """检查点必须在 compile() 时绑定 checkpointer，传给 invoke() 不生效。

    这是本轮实测到的真实陷阱：LangGraph 的 `StateGraph.compile()` 才接受
    `checkpointer` 参数，`invoke()` 没有这个参数——传了会被静默忽略，
    图能跑通但一条检查点都不写。这两个测试钉住「compile 时传才有效」。

    `workflow_checkpoints.job_id` 有外键指向 `jobs(job_id)`
    （002_facts_workflow_audit.sql:146），因此必须用 `make_job` 先建一条
    真实 job 记录，不能像图结构测试那样随手起一个字符串。
    """

    def _setup(self, tmp_path, db_name: str):
        from tests.conftest_db import make_job, make_project, make_test_db

        db = make_test_db(tmp_path, db_name)
        project_id = make_project(db)
        job_id, thread_id = make_job(db, project_id)
        return db, project_id, job_id, thread_id

    def test_每个节点都写了检查点(self, tmp_path):
        from workflows.checkpointer import NovelOSCheckpointer

        db, project_id, job_id, thread_id = self._setup(tmp_path, "w23_graph.db")
        try:
            checkpointer = NovelOSCheckpointer(db, job_id=job_id)
            graph = build_chapter_workflow_graph(
                make_deps(), checkpointer=checkpointer
            )
            config = {"configurable": {"thread_id": thread_id}}

            graph.invoke(
                initial_state(
                    job_id=job_id, project_id=project_id, thread_id=thread_id,
                    chapter_id=None,
                ),
                config=config,
            )

            rows = db.query_all(
                "SELECT checkpoint_id FROM workflow_checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            # 8 个节点，LangGraph 每步至少写一个检查点
            assert len(rows) >= 8

            listed = list(checkpointer.list(config))
            assert len(listed) >= 8
        finally:
            db.close()

    def test_检查点带上了_job_id(self, tmp_path):
        from workflows.checkpointer import NovelOSCheckpointer

        db, project_id, job_id, thread_id = self._setup(tmp_path, "w23_graph_job.db")
        try:
            checkpointer = NovelOSCheckpointer(db, job_id=job_id)
            graph = build_chapter_workflow_graph(
                make_deps(), checkpointer=checkpointer
            )
            config = {"configurable": {"thread_id": thread_id}}

            graph.invoke(
                initial_state(
                    job_id=job_id, project_id=project_id, thread_id=thread_id,
                    chapter_id=None,
                ),
                config=config,
            )

            rows = db.query_all(
                "SELECT DISTINCT job_id FROM workflow_checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            assert [r["job_id"] for r in rows] == [job_id]
        finally:
            db.close()

    def test_不传_checkpointer_给_invoke_时不会写检查点(self, tmp_path):
        """反例：确认「传给 invoke 不生效」这个陷阱真实存在。

        如果本测试有一天失败（真的写了检查点），说明 LangGraph 的行为
        变了，`workflows/graph.py` 的注释与本轮报告需要同步更新。
        """
        db, project_id, job_id, thread_id = self._setup(tmp_path, "w23_graph_noop.db")
        try:
            # 故意不传给 build_chapter_workflow_graph（即 compile 时没绑定）
            graph = build_chapter_workflow_graph(make_deps())
            config = {"configurable": {"thread_id": thread_id}}

            graph.invoke(
                initial_state(
                    job_id=job_id, project_id=project_id, thread_id=thread_id,
                    chapter_id=None,
                ),
                config=config,
            )

            rows = db.query_all(
                "SELECT checkpoint_id FROM workflow_checkpoints WHERE thread_id = ?",
                (thread_id,),
            )
            assert len(rows) == 0
        finally:
            db.close()
