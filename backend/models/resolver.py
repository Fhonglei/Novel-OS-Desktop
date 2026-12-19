"""能力槽位四级模型解析。

规格依据：第 3.2 节（模型解析优先级）、第 3.4 节（模型兼容性校验）、
第 18.5 节（未绑定必需槽位时功能置灰）、第 26.1 节（API 清单）。
设计依据：docs/phase-0-design.md 第 5 项。

## 四级优先级（规格 3.2）

```text
第 1 级  agent_run_overrides   本次任务临时指定
第 2 级  agent_model_bindings  Agent 独立绑定
第 3 级  capability_bindings   Agent 所属能力槽位绑定
第 4 级  ——                    抛 ModelNotBoundError，阻断运行
```

**第 4 级必须抛异常，绝不回退。** 规格 3.2 的禁止清单：

> 禁止：自动使用内置默认模型；静默切换模型；Agent 找不到模型时继续运行；
> 前端直接持有 API Key；日志记录明文 Key。

这个模块里没有任何默认模型常量，也没有任何 `or fallback_model` 之类的表达式。
有一条测试专门断言解析失败时不返回任何值。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from database.connection import Database
from database.model_config_store import ModelConfigStore
from providers.base import is_loopback_base_url, model_accepts_sampling_params
from schemas.agent_catalog import is_implemented
from schemas.model_config import (
    OPTIONAL_SLOTS,
    REQUIRED_SLOTS,
    AgentModelStatus,
    CapabilitySlot,
    CompatibilityWarning,
    ModelResolution,
    OperationConsumer,
    OperationIssue,
    OperationReadiness,
    ReadinessReport,
    ResolvedBy,
    ResolvedModel,
)

logger = logging.getLogger("novel_os.resolver")

OPERATION_ALIASES = {
    "style_diagnosis": ("ai_style_detector",),
    "conversation": ("conversation_responder",),
    "setting_structuring": ("setting_structurer",),
    "memory_extract": ("memory_extractor",),
    "summary": ("summarizer",),
}
OPERATION_NAMES = (*OPERATION_ALIASES, "blueprint_generate", "chapter_generate",
                   "chapter_review", "chapter_revise", "selection_polish", "chapter_continue")


class ModelResolutionError(RuntimeError):
    """模型解析失败的基类。

    这个异常族的存在本身就是规格 3.2 的要求：Agent 找不到模型时必须阻断运行，
    不能继续。面向用户的错误信息必须是中文，说明发生了什么、可以怎么做
    （规格 23.1）。

    API 层捕获基类即可覆盖全部失败形态；需要区分处理时捕获具体子类。
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AgentNotRegisteredError(ModelResolutionError):
    """agent_id 不在数据库的 Agent 注册表里。

    这通常是代码里写错了 agent_id，不是用户配置问题——
    因此提示指向规格第 27 章命名表，而不是让用户去设置界面。
    """

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id
        super().__init__(
            f"Agent {agent_id} 未在数据库中注册，无法解析模型。"
            "合法的 agent_id 见规格第 27 章命名表（共 31 个）。"
        )


class ModelNotBoundError(ModelResolutionError):
    """四级优先级全部未命中。

    这是规格 3.2 第 4 级的正常结果：阻断运行并提示用户配置模型。
    """

    def __init__(self, agent_id: str, capability_slot: CapabilitySlot) -> None:
        self.agent_id = agent_id
        self.capability_slot = capability_slot
        super().__init__(
            f"Agent {agent_id} 没有可用的模型：它所属的能力槽位 "
            f"{capability_slot.value} 尚未绑定模型，也没有 Agent 级覆盖。"
            "请先到「设置 → 模型设置」中为该槽位选择一个模型。"
        )


