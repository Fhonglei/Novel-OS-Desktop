"""Memory Extractor Agent（规格 5.4、7.4「记忆 Agent」、17.3）。

从一章**已提交**的正文里提取事实变更候选，供用户在设定变更确认界面逐条确认。

## 为什么之前没有这个文件

`agents.memory_extractor` 这一行种子数据自迁移 003 起就在库里（槽位
`extraction_structured`），`PostcommitService._handle_memory_patch` 也早就写好了
消费端——校验、按指纹去重、写 `memory_patches`。缺的只有提取器本身：那个参数
`memory_patch_extractor` 在生产装配里一直是 `None`，于是十项提交后闭环里的第
二项永远失败，用户看到的是「任务失败：MemoryPatch 提取器未配置」。

## 产出是候选，不写 Canon

本 Agent 不碰数据库（架构守卫钉住 `agents/` 不得导入 `database.*`），
产出的 `MemoryPatchProposal` 由 `PostcommitService` 落到 `memory_patches` 表。
哪几条成为正式设定，由用户在确认界面逐条勾选后经 State Manager 写入
（最高原则 11、12、13）。

## 与 Setting Structurer 的分工

`SettingStructurerAgent`（规格 5.2）抽的是**设定条目**——「这个世界有什么」，
产出 bible 资产提案。本 Agent 抽的是**事实变更**——「这一章之后什么变了」，
产出字段级的 old → new。同一段正文两者都能跑，产物不同，不是重复实现。
`schemas/extraction.py` 的文件头也说明了这条区分。
"""

from __future__ import annotations

from utils.json_text import fence_body
import json
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.commit import MemoryPatchProposal
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。与其它 Agent 同一模式。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="memory-extractor-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


class MemoryExtractorAgent(BaseAgent[MemoryPatchProposal]):
    """记忆 Agent。已提交正文 → 事实变更候选。"""

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        super().__init__(
            agent_id="memory_extractor",
            # 与库里 agents.memory_extractor 那一行一致（迁移 003 的种子数据）。
            # 事实提取属确定性档：同一章两次提取应给出基本一致的结果。
            capability_slot="extraction_structured",
            output_schema=MemoryPatchProposal,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider

    def extract(
        self,
        *,
        chapter_text: str,
        chapter_label: str,
        known_entities: str,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """提取事实变更，返回 Envelope[MemoryPatchProposal]。

        `known_entities` 是调用方组装好的已登记实体清单（id + 名字 + 当前字段）。
        Agent 自己不查库，所以这份清单必须由外部喂进来——没有它，模型只能凭名字
        编 `entity_id`，而编出来的 id 在应用时会被 `commit_service` 拒绝，
        用户却已经在界面上把那一行勾上了。
        """
        context = {
            "chapter_text": chapter_text,
            "chapter_label": chapter_label,
            "known_entities": known_entities,
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
        }
        return super().run(context, job_id=job_id, node_name=node_name)

    def _execute(self, prompt: str, retry_count: int):
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    # 四组各上限 50 条、每条含引文，4096 token 是留给「一章里
                    # 确实发生了很多变化」的余量。给小了会被截断成非法 JSON，
                    # 那时报出来的是「响应不是合法 JSON」，看不出是长度问题。
                    max_output_tokens=self._output_tokens(4096),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )

        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")

        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                fence_body(lines)
            ).strip()

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。"
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        return AgentExecutionResult(
            output=self.output_schema.model_validate(payload),
            usage=response.usage,
        )
