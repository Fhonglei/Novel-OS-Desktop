"""workflow 层的惰性 Agent 工厂。

ModelResolver、SecretStore、Provider registry 与 agent_runs 审计均停留在 workflow
边界。具体 Agent 仅得到已构造的 ModelProvider，不反向依赖这些基础设施。
"""

from __future__ import annotations

from typing import Any

from agents.checkers import ContinuityCheckerAgent, RedlineCheckerAgent
from agents.compact_planning import CompactPlanningAgent
from agents.comprehensive_reviewer import ComprehensiveReviewerAgent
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
from models.resolver import ModelNotBoundError, ModelResolver
from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
)
from providers.registry import build_provider
from services.secret_store import SecretStore


#: 保留信封要求的 provider/model 格式；审计页的模型名明确说明只有本地检测。
UNBOUND_LOCAL_ONLY_MODEL_ID = "local/未绑定（仅本地检测）"


class _BudgetProvider(ModelProvider):
    """在每次实际请求前检查预算，也覆盖同一 Agent 内的格式重试。"""

    def __init__(self, delegate, *, budget: int, used):
        self._delegate = delegate
        self._budget = budget
        self._used = used
        self._pending_tokens = 0
        self.provider_type = delegate.provider_type

    def _check(self):
        if self._used() + self._pending_tokens >= self._budget:
            raise ProviderError(ProviderErrorType.INVALID_REQUEST,
                                "本章 token 预算已用尽，已停止本次调用或重试，请核对预算后继续。")

    async def complete(self, request):
        self._check()
        try:
            response = await self._delegate.complete(request)
        except ProviderError as error:
            # 失败也可能已计费：流式截断带着核实过的用量，正文写手随后会续写。
            # 不计入的话，续写前这道预算检查看不到刚花掉的那一次。
            if error.usage is not None:
                self._pending_tokens += error.usage.input_tokens + error.usage.output_tokens
            raise
        self._pending_tokens += response.usage.input_tokens + response.usage.output_tokens
        return response

    async def stream_complete(self, request, usage_sink=None):
        self._check()

        def charge(usage):
            self._pending_tokens += usage.input_tokens + usage.output_tokens
            if usage_sink:
                usage_sink(usage)

        async for chunk in self._delegate.stream_complete(request, charge):
            yield chunk

    async def test_connection(self):
        return await self._delegate.test_connection()


class _NoModelProvider(ModelProvider):
    """可选槽位未绑定时交给本地检测 Agent 的 provider：一旦被调用就报错。

    不是回退模型。它存在只为满足构造签名；若将来有人给检测器加了模型层却忘了
    处理未绑定，这里会立刻报出中文错误，而不是悄悄调到某个模型（原则 15、16）。
    """

    provider_type = "unbound"

    def __init__(self, agent_id: str) -> None:
        self._agent_id = agent_id

    def _refuse(self) -> ProviderError:
        return ProviderError(
            ProviderErrorType.INVALID_REQUEST,
            f"{self._agent_id} 所在的可选能力槽位没有绑定模型，本次只能运行本地检测。"
            "需要模型参与时，请先在「模型设置」里绑定该槽位。",
        )

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        raise self._refuse()

    async def stream_complete(self, request, usage_sink=None):  # type: ignore[override]
        raise self._refuse()
        yield  # pragma: no cover - 让它成为异步生成器，与基类签名一致

    async def test_connection(self) -> dict[str, Any]:
        raise self._refuse()


class WorkflowAgentFactory:
    """每次实际节点调用才解析模型并构造 Agent。"""

    def __init__(self, db: Database, secret_store: SecretStore) -> None:
        self._db = db
        self._resolver = ModelResolver(db)
        self._secret_store = secret_store
        self.audit_store = AgentRunAuditStore(db)

    def outline_director(self, job_id: str | None) -> OutlineDirectorAgent:
        return self._create("outline_director", OutlineDirectorAgent, job_id)

    def compact_planner(self, job_id: str | None) -> CompactPlanningAgent:
        return self._create("plot_planner", CompactPlanningAgent, job_id)

    def comprehensive_reviewer(self, job_id: str | None) -> ComprehensiveReviewerAgent:
        return self._create("reviewer_editor", ComprehensiveReviewerAgent, job_id)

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
        """AI 味检测。`ai_style_detection` 是可选槽位，未绑定时降级而不是失败。

        此前一律走 `_create`，未绑定时解析器按设计抛 `ModelNotBoundError`，而节点
        没有任何降级处理——开写预检不查这个可选槽位（`REQUIRED_GENERATION_AGENT_IDS`
        里没有它），于是任务放行、正文写完、到审校前一步才失败，调用费已经花掉。
        这违反规格 3.4、15.2 与 AGENTS.md「可选槽位未绑定时降级运行」。

        降级在这里可以做到完全等价：检测器只跑本地规则层与统计层，模型层按
        硬约束不实现，`detect_ai_style` 从不碰 provider，报告里也已写明
        「未发起网络或 Provider 调用」。

        只在「没绑定」时降级。「绑定了但模型被删或禁用」仍然报错——那是配置
        坏了，不能静默当成没配（规格 3.2 禁止静默换模型）。
        """
        from agents.ai_style_detector import AiStyleDetectorAgent

        try:
            return self._create("ai_style_detector", AiStyleDetectorAgent, job_id)
        except ModelNotBoundError:
            return AiStyleDetectorAgent(
                provider=_NoModelProvider("ai_style_detector"),
                # agent_runs.model_name 非空。写明原因而不是编一个模型名：
                # 用量页上看到的就是「没有模型参与」这件事本身。
                model_id=UNBOUND_LOCAL_ONLY_MODEL_ID,
                model_config_id=None,
            )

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
        provider = build_provider(model, self._secret_store)
        if job_id:
            dependency = self._db.query_one("SELECT * FROM workspace_assistant_dependencies WHERE child_job_id=?", (job_id,))
            if dependency:
                from services.workspace_budget import WorkspaceBudgetProvider
                if not isinstance(provider, WorkspaceBudgetProvider):
                    provider = WorkspaceBudgetProvider(provider, db=self._db, dependency=dependency, model=model)
            from workflows.checkpointer import NovelOSCheckpointer
            row = self._db.query_one("SELECT thread_id FROM jobs WHERE job_id = ?", (job_id,))
            checkpoint = (NovelOSCheckpointer(self._db, job_id=job_id).get_tuple(
                {"configurable": {"thread_id": row["thread_id"]}}
            ) if row else None)
            values = checkpoint.checkpoint.get("channel_values", {}) if checkpoint else {}
            intent = values.get("intent_request") or {}
            params = {**intent, **(intent.get("payload") or {})}
            budget = params.get("chapter_token_budget")
            if budget is not None:
                def used():
                    usage = self.audit_store.usage_for_job(job_id)
                    return usage["tokens_in"] + usage["tokens_out"]
                provider = _BudgetProvider(provider, budget=int(budget), used=used)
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
            provider=provider,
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
