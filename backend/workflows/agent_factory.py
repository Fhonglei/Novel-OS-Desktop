"""workflow 层的惰性 Agent 工厂。

ModelResolver、SecretStore、Provider registry 与 agent_runs 审计均停留在 workflow
边界。具体 Agent 仅得到已构造的 ModelProvider，不反向依赖这些基础设施。
"""

from __future__ import annotations

from typing import Any

from agents.checkers import ContinuityCheckerAgent, RedlineCheckerAgent
from agents.outline_director import OutlineDirectorAgent
from agents.draft_revisor import DraftRevisorAgent
from agents.prose_writer import ProseWriterAgent
from agents.reviewers import ReviewerEditorAgent, ReviewerProfessionalAgent, ReviewerReaderAgent
from agents.workflow_planners import (
    CharacterKeeperAgent,
    ForeshadowTrackerAgent,
    PacingControllerAgent,
    WorldbuildingKeeperAgent,
)
from database.agent_run_audit import AgentRunAuditStore
from database.connection import Database
from models.resolver import ModelResolver
from providers.registry import build_provider
from services.secret_store import SecretStore


class WorkflowAgentFactory:
    """每次实际节点调用才解析模型并构造 Agent。"""

    def __init__(self, db: Database, secret_store: SecretStore) -> None:
        self._resolver = ModelResolver(db)
        self._secret_store = secret_store
        self.audit_store = AgentRunAuditStore(db)

    def outline_director(self, job_id: str | None) -> OutlineDirectorAgent:
        return self._create("outline_director", OutlineDirectorAgent, job_id)

    def pacing_controller(self, job_id: str | None) -> PacingControllerAgent:
        return self._create("pacing_controller", PacingControllerAgent, job_id)

    def foreshadow_tracker(self, job_id: str | None) -> ForeshadowTrackerAgent:
        return self._create("foreshadow_tracker", ForeshadowTrackerAgent, job_id)

    def character_keeper(self, job_id: str | None) -> CharacterKeeperAgent:
        return self._create("character_keeper", CharacterKeeperAgent, job_id)

    def worldbuilding_keeper(self, job_id: str | None) -> WorldbuildingKeeperAgent:
        return self._create("worldbuilding_keeper", WorldbuildingKeeperAgent, job_id)

    def prose_writer(self, job_id: str | None) -> ProseWriterAgent:
        return self._create("prose_writer", ProseWriterAgent, job_id)

    def reviewer_reader(self, job_id: str | None) -> ReviewerReaderAgent:
        return self._create("reviewer_reader", ReviewerReaderAgent, job_id)

    def reviewer_professional(self, job_id: str | None) -> ReviewerProfessionalAgent:
        return self._create("reviewer_professional", ReviewerProfessionalAgent, job_id)

    def reviewer_editor(self, job_id: str | None) -> ReviewerEditorAgent:
        return self._create("reviewer_editor", ReviewerEditorAgent, job_id)

    def continuity_checker(self, job_id: str | None) -> ContinuityCheckerAgent:
        return self._create("continuity_checker", ContinuityCheckerAgent, job_id)

    def redline_checker(self, job_id: str | None) -> RedlineCheckerAgent:
        return self._create("redline_checker", RedlineCheckerAgent, job_id)

    def ai_style_detector(self, job_id: str | None):
        from agents.ai_style_detector import AiStyleDetectorAgent
        return self._create("ai_style_detector", AiStyleDetectorAgent, job_id)

    def draft_revisor(self, job_id: str | None) -> DraftRevisorAgent:
        return self._create("reviser", DraftRevisorAgent, job_id)

    def summarizer(self, job_id: str | None):
        """摘要 Agent（规格 7.4）。选区分支的「总结」用它。"""
        from agents.summarizer import SummarizerAgent

        return self._create("summarizer", SummarizerAgent, job_id)

    def memory_extractor(self, job_id: str | None):
        """记忆 Agent（规格 5.4、7.4）。提交后闭环的第 2 项用它。

        解析走库里 `agents.memory_extractor` 那份绑定（迁移 003 的种子行，
        槽位 `extraction_structured`）。那一行一直存在，只是此前没有实现来用它。
        """
        from agents.memory_extractor import MemoryExtractorAgent

        return self._create("memory_extractor", MemoryExtractorAgent, job_id)

    def prose_continuer(self, job_id: str | None):
        """续写 Agent。

        解析走 `prose_writer` 那份绑定——续写与写整章是同一个 Agent、同一个
        能力槽位，只是 prompt 不同（见 agents/prose_continuer.py 文件头）。
        """
        from agents.prose_continuer import ProseContinuerAgent

        return self._create("prose_writer", ProseContinuerAgent, job_id)

    def _create(self, agent_id: str, agent_type: Any, job_id: str | None) -> Any:
        resolution = self._resolver.resolve(agent_id, job_id=job_id)
        model = resolution.resolved_model
        return agent_type(
            # provider 必须按**关键字**传。
            #
            # 位置传会对 5 个 Agent 直接抛 TypeError——它们的 `__init__` 把
            # provider 声明成仅关键字（`def __init__(self, *, provider, ...)`）：
            # ProseWriterAgent、AiStyleDetectorAgent、DraftRevisorAgent、
            # SummarizerAgent、ProseContinuerAgent。
            #
            # 也就是说 `write_prose`、`detect_ai_style`、`revise_draft` 这三个节点
            # （规格 8.1 第 9、12、14 步）此前**一次真实调用都不可能成功**。
            # 单测没抓到是因为它们在适配器和工厂那一层就替掉了实现，
            # 这条路只有真发一次请求才会走到——实测才发现。
            #
            # 关键字传对全部 15 个 Agent 都成立（其余 10 个是位置或关键字皆可），
            # 所以这是唯一一种两边都对的写法。
            # `test_architecture_guards` 里有一条守卫钉住这件事。
            provider=build_provider(model, self._secret_store),
            model_id=f"{model.provider_type.value}/{model.model_name}",
            model_config_id=model.model_config_id,
            price_input_per_1m=model.price_input_per_1m,
            price_output_per_1m=model.price_output_per_1m,
            # 成本上限取自 `agents.max_cost`，由解析器一并查出来（规格 3.3）。
            # 不能让 Agent 自己查——架构守卫禁止 `backend/agents/` 碰数据库。
            max_cost=resolution.max_cost,
            # 模型声明的输出上限（用户填的 `model_configs.max_output_tokens`）。
            # 传进去让 Agent 把自己那个偏好值夹住，见 `BaseAgent._output_tokens`。
            model_max_output_tokens=model.max_output_tokens,
            max_attempts=resolution.max_attempts,
        )
