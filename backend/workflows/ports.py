"""工作流的依赖端口（Protocol）与中文领域异常。

规格依据：
- 第 16 节原则：找不到就阻止运行，不静默回退。
- 第 9.7 节：Crew 只在节点内部使用，编排权在 LangGraph。
- 第 11 节最高原则：State Manager 是唯一 Canon 写入口。

## 为什么用 Protocol 而不是抽象基类

节点函数只需要「能调用某个方法」，不需要继承关系。用 Protocol 让真实实现
（Agent、Crew、Repository）无需继承本模块的任何类型即可满足端口——
真实实现里已经有各自的基类了（BaseAgent、Crew），再塞一层继承会打结。

## 为什么占位实现必须抛异常

规格 16 要求「找不到就阻止运行，不静默回退」。W23 只实现规划主干的
前 8 个节点，其中 pacing_controller / foreshadow_tracker / character_keeper /
worldbuilding_keeper 四个 Agent 与 Planning Crew 尚未落地。

如果占位实现返回空 dict 或空 list，图会「跑通」，但产出的蓝图缺节奏、缺伏笔、
缺约束——而 quality_gate_blueprint 可能因为字段存在（值为空）而放行。
那样的绿灯比红灯危险得多。因此占位实现一律抛
`WorkflowDependencyNotWiredError`，让缺失在第一次执行时就暴露。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from schemas.context import ContextPacket
from schemas.outline import OutlineDirectorInput


class WorkflowDomainError(RuntimeError):
    """工作流层的领域错误基类。消息一律中文（规格 23.1）。"""


class WorkflowDependencyNotWiredError(WorkflowDomainError, NotImplementedError):
    """依赖端口尚未接线。

    同时继承 NotImplementedError：既能被按领域异常捕获，
    也能被「这功能还没做」的常规判断命中。
    """

    def __init__(self, port_name: str, *, planned_phase: str) -> None:
        super().__init__(
            f"依赖「{port_name}」尚未接线，无法执行。"
            f"该组件计划在 {planned_phase} 落地；"
            "在此之前工作流必须阻止运行，不得返回空结果冒充成功（规格 16）。"
        )
        self.port_name = port_name
        self.planned_phase = planned_phase


class GateRejectedError(WorkflowDomainError):
    """网关判定不通过。

    携带节点名与中文理由，执行器据此把 job 置为正确状态
    （规格 9.1：网关不通过不得静默放行）。
    """

    def __init__(self, node_name: str, reason: str) -> None:
        super().__init__(f"网关「{node_name}」未通过：{reason}")
        self.node_name = node_name
        self.reason = reason


class ContextPacketUnavailableError(WorkflowDomainError):
    """ContextPacket 组装失败或不存在。"""

    def __init__(self, detail: str) -> None:
        super().__init__(f"上下文包不可用：{detail}")


# ============================================================================
# 数据访问端口
#
# 注意：这些端口的真实实现在 database/ 层（Repository、StateManager）。
# 节点通过端口调用，不直接 import database——保持工作流层可单测，
# 也让 crews/ 子包能通过架构守卫（守卫禁止 crews/ 导入 database）。
# ============================================================================


@runtime_checkable
class ContextBuilderPort(Protocol):
    """ContextPacket 组装端口（规格 11.2、11.3）。"""

    def build(
        self, *, project_id: str, chapter_id: str | None, job_id: str
    ) -> dict[str, Any]:
        """组装 ContextPacket，返回至少含 packet_id / total_tokens /
        truncated_sources 的 dict。

        build_context 节点只把引用与统计写进 state，不搬运正文
        （见 ChapterWorkflowState.context_packet_id 的注释）。
        """
        ...


@runtime_checkable
class ContextPacketBridgePort(Protocol):
    """只读加载已组装 ContextPacket 的 workflow 端口。"""

    def get(self, *, packet_id: str, project_id: str) -> ContextPacket:
        """返回与项目匹配的只读 packet；缺失或错配必须抛领域异常。"""
        ...


@runtime_checkable
class OutlineDirectorPort(Protocol):
    """近纲更新端口（规格 8.1 第 3 步）。真实实现是 OutlineDirectorAgent。"""

    def update_outline(
        self, *, input: OutlineDirectorInput, job_id: str, node_name: str
    ) -> dict[str, Any]:
        """返回已校验的大纲提案摘要。"""
        ...


@runtime_checkable
class PlanningCrewPort(Protocol):
    """章节蓝图生成端口（规格 8.1 第 4 步、9.7 Planning Crew）。

    契约明确：输入 ContextPacket 引用与规划输入，输出通过 Schema 校验的
    ChapterBlueprint dict。这个端口的存在让规格 9.9 第 3 条的退路
    （三个 Crew 换成自研轻量圆桌）只影响端口实现，不影响节点与图。
    """

    def plan_chapter(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        """返回已校验的 ChapterBlueprint dict。"""
        ...


@runtime_checkable
class PacingControllerPort(Protocol):
    """节奏计划端口（规格 8.1 第 5 步）。真实实现是 pacing_controller Agent。"""

    def plan_pacing(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class ForeshadowTrackerPort(Protocol):
    """伏笔计划端口（规格 8.1 第 6 步）。真实实现是 foreshadow_tracker Agent。"""

    def plan_foreshadow(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class ConstraintKeeperPort(Protocol):
    """约束收集端口（规格 8.1 第 7 步）。

    character_keeper 与 worldbuilding_keeper 共用这个形状，
    由 collect_constraints 节点并行调用两个实例。
    """

    def collect(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> list[dict[str, Any]]:
        ...


@runtime_checkable
class ReviewerPort(Protocol):
    """审校视角端口（规格 8.1 第 10 步，三视角并行）。

    reader / professional / editor 三个审校视角共用这个形状，
    由 review_editorial 节点并行调用三个实例。
    """

    def review(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> list[dict[str, Any]]:
        """执行审校，返回 Finding 列表。"""
        ...


class ReviewFindingWriterPort(Protocol):
    """将一个完整审校轮写入章节审阅数据，返回含稳定标识的意见。"""

    def record_review(
        self,
        *,
        project_id: str,
        chapter_id: str | None,
        job_id: str,
        review_batch_id: str,
        selected_candidate_id: str | None,
        prose_draft: str,
        revision_round: int,
        review_round: int,
        findings: list[dict[str, Any]],
        checked_sources: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        ...


class ComprehensiveReviewerPort(Protocol):
    """一次审稿同时返回意见和待确定性校验的候选事实。"""

    def review_structured(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class CheckerPort(Protocol):
    """检测端口（规格 8.1 第 11-12 步，连续性与红线）。

    continuity_checker 与 redline_checker 共用这个形状。
    """

    def check(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> list[dict[str, Any]]:
        """执行检测，返回 Finding 列表。"""
        ...


@runtime_checkable
class StructuredCheckerPort(CheckerPort, Protocol):
    """可返回结构化 TruthEvent 的连续性检测端口。"""

    def check_structured(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class FactValidationPort(Protocol):
    """草稿事实校验端口；实现不得把 Canon 写入作为副作用。"""

    def persist_and_check(
        self, *, project_id: str, chapter_id: str, chapter_number: int,
        prose_draft: str, events: list[Any], foreshadow_plan: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ...

    def get_last_conflicts(self) -> list[dict[str, Any]]:
        ...

    def get_last_skips(self) -> list[dict[str, Any]]:
        ...


@runtime_checkable
class AiStyleDetectorPort(Protocol):
    """规则层 AI 味检测端口。"""

    def detect(
        self, *, prose_draft: str, job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class DraftRevisorPort(Protocol):
    """定点 RevisionPatch 修订端口。"""

    def revise(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


class ProseContinuerPort(Protocol):
    """从光标处续写一段的端口。

    与 `ProseWriterPort` 分开：后者写整章并吃蓝图，这里只吃前文与章节目标，
    产出一段将落成插入补丁的新文。见 `agents/prose_continuer.py` 文件头。
    """

    def continue_prose(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


class SummarizerPort(Protocol):
    """整章或选区摘要端口（规格 7.4 摘要 Agent）。"""

    def summarize(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        ...


class DraftWriterPort(Protocol):
    """把人审批准的整章草稿写进 `chapters.draft_content` 的端口。

    ## 为什么必须有这一步

    整章生成链跑完之前，那份正文只存在于 LangGraph 检查点的 `prose_draft`
    字段里。检查点是编排状态，不是章节数据：
      - 中栏手稿区读 `draft_content ?? content`，两个都空 → 纸面全白，
        用户看不到刚生成的一章；
      - `CommitService._current_text()` 同样读 `draft_content or content`，
        于是提交被「本章还没有草稿正文，无法提交。」挡住；
      - 检查点里的候选只在任务处于 running/paused/awaiting_user 时可达
        （`list_unfinished` 的口径），任务一旦 completed，那份正文在 UI 上
        再也找不回来。

    也就是说「生成成功」反而让结果不可见、不可提交。所以批准之后必须把稿子
    落到章节行上。

    ## 落 draft_content 不违反原则 13

    「草稿不是事实」说的是不能进 Canon。`draft_content` 恰恰是草稿列：
    `save_chapter_draft()` 不动 `content`、不写 `chapter_versions`、不碰 FTS，
    状态也只推到 `awaiting_confirm`（用户可设置的状态之一），正式提交仍然只由
    Phase 9 的显式确认服务调 `commit_chapter()`。
    """

    def save_approved_draft(
        self, *, chapter_id: str, draft_content: str
    ) -> None:
        ...


class SelectionPatchWriterPort(Protocol):
    """把选区改写结果落成待确认补丁的端口。

    ## 为什么要有这个端口

    节点不直接调 `RevisionPatchService`：编排层不持有数据库句柄，写入一律经由
    执行器注入的端口。补丁本身**不是 Canon**——它是变更提案，正文要等用户逐条
    确认才改（最高原则 12、13；规格 25.1 不放宽项）。

    返回 patch_id，供前端定位那条补丁。
    """

    def create_selection_patch(
        self,
        *,
        chapter_id: str,
        job_id: str,
        original_text: str,
        replacement_text: str,
        start_offset: int,
        end_offset: int,
        operation: str,
        base_draft_hash: str,
        blocker_findings: list[dict[str, Any]],
    ) -> str:
        ...


# ============================================================================
# 未接线占位实现
# ============================================================================


class NotWiredOutlineDirector:
    """OutlineDirectorPort 的未接线占位。"""

    def update_outline(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "outline_director（近纲更新）", planned_phase="Phase 7 W24"
        )


class NotWiredPlanningCrew:
    """PlanningCrewPort 的未接线占位。"""

    def plan_chapter(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "Planning Crew（章节蓝图）", planned_phase="Phase 7 W24"
        )


class NotWiredPacingController:
    """PacingControllerPort 的未接线占位。"""

    def plan_pacing(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "pacing_controller（节奏计划）", planned_phase="Phase 7 W24"
        )


class NotWiredForeshadowTracker:
    """ForeshadowTrackerPort 的未接线占位。"""

    def plan_foreshadow(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "foreshadow_tracker（伏笔计划）", planned_phase="Phase 7 W24"
        )


class NotWiredConstraintKeeper:
    """ConstraintKeeperPort 的未接线占位。

    Args:
        label: 中文标签，区分 character_keeper 与 worldbuilding_keeper
            两个实例的异常消息。
    """

    def __init__(self, label: str) -> None:
        self._label = label

    def collect(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> list[dict[str, Any]]:
        raise WorkflowDependencyNotWiredError(
            self._label, planned_phase="Phase 7 W24"
        )


# ============================================================================
# W24 新增端口（步骤 9, 12后, 14）
# ============================================================================


@runtime_checkable
class ProseWriterPort(Protocol):
    """正文写手端口（规格 8.1 第 9 步）。真实实现是 prose_writer Agent。"""

    def write(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> str:
        """生成正文初稿，返回正文字符串。"""
        ...


class NotWiredProseWriter:
    """ProseWriterPort 的未接线占位。"""

    def write(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> str:
        raise WorkflowDependencyNotWiredError(
            "prose_writer", planned_phase="Phase 7 W24"
        )


class NotWiredAiStyleDetector:
    """AiStyleDetectorPort 的未接线占位。"""

    def detect(
        self, *, prose_draft: str, job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "ai_style_detector", planned_phase="Phase 7 W24"
        )


class NotWiredDraftRevisor:
    """DraftRevisorPort 的未接线占位。"""

    def revise(
        self, *, context: dict[str, Any], job_id: str, node_name: str
    ) -> dict[str, Any]:
        raise WorkflowDependencyNotWiredError(
            "draft_revisor", planned_phase="Phase 7 W24"
        )
