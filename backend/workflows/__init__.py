"""章节生成工作流（规格 8.1、9.2、9.6、9.7）。

Phase 7 W23 落地：
- ChapterWorkflowState（schemas/workflow.py）
- 8 个节点的 LangGraph 主干（前 8 步，规格 8.1）
- NovelOSCheckpointer（已在 checkpointer.py，本轮补测试覆盖）
- ChapterWorkflowExecutor（实现 CancellableExecutor Protocol）
- 依赖端口与占位实现（ports.py）

步骤 9 到 17（write_prose 及之后）留给后续轮次。
"""

from workflows.checkpointer import NovelOSCheckpointer
from workflows.executor import ChapterWorkflowExecutor
from workflows.graph import (
    WorkflowDependencies,
    build_chapter_workflow_graph,
    invoke_workflow,
)
from workflows.ports import (
    ConstraintKeeperPort,
    ContextBuilderPort,
    ContextPacketBridgePort,
    ForeshadowTrackerPort,
    GateRejectedError,
    NotWiredConstraintKeeper,
    NotWiredForeshadowTracker,
    NotWiredOutlineDirector,
    NotWiredPacingController,
    NotWiredPlanningCrew,
    OutlineDirectorPort,
    PacingControllerPort,
    PlanningCrewPort,
    WorkflowDependencyNotWiredError,
    WorkflowDomainError,
)

__all__ = [
    "NovelOSCheckpointer",
    "ChapterWorkflowExecutor",
    "WorkflowDependencies",
    "build_chapter_workflow_graph",
    "invoke_workflow",
    "ContextBuilderPort",
    "ContextPacketBridgePort",
    "OutlineDirectorPort",
    "PlanningCrewPort",
    "PacingControllerPort",
    "ForeshadowTrackerPort",
    "ConstraintKeeperPort",
    "NotWiredOutlineDirector",
    "NotWiredPlanningCrew",
    "NotWiredPacingController",
    "NotWiredForeshadowTracker",
    "NotWiredConstraintKeeper",
    "WorkflowDomainError",
    "WorkflowDependencyNotWiredError",
    "GateRejectedError",
]