class ModelBindingBrokenError(ModelResolutionError):
    """绑定存在，但指向的模型配置不可用（已删除、已禁用，或其 Provider 已禁用）。

    **这里刻意不回落到下一级。** 规格 3.2 的禁止清单里有「静默切换模型」：
    用户显式把某个 Agent 绑到了某个模型，那个模型后来被禁用了，
    此时偷偷换用能力槽位的模型属于静默切换——用户会拿到非预期的结果而不知情。

    「配了但坏了」与「没配」对用户意味着不同的动作：
    前者要去查那个模型为什么被禁用，后者要去绑一个模型。
    所以分成两个异常类型，错误文案也不同。
    """

    def __init__(
        self, agent_id: str, model_config_id: str, resolved_by: ResolvedBy
    ) -> None:
        self.agent_id = agent_id
        self.model_config_id = model_config_id
        self.resolved_by = resolved_by

        source_label = {
            ResolvedBy.RUN_OVERRIDE: "本次任务的临时指定",
            ResolvedBy.AGENT_BINDING: "该 Agent 的独立绑定",
            ResolvedBy.CAPABILITY_SLOT: "能力槽位绑定",
        }[resolved_by]

        super().__init__(
            f"Agent {agent_id} 的模型绑定已失效：{source_label}指向的模型配置 "
            f"{model_config_id} 不存在、已被禁用，或其所属 Provider 已被禁用。"
            "按规格 3.2 禁止静默切换模型，因此不会自动改用其他模型。"
            "请到「设置 → 模型设置」检查该模型配置，或重新绑定到一个可用模型。"
        )


#: 每个必需槽位未绑定时，会被阻断的功能描述（规格 18.5 的置灰依据）。
_BLOCKED_FEATURES: dict[CapabilitySlot, str] = {
    CapabilitySlot.CONVERSATION_REASONING: "AI Studio 对话模式（闲聊、问设定、剧情讨论）",
    CapabilitySlot.SETTING_STRUCTURING: "自然语言设定录入与结构化设定提案",
    CapabilitySlot.CREATIVE_LONGFORM: "章节正文生成、润色、重写、修订",
    CapabilitySlot.PLANNING_REASONING: "大纲维护、剧情规划、人物与世界观约束",
    CapabilitySlot.REVIEW_REASONING: "三视角审校（读者、专业、编辑）",
    # 规格 7.3 把命名归一化 Agent 也挂在这个槽位上，但那个 Agent 没有实现；
    # 写进来会让用户以为绑了模型就有人在查命名。设定库内的命名冲突是确定性
    # 检查（NamingConsistencyService），不需要任何槽位。
    CapabilitySlot.EXTRACTION_STRUCTURED: "记忆提取、伏笔追踪、摘要",
    CapabilitySlot.CONTINUITY_CHECK: "连续性检查与红线检测",
}

#: 可选槽位未绑定时的降级说明。
_DEGRADED_FEATURES: dict[CapabilitySlot, str] = {
    CapabilitySlot.AI_STYLE_DETECTION: (
        "AI 味检测的模型层未启用，只运行规则层与统计层（规格 15.2）"
    ),
    CapabilitySlot.EMBEDDING: (
        "语义检索不可用，上下文组装只用标签命中与 Canon（规格 11.2）"
    ),
}


