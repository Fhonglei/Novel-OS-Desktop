"""Agent 运行时骨架（规格 17 章）。

本包提供：
- BaseAgent 抽象基类，统一处理 17.5 的三次重试逻辑
- AgentEnvelope 统一信封，与规格 17.1 完全对应
- 具体 Agent 实现（IntentDispatcherAgent、SettingStructurerAgent 等）

约束：
- 所有 Agent 的输出必须经 Pydantic 校验（规格 17.5）。
- 三次重试全失败时抛异常，不伪造数据。
- 信封字段与 agent_runs 表列的映射见 to_agent_run_dict()。
"""

from agents.ai_style_detector import AiStyleDetectorAgent
from agents.base import AgentOutputFormatError, BaseAgent
from agents.draft_revisor import DraftRevisorAgent
from agents.envelope import AgentEnvelope, Evidence
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.outline_director import OutlineDirectorAgent
from agents.prose_writer import ProseWriterAgent
from agents.setting_structurer import SettingStructurerAgent
from agents.workflow_planners import (
    CharacterKeeperAgent,
    ForeshadowTrackerAgent,
    PacingControllerAgent,
    WorldbuildingKeeperAgent,
)

__all__ = [
    "AgentOutputFormatError",
    "AiStyleDetectorAgent",
    "BaseAgent",
    "AgentEnvelope",
    "DraftRevisorAgent",
    "Evidence",
    "IntentDispatcherAgent",
    "OutlineDirectorAgent",
    "ProseWriterAgent",
    "SettingStructurerAgent",
    "PacingControllerAgent",
    "ForeshadowTrackerAgent",
    "CharacterKeeperAgent",
    "WorldbuildingKeeperAgent",
]
