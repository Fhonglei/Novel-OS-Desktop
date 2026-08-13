"""CrewAI 用的假 LLM。

规格依据：第 9.7 节第 6 条「Crew 的 LLM 必须显式注入。每个 Agent 的 llm 由本项目
按 agent_id 与能力槽位解析后传入，不允许 CrewAI 读环境变量自行选模型」，
以及第 24.1 节「CI 与本地测试不得依赖真实 API Key」。

这个类继承 CrewAI 的 BaseLLM（vendor 源码 crewai/llms/base_llm.py:150），
唯一抽象方法是 call()。继承而不是 mock，是为了走通 CrewAI 真实的
Agent -> Task -> Crew 执行路径，这样遥测测试才有意义。

Phase 2 落地真实 Provider 时，会有一个 NovelOSLLM 适配器把
本项目的 ModelProvider 包装成 BaseLLM，走的是同一条注入路径。
"""

from __future__ import annotations

from typing import Any

from crewai.llms.base_llm import BaseLLM


#: 假模型名。明显不是真实模型，真实模型名一律由用户在 UI 中配置，
#: 代码里不允许出现任何真实模型名（规格最高原则 15）。
FAKE_MODEL_NAME = "fake/no-network-test-model"


class FakeCrewLLM(BaseLLM):
    """返回固定文本、不发起任何网络请求的 LLM。"""

    model: str = FAKE_MODEL_NAME
    llm_type: str = "fake"
    #: 每次 call 返回的固定内容。
    scripted_response: str = "这是 FakeCrewLLM 的固定回复，未发生任何网络请求。"
    #: 记录调用次数，供测试断言。
    call_count: int = 0

    def __init__(self, **data) -> None:
        # BaseLLM 的 _validate_init_fields 是 mode="before" 校验器，
        # 在 Pydantic 填充字段默认值之前就检查原始输入里有没有 model，
        # 所以类级默认值救不了 FakeCrewLLM()。这里显式补上。
        data.setdefault("model", FAKE_MODEL_NAME)
        super().__init__(**data)

    def call(
        self,
        messages: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        callbacks: list[Any] | None = None,
        available_functions: dict[str, Any] | None = None,
        from_task: Any | None = None,
        from_agent: Any | None = None,
        response_model: type | None = None,
    ) -> str:
        # Pydantic 模型上自增计数：BaseLLM 的 __setattr__ 已处理好赋值路径。
        self.call_count += 1
        return self.scripted_response

    def supports_function_calling(self) -> bool:
        """不支持工具调用。

        规格 9.7 第 3 条禁止 Crew 的 Agent 用 Tools 自行查库，
        这里返回 False 与那条约束方向一致。
        """
        return False

    def supports_stop_words(self) -> bool:
        return False

    def get_context_window_size(self) -> int:
        # 给一个够大的值，避免 CrewAI 在测试里触发上下文裁剪逻辑。
        return 128_000