class ModelResolver:
    """按规格 3.2 的四级优先级解析 Agent 应使用的模型。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ========================================================================
    # 解析
    # ========================================================================

    def resolve(
        self,
        agent_id: str,
        *,
        job_id: str | None = None,
        required_context_tokens: int | None = None,
    ) -> ModelResolution:
        """解析模型。找不到就抛 `ModelNotBoundError`。

        Args:
            agent_id: 规格第 27 章的 agent_id。
            job_id: 给定时才检查第 1 级的任务级临时覆盖。
            required_context_tokens: 本次任务预计需要的上下文 token 数。
                给定时会检查模型上下文窗口是否够用（规格 3.4）。

        Raises:
            ModelNotBoundError: 四级都没找到。**不会返回任何默认模型。**
        """
        agent = self._db.query_one(
            """
            SELECT agent_id, agent_name, agent_group, capability_slot,
                   requires_structured_output, requires_streaming, allow_user_override,
                   max_cost, max_retries
            FROM agents WHERE agent_id = ?
            """,
            (agent_id,),
        )
        if agent is None:
            raise AgentNotRegisteredError(agent_id)

        slot = CapabilitySlot(agent["capability_slot"])

        # 按优先级找出「第一个存在的绑定」。
        #
        # 注意这里只找绑定，不判断绑定是否可用：找到就停。
        # 若最高优先级的绑定坏了（模型被删或被禁用），必须报错而不是
        # 继续往下找——那是静默切换模型，规格 3.2 明确禁止。
        candidate_id: str | None = None
        resolved_by: ResolvedBy | None = None

        # 第 1 级：本次任务临时指定
        if job_id is not None:
            row = self._db.query_one(
                """
                SELECT model_config_id FROM agent_run_overrides
                WHERE job_id = ? AND agent_id = ?
                """,
                (job_id, agent_id),
            )
            if row is not None:
                candidate_id = row["model_config_id"]
                resolved_by = ResolvedBy.RUN_OVERRIDE

        # 第 2 级：Agent 独立绑定
        if candidate_id is None:
            row = self._db.query_one(
                "SELECT model_config_id FROM agent_model_bindings WHERE agent_id = ?",
                (agent_id,),
            )
            if row is not None:
                candidate_id = row["model_config_id"]
                resolved_by = ResolvedBy.AGENT_BINDING

        # 第 3 级：能力槽位绑定
        if candidate_id is None:
            row = self._db.query_one(
                "SELECT model_config_id FROM capability_bindings WHERE capability_slot = ?",
                (slot.value,),
            )
            if row is not None and row["model_config_id"] is not None:
                candidate_id = row["model_config_id"]
                resolved_by = ResolvedBy.CAPABILITY_SLOT

        # 第 4 级：阻断。没有任何 fallback，不返回任何内置默认模型。
        if candidate_id is None or resolved_by is None:
            raise ModelNotBoundError(agent_id, slot)

        resolved = self._load_resolved_model(candidate_id, agent_id, resolved_by)

        max_cost = agent["max_cost"]
        max_cost = None if max_cost is None else float(max_cost)

        # `max_retries` 一直有列有默认值（迁移 001），但在此之前没有任何读取方，
        # Agent 那边写死了 `range(3)`。列名叫 retries、语义却是「总尝试次数」——
        # 与 `BaseAgent.max_attempts` 对齐，不做 +1 转换：迁移 001 的默认值 3
        # 对应的行为正是现状的三次尝试，若按字面理解成「重试 3 次」就会静默
        # 变成四次调用，等于给所有 Agent 涨了一次上游费用。
        max_retries = agent["max_retries"]
        max_attempts = 3 if max_retries is None else max(1, int(max_retries))

        warnings = self._check_compatibility(
            resolved,
            requires_structured=bool(agent["requires_structured_output"]),
            requires_streaming=bool(agent["requires_streaming"]),
            required_context_tokens=required_context_tokens,
            max_cost=max_cost,
        )

        resolution = ModelResolution(
            agent_id=agent_id,
            capability_slot=slot,
            resolved_model=resolved,
            resolved_by=resolved_by,
            warnings=warnings,
            max_cost=max_cost,
            max_attempts=max_attempts,
        )

        # 日志只记配置 id 与模型名，不记 Key（规格 19.3）。
        logger.debug(
            "Agent %s 解析到模型配置 %s（%s），来源 %s，警告 %s 条",
            agent_id, resolved.model_config_id, resolved.wire_model_id,
            resolved_by.value, len(warnings),
        )
        return resolution

    def resolve_capability_slot(self, slot: CapabilitySlot) -> ModelResolution:
        """按能力槽位直接解析，不经 Agent。

        ## 为什么需要这条路径

        `embedding` 槽位没有对应的 Agent：向量化是确定性任务，规格 7.5 明令
        禁止把确定性任务做成 Agent，所以第 27 章的 31 个 Agent 里没有它。
        用 `resolve()` 就得先编一个假 agent_id，那会让 `agents` 表里出现一行
        不是 Agent 的记录，也会让 `agent_runs` 的审计口径变脏。

        与 `resolve()` 的区别只在**跳过第 1、2 级**（任务级覆盖与 Agent 绑定
        都以 agent_id 为键，槽位维度上不存在），直接看第 3 级槽位绑定。
        第 4 级同样是阻断：没有 fallback，不返回任何内置默认模型。

        `agent_id` 在返回的 `ModelResolution` 里填 `f"slot:{slot.value}"`，
        显式标明这不是一个 Agent。

        Raises:
            ModelNotBoundError: 该槽位没有绑定。
        """
        row = self._db.query_one(
            "SELECT model_config_id FROM capability_bindings WHERE capability_slot = ?",
            (slot.value,),
        )
        if row is None or row["model_config_id"] is None:
            raise ModelNotBoundError(f"slot:{slot.value}", slot)

        pseudo_agent_id = f"slot:{slot.value}"
        resolved = self._load_resolved_model(
            row["model_config_id"], pseudo_agent_id, ResolvedBy.CAPABILITY_SLOT
        )

        # 不做结构化 / 流式兼容性检查：那两项是 Agent 的输出契约要求
        # （`agents.requires_structured_output` / `requires_streaming`），
        # 槽位本身没有这类要求。embedding 模型既不输出 JSON 也不流式。
        return ModelResolution(
            agent_id=pseudo_agent_id,
            capability_slot=slot,
            resolved_model=resolved,
            resolved_by=ResolvedBy.CAPABILITY_SLOT,
            warnings=[],
        )

    def _load_resolved_model(
        self, model_config_id: str, agent_id: str, resolved_by: ResolvedBy
    ) -> ResolvedModel:
        """把模型配置与 Provider 摊平成一个对象。

        只取 enabled 的模型与 enabled 的 Provider。查不到就抛
        `ModelBindingBrokenError`，**不回落到下一级**——见该异常的说明。

        `agent_id` 与 `resolved_by` 只用于构造错误信息，
        让用户知道是哪一级的绑定坏了。
        """
        # 走 ModelConfigStore 而不是自己写 JOIN：迁移 013 之后读模型配置要联
        # model_config_identity 副表取 wire_model_id，散在各处的 SQL 会漏。
        # 投影与行转换成对收敛在 model_config_store 里。
        resolved = ModelConfigStore(self._db).load_resolved_model(model_config_id)
        if resolved is None:
            # 绑定指向的模型不存在或被禁用。这不是「找不到模型」，
            # 而是配置处于坏状态——必须让调用方知道，不能静默跳过。
            raise ModelBindingBrokenError(agent_id, model_config_id, resolved_by)
        return resolved

    # ========================================================================
    # 兼容性校验（规格 3.4）
    # ========================================================================

    def _check_compatibility(
        self,
        model: ResolvedModel,
        *,
        requires_structured: bool,
        requires_streaming: bool,
        required_context_tokens: int | None,
        max_cost: float | None = None,
    ) -> list[CompatibilityWarning]:
        """产出兼容性警告。

        警告不阻断运行，但必须在 UI 显示（规格 3.4）。
        唯一会阻断的是上下文窗口严重不足——那种情况下 Context Builder
        压缩也没用，交由调用方决定（这里只给 warning，阻断逻辑在 Context Builder）。
        """
        warnings: list[CompatibilityWarning] = []

        if requires_structured and not model.supports_structured:
            warnings.append(
                CompatibilityWarning(
                    kind="structured_output_unsupported",
                    message=(
                        f"模型 {model.wire_model_id} 未标记支持结构化输出，"
                        "但该 Agent 需要返回 JSON。可能出现 Schema 校验失败，"
                        "建议改用支持结构化输出的模型。"
                    ),
                )
            )

        if not model_accepts_sampling_params(model.wire_model_id):
            warnings.append(
                CompatibilityWarning(
                    kind="sampling_params_unsupported",
                    message=(
                        f"模型 {model.wire_model_id} 不接受 temperature / top_p，"
                        "本次调用会丢掉这两个参数并按模型默认值运行。生成仍可完成，"
                        "但各 Agent 刻意设定的温度差异会失效——尤其红线检测与"
                        "连续性校验原本按低温运行以保证结论稳定，改用默认值后"
                        "同一段正文可能给出不一样的判定。若在意这一点，请换一个"
                        "接受采样参数的模型。"
                    ),
                )
            )

        if requires_streaming and not model.supports_streaming:
            warnings.append(
                CompatibilityWarning(
                    kind="streaming_unsupported",
                    message=(
                        f"模型 {model.wire_model_id} 未标记支持流式输出。"
                        "创作模式仍可运行，但会禁用流式显示，需等全文生成完毕。"
                    ),
                )
            )

        if required_context_tokens is not None and model.context_window < required_context_tokens:
            warnings.append(
                CompatibilityWarning(
                    kind="context_window_small",
                    message=(
                        f"模型 {model.wire_model_id} 的上下文窗口 {model.context_window} "
                        f"小于本次任务预计需要的 {required_context_tokens}。"
                        "上下文将被裁剪，裁剪记录可在来源清单中查看。"
                    ),
                )
            )

        warnings.extend(self._cost_warnings(model, max_cost, required_context_tokens))
        warnings.extend(self._check_provider_health(model.provider_id))
        return warnings

    @staticmethod
    def _cost_warnings(
        model: ResolvedModel,
        max_cost: float | None,
        required_context_tokens: int | None,
    ) -> list[CompatibilityWarning]:
        """成本上限相关的事前提示（`agents.max_cost`，规格 3.3）。

        ## 为什么只是警告

        这里能算的只是**输入侧**的估算：输出 token 数在调用前不可知，
        而上下文 token 数本身也是估算（`HeuristicTokenEstimator`）。
        用估算值阻断会在估算偏高时挡掉本来花得起的任务，那比超一点预算更糟。
        真正的硬闸门在 `BaseAgent`：那里拿到的是每次调用的**真实** usage，
        累计超限就停止重试。

        ## 单价缺失时明说

        没填单价时上限形同虚设——`_cost()` 会一律算成 0，永远不触发闸门。
        这一条要讲出来，否则用户以为设了上限就有保护。
        """
        if max_cost is None:
            return []
        if model.price_input_per_1m is None or model.price_output_per_1m is None:
            return [
                CompatibilityWarning(
                    kind="cost_limit_unenforceable",
                    message=(
                        f"该 Agent 设了单次成本上限 {max_cost}，但模型 "
                        f"{model.wire_model_id} 没有填写输入或输出单价，"
                        "无法计算实际花费，上限不会生效。"
                        "请在模型配置里补上单价，或去掉上限以免误以为有保护。"
                    ),
                )
            ]
        if required_context_tokens is None:
            return []
        # 只按输入侧估：输出量调用前不可知。所以措辞是「已经接近/超过」，
        # 不是「本次会花多少」——后者给不出诚实的数。
        estimated_input = required_context_tokens * model.price_input_per_1m / 1_000_000
        if estimated_input <= max_cost:
            return []
        return [
            CompatibilityWarning(
                kind="cost_limit_likely_exceeded",
                message=(
                    f"仅上下文输入的估算花费已达 {estimated_input:.4f}，"
                    f"超过该 Agent 的单次成本上限 {max_cost}（还没算输出部分）。"
                    "任务仍会启动，但很可能在成本闸门处中止。"
                    "建议改用更便宜的模型、压缩上下文，或调高上限。"
                ),
            )
        ]

    def _check_provider_health(self, provider_id: str) -> list[CompatibilityWarning]:
        """检查 Provider 的连接测试状态。

        规格 3.4 最后一条：Provider 连接失败必须在任务开始前提示，
        不得运行到一半才失败。
        """
        row = self._db.query_one(
            """
            SELECT success, error_type, error_detail, tested_at
            FROM model_test_results
            WHERE provider_id = ?
            ORDER BY tested_at DESC
            LIMIT 1
            """,
            (provider_id,),
        )

        if row is None:
            return [
                CompatibilityWarning(
                    kind="provider_untested",
                    message=(
                        "该 Provider 尚未做过连接测试，无法确认是否可用。"
                        "建议先在设置中点「连接测试」，避免任务运行到一半才失败。"
                    ),
                )
            ]

        if not row["success"]:
            detail = row["error_detail"] or row["error_type"] or "未知原因"
            return [
                CompatibilityWarning(
                    kind="provider_last_test_failed",
                    message=(
                        f"该 Provider 最近一次连接测试失败（{detail}）。"
                        "建议先修复配置再运行任务。"
                    ),
                )
            ]

        return []

    # ========================================================================
    # 就绪状态（规格 26.1、18.5）
    # ========================================================================

    def get_readiness(self) -> ReadinessReport:
        """整体就绪状态。UI 用它决定哪些按钮置灰（规格 18.5）。"""
        bound = {
            CapabilitySlot(row["capability_slot"])
            for row in self._db.query_all(
                "SELECT capability_slot FROM capability_bindings WHERE model_config_id IS NOT NULL"
            )
        }

        unbound_required = sorted(REQUIRED_SLOTS - bound, key=lambda s: s.value)
        unbound_optional = sorted(OPTIONAL_SLOTS - bound, key=lambda s: s.value)

        blocked = [
            _BLOCKED_FEATURES[slot] for slot in unbound_required if slot in _BLOCKED_FEATURES
        ]
        degraded = [
            _DEGRADED_FEATURES[slot] for slot in unbound_optional if slot in _DEGRADED_FEATURES
        ]

        return ReadinessReport(
            ready=not unbound_required,
            unbound_required_slots=unbound_required,
            unbound_optional_slots=unbound_optional,
            blocked_features=blocked,
            degraded_features=degraded,
            provider_issues=self._collect_provider_issues(),
            binding_issues=self._collect_binding_issues(),
            operations={name: self.operation_readiness(name) for name in OPERATION_NAMES},
        )

    def operation_readiness(
        self, operation: str, *, specialist_checks: list[str] | None = None,
        revision_max_rounds: int = 3, job_id: str | None = None,
    ) -> OperationReadiness:
        """与工作流共用消费者清单，独立覆盖与本次任务覆盖均参与解析。"""
        from schemas.workflow_policy import required_agents_for_operation

        if operation not in OPERATION_NAMES:
            raise ValueError("未知操作，请选择对话、章节写作、审稿或记忆整理。")
        checks = specialist_checks or []
        if set(checks) - {"continuity", "redline"}:
            raise ValueError("专项检查仅支持连续性和红线。")
        agent_ids = OPERATION_ALIASES.get(operation) or required_agents_for_operation(
            operation, {"specialist_checks": checks, "revision_max_rounds": revision_max_rounds},
        )
        consumers: list[OperationConsumer] = []
        issues: list[str] = []
        issue_details: list[OperationIssue] = []
        for agent_id in agent_ids:
            try:
                resolution = self.resolve(agent_id, job_id=job_id)
                model = resolution.resolved_model
                consumers.append(OperationConsumer(
                    agent_id=agent_id, model_config_id=model.model_config_id,
                    wire_model_id=model.wire_model_id, is_local=model.is_local,
                ))
                model_issues = self._operation_config_issues(resolution)
                issues.extend(model_issues)
                issue_details.extend(OperationIssue(
                    agent_id=agent_id, model_config_id=model.model_config_id, message=message,
                ) for message in model_issues)
            except ModelResolutionError as exc:
                issues.append(exc.message)
                issue_details.append(OperationIssue(agent_id=agent_id, message=exc.message))
        return OperationReadiness(
            ready=not issues, consumers=consumers, issues=list(dict.fromkeys(issues)),
            issue_details=issue_details,
            requires_cloud_consent=any(not item.is_local for item in consumers),
        )

    @staticmethod
    def _operation_config_issues(resolution: ModelResolution) -> list[str]:
        model = resolution.resolved_model
        issues: list[str] = []
        if model.provider_type.value in {"local", "custom"}:
            issues.append("该服务协议尚未实现；本机服务请使用 OpenAI 兼容接口。")
        if not model.is_local and not model.api_key_ref:
            issues.append("远程模型服务尚未配置 API Key，请先连接服务。")
        issues.extend(warning.message for warning in resolution.warnings
                      if warning.kind == "structured_output_unsupported")
        return issues

    def _collect_binding_issues(self) -> list[str]:
        """复查**已经在库里**的槽位绑定。

        ## 为什么写入口有校验还要复查

        `bind_capability_slot()` 会拦住不合规的绑定，但校验是某一天才加的，
        比它更早写进去的绑定不会被追溯检查。真实踩到过：embedding 槽位绑着
        一条 `supports_embedding = 0` 的配置（2026-08-19 写入），而那条校验
        2026-08-26 才加（`57e07e3`），于是 readiness 一直报 `ready: true`。
        用户看到的是「配好了」，实际检索永远命不中。

        推广一点：**加校验的那次提交，同时得回答「已经在库里的怎么办」。**
        写入口负责挡住新的，这里负责让存量的坏数据可见。

        不在这里自动改数据 —— 绑定是用户的选择，静默改掉比报出来更糟。
        """
        issues: list[str] = []

        for row in self._db.query_all(
            """
            SELECT cb.capability_slot, mc.display_name, mc.model_name,
                   mc.enabled AS config_enabled, mc.supports_embedding,
                   mp.display_name AS provider_name, mp.enabled AS provider_enabled,
                   COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id
            FROM capability_bindings AS cb
            JOIN model_configs AS mc ON mc.model_config_id = cb.model_config_id
            JOIN model_providers AS mp ON mp.provider_id = mc.provider_id
            LEFT JOIN model_config_identity AS mci
                   ON mci.model_config_id = mc.model_config_id
            WHERE cb.model_config_id IS NOT NULL
            ORDER BY cb.capability_slot
            """
        ):
            slot = row["capability_slot"]
            # 报 wire ID 而不是显示名：显示名不保证唯一，而用户要去改的那条
            # 配置是按 wire ID 认的（CLAUDE.md：显示名永不参与请求）。
            label = row["wire_model_id"]

            if not row["provider_enabled"]:
                issues.append(
                    f"槽位「{slot}」绑的模型「{label}」属于已停用的 "
                    f"Provider「{row['provider_name']}」，该功能会解析失败。"
                )
                continue
            if not row["config_enabled"]:
                issues.append(
                    f"槽位「{slot}」绑的模型配置「{label}」已停用，该功能会解析失败。"
                )
                continue
            if slot == CapabilitySlot.EMBEDDING.value and not row["supports_embedding"]:
                # 文案与 `bind_capability_slot()` 那条对齐：同一件事在两处
                # 说两句不同的话，用户会以为是两种不同的问题。
                issues.append(
                    f"槽位「embedding」绑的模型「{label}」没有勾选「支持 embedding」，"
                    "向量检索不会生效。请换成一个 embedding 模型。"
                )

        return issues

    def _collect_provider_issues(self) -> list[str]:
        """Provider 层面的问题清单。"""
        issues: list[str] = []

        for row in self._db.query_all(
            """
            SELECT provider_id, display_name, api_key_ref, base_url, enabled
            FROM model_providers ORDER BY created_at
            """
        ):
            name = row["display_name"]

            if not row["enabled"]:
                continue

            if row["api_key_ref"] is None and not is_loopback_base_url(row["base_url"]):
                # 本机无鉴权端点不算「缺 Key」—— 它本来就不需要凭据，
                # 报成待办会让就绪清单永远清不空，而清不空的清单等于没有清单。
                # 判据与 `build_provider()` 保持同一条：看地址，不看填没填。
                issues.append(f"Provider「{name}」尚未配置 API Key。")
                # 缺凭据时不再查连接测试：那条一定也没做过，
                # 两条一起报只是把同一个待办说两遍。
                continue

            latest = self._db.query_one(
                """
                SELECT success, error_type, error_detail FROM model_test_results
                WHERE provider_id = ? ORDER BY tested_at DESC LIMIT 1
                """,
                (row["provider_id"],),
            )
            if latest is None:
                issues.append(f"Provider「{name}」尚未做过连接测试。")
            elif not latest["success"]:
                detail = latest["error_detail"] or latest["error_type"] or "未知原因"
                issues.append(f"Provider「{name}」最近一次连接测试失败：{detail}")

        return issues

    def list_agent_status(self) -> list[AgentModelStatus]:
        """列出全部 Agent 及其模型解析结果（规格 26.1 `GET /api/agents`）。

        单个 Agent 解析失败不影响其他——把失败原因放进 `error` 字段，
        整个接口仍返回 200。这个接口的用途就是让用户看到「哪些没配好」。
        """
        statuses: list[AgentModelStatus] = []

        for row in self._db.query_all(
            """
            SELECT agent_id, agent_name, agent_group, capability_slot,
                   requires_structured_output, requires_streaming,
                   max_cost, max_retries
            FROM agents WHERE enabled = 1
            ORDER BY agent_group, agent_id
            """
        ):
            agent_id = row["agent_id"]
            slot = CapabilitySlot(row["capability_slot"])

            resolution: ModelResolution | None = None
            error: str | None = None
            try:
                resolution = self.resolve(agent_id)
            except ModelResolutionError as exc:
                # 覆盖三种失败形态：未注册、四级全未绑、绑定已失效。
                error = exc.message
            except Exception as exc:  # noqa: BLE001
                # 其他意外错误也要如实报告，不能吞掉（规格 23.1 不允许静默失败）。
                error = f"解析模型时出错：{exc}"

            statuses.append(
                AgentModelStatus(
                    agent_id=agent_id,
                    agent_name=row["agent_name"],
                    agent_group=row["agent_group"],
                    capability_slot=slot,
                    requires_structured_output=bool(row["requires_structured_output"]),
                    requires_streaming=bool(row["requires_streaming"]),
                    max_cost=(
                        None if row["max_cost"] is None else float(row["max_cost"])
                    ),
                    max_retries=int(row["max_retries"] or 3),
                    implemented=is_implemented(agent_id),
                    resolution=resolution,
                    error=error,
                )
            )

        return statuses

    def output_limit_for(self, agent_id: str) -> int | None:
        """该 Agent 解析到的模型声明的输出上限；用户没填时为 None（不猜）。

        供生成前预检判断「整章一次写得下」（规格 3.4：任务开始前就要发现问题），
        避免先付规划的钱、写正文时才失败。解析失败照常抛，与 `assert_ready_for` 一致。
        """
        return self.resolve(agent_id).resolved_model.max_output_tokens

    def assert_ready_for(self, agent_ids: list[str]) -> None:
        """批量检查一组 Agent 是否都能解析到模型。

        规格 3.4 最后一条与 8.1 的质量网关：任务开始前就要发现问题，
        不得运行到一半才失败。启动章节生成前调这个。

        Raises:
            ModelNotBoundError: 第一个解析不出来的 Agent。
        """
        for agent_id in agent_ids:
            resolution = self.resolve(agent_id)
            issues = self._operation_config_issues(resolution)
            if issues:
                raise ModelResolutionError("；".join(issues))
