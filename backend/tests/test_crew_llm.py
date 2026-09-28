"""CrewAI LLM 显式注入测试。

规格依据：第 9.7 节第 6 条（Crew 的 LLM 必须显式注入，不允许 CrewAI
读环境变量自行选模型）、第 9.7 节第 3 条（不用 Tools 让 Agent 自行查库）、
第 3.6 节（运行记录字段含 token 用量）、第 24.1 节（测试不依赖真实 Key）。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from crewai.llms.base_llm import BaseLLM

from database.connection import Database
from database.model_config_store import ModelConfigStore
from models.resolver import ModelNotBoundError, ModelResolver
from providers.litellm_provider import LiteLLMProvider
from providers.base import ProviderError, ProviderErrorType
from providers.crew_llm import NovelOSCrewLLM, build_crew_llm
from schemas.model_config import (
    CapabilitySlot,
    ModelResolution,
    ProviderType,
    ResolvedBy,
    ResolvedModel,
)
from tests.conftest_db import make_test_db

FAKE_BASE = "https://provider.example.com"
FAKE_MODEL = "fake-model-for-test"


def ok_transport(text: str = "这是模型的回复。") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": FAKE_MODEL,
                "content": [{"type": "text", "text": text}],
                "id": "msg_fake_for_test",
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 50,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 5,
                },
            },
        )

    return httpx.MockTransport(handler)


def capture_transport(sink: dict) -> httpx.MockTransport:
    """记录请求体，供断言 payload 内容。"""

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        sink["payload"] = json.loads(request.content)
        sink["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "model": FAKE_MODEL,
                "content": [{"type": "text", "text": "ok"}],
                "id": "msg_fake_for_test",
                "type": "message",
                "role": "assistant",
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    return httpx.MockTransport(handler)


def _system_text(system: object) -> str:
    """取出 system 的文本，兼容纯字符串与 content block 数组两种形态。

    LiteLLM 发 Anthropic 请求时用后者。断言要盯语义（system 的内容是什么、
    是否在顶层），不该锁死在某一种序列化形态上。
    """
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "".join(
            block.get("text", "") for block in system if isinstance(block, dict)
        )
    raise AssertionError(f"意外的 system 字段类型：{type(system).__name__}")


def make_resolution(
    *,
    agent_id: str = "plot_planner",
    context_window: int = 200_000,
    max_output_tokens: int | None = 4096,
) -> ModelResolution:
    resolved = ResolvedModel(
        model_config_id="mc-1",
        model_name=FAKE_MODEL,
        wire_model_id=FAKE_MODEL,
        provider_id="p-1",
        provider_type=ProviderType.ANTHROPIC,
        base_url=FAKE_BASE,
        api_key_ref="ref-1",
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        supports_structured=True,
        supports_streaming=True,
        supports_embedding=False,
        embedding_dimensions=None,
    )
    return ModelResolution(
        agent_id=agent_id,
        capability_slot=CapabilitySlot.PLANNING_REASONING,
        resolved_model=resolved,
        resolved_by=ResolvedBy.CAPABILITY_SLOT,
    )


def make_llm(transport: httpx.MockTransport, **kwargs) -> NovelOSCrewLLM:
    provider = LiteLLMProvider(provider_type="anthropic", 
        base_url=FAKE_BASE, api_key="test-key-not-real", transport=transport
    )
    return NovelOSCrewLLM(provider=provider, resolution=make_resolution(), **kwargs)


def test_crew_usage_and_template_version_are_audited_once():
    frames = []
    llm = make_llm(ok_transport(), job_id='job', audit_callback=frames.append)
    prompt = llm.configure_prompt({'chapter_goal': '目标', 'context_packet': '设定', 'output_schema': '结构'}, 'default', 'plan_chapter')
    llm.call(prompt)
    llm.flush_audit(accepted=True)
    llm.flush_audit(accepted=True)
    assert len(frames) == 1
    frame = frames[0]
    assert (frame.agent_id, frame.job_id, frame.node_name, frame.prompt_version) == ('plot_planner', 'job', 'plan_chapter', 'v1')
    assert (frame.tokens_in, frame.tokens_out, frame.cached_tokens) == (55, 20, 5)
    assert frame.model_config_id == 'mc-1'
    assert frame.status.value == 'ok'
    assert len(frame.input_packet_hash) == 64


def test_crew_cost_limit_stops_next_request_without_hiding_spent_tokens():
    frames = []
    llm = make_llm(ok_transport(), audit_callback=frames.append)
    llm.resolution_ref = llm.resolution.model_copy(update={
        'max_cost': .00001,
        'resolved_model': llm.resolution.resolved_model.model_copy(update={'price_input_per_1m': 1, 'price_output_per_1m': 1}),
    })
    llm.call('第一轮')
    with pytest.raises(RuntimeError, match='成本上限'):
        llm.call('第二轮')
    llm.flush_audit(accepted=False)
    assert llm.call_count == 1
    assert sum(f.tokens_in for f in frames) == 55
    assert sum(f.cost for f in frames) == pytest.approx(.000075)
    assert frames[-1].error_type == 'cost_limit_exceeded'


def test_completed_member_is_not_failed_when_later_member_fails():
    from providers.crew_llm import CrewTextOutput
    frames = []
    llm = make_llm(ok_transport(), audit_callback=frames.append)
    llm.call('输入')
    llm.accept_task_output(CrewTextOutput(text='已校验的成员结果'))
    llm.flush_audit(accepted=False, error='后续成员调用失败')
    assert frames[0].status.value == 'ok'
    assert frames[0].output.text == '已校验的成员结果'


def test_provider_failure_remains_model_error_in_audit():
    frames = []
    llm = make_llm(httpx.MockTransport(lambda r: httpx.Response(503, json={'error': {'message': '隔离故障'}})), audit_callback=frames.append)
    with pytest.raises(ProviderError):
        llm.call('输入')
    llm.flush_audit(accepted=False, error='节点停止')
    assert frames[0].status.value == 'model_error'
    assert frames[0].output is None
    assert '503' in frames[0].error_detail


# ============================================================================
# 契约：必须是 CrewAI 认可的 BaseLLM
# ============================================================================


class TestBaseLLMContract:
    def test_is_crewai_base_llm(self) -> None:
        """必须是 CrewAI 的 BaseLLM 子类，否则 Crew 不接受。"""
        assert isinstance(make_llm(ok_transport()), BaseLLM)

    def test_model_name_from_resolution(self) -> None:
        """模型名来自四级解析，不是环境变量（规格 9.7 第 6 条）。"""
        assert make_llm(ok_transport()).model == FAKE_MODEL

    def test_context_window_from_config_not_hardcoded(self) -> None:
        provider = LiteLLMProvider(provider_type="anthropic", 
            base_url=FAKE_BASE, api_key="k", transport=ok_transport()
        )
        llm = NovelOSCrewLLM(
            provider=provider, resolution=make_resolution(context_window=32_000)
        )
        assert llm.get_context_window_size() == 32_000

    def test_function_calling_disabled(self) -> None:
        """规格 9.7 第 3 条：不用 Tools 让 Agent 自行查库。"""
        assert make_llm(ok_transport()).supports_function_calling() is False

    def test_agent_id_traceable(self) -> None:
        """带着 agent_id 便于日志追溯「这个 Agent 用了哪个模型」。"""
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key="k", transport=ok_transport())
        llm = NovelOSCrewLLM(
            provider=provider, resolution=make_resolution(agent_id="character_keeper")
        )
        assert llm.agent_id == "character_keeper"

    def test_model_provider_is_our_instance(self) -> None:
        """`model_provider` 必须拿到本项目的 Provider 实例。

        不能叫 `provider`：BaseLLM 自己有一个 `provider: str` 字段
        （vendor base_llm.py:183），同名属性会被它遮蔽，
        取到字符串而非实例——实测报 `'str' object has no attribute 'complete'`。
        """
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key="k", transport=ok_transport())
        llm = NovelOSCrewLLM(provider=provider, resolution=make_resolution())

        assert llm.model_provider is provider
        # BaseLLM 自己的 provider 字段仍是字符串，互不干扰
        assert isinstance(llm.provider, str)


# ============================================================================
# 调用与协议转换
# ============================================================================


class TestCall:
    def test_string_input(self) -> None:
        llm = make_llm(ok_transport("规划完成。"))
        assert llm.call("请规划本章事件链。") == "规划完成。"

    def test_message_list_input(self) -> None:
        llm = make_llm(ok_transport("好的。"))
        result = llm.call(
            [
                {"role": "system", "content": "你是剧情策划。"},
                {"role": "user", "content": "请规划。"},
            ]
        )
        assert result == "好的。"

    def test_system_message_becomes_top_level_field(self) -> None:
        """Anthropic 的 system 是顶层字段，不是 messages 里的一条。"""
        sink: dict = {}
        llm = make_llm(capture_transport(sink))
        llm.call(
            [
                {"role": "system", "content": "红线：不得暴露真实血脉"},
                {"role": "user", "content": "继续"},
            ]
        )

        # LiteLLM 用 Anthropic 的 content block 数组形态发 system
        # （`[{"type": "text", "text": ...}]`，该形态支持 cache_control），
        # 原先手写适配器发的是纯字符串。两者都是合法的 Anthropic 请求体。
        # 本条测试要守的是**语义**：system 必须是顶层字段，不能混进 messages。
        assert _system_text(sink["payload"]["system"]) == "红线：不得暴露真实血脉"
        assert all(m["role"] != "system" for m in sink["payload"]["messages"])

    def test_multiple_system_messages_joined(self) -> None:
        sink: dict = {}
        llm = make_llm(capture_transport(sink))
        llm.call(
            [
                {"role": "system", "content": "第一段"},
                {"role": "system", "content": "第二段"},
                {"role": "user", "content": "继续"},
            ]
        )
        assert _system_text(sink["payload"]["system"]) == "第一段\n\n第二段"

    def test_only_system_messages_gets_synthetic_user(self) -> None:
        """全是 system 时补一条 user，否则上游会拒绝。"""
        sink: dict = {}
        llm = make_llm(capture_transport(sink))
        llm.call([{"role": "system", "content": "只有系统提示"}])

        messages = sink["payload"]["messages"]
        assert len(messages) == 1
        assert messages[0]["role"] == "user"

    def test_max_output_tokens_from_config(self) -> None:
        sink: dict = {}
        llm = make_llm(capture_transport(sink))
        llm.call("测试")
        assert sink["payload"]["max_tokens"] == 4096

    def test_max_output_tokens_override(self) -> None:
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key="k", transport=ok_transport())
        llm = NovelOSCrewLLM(
            provider=provider, resolution=make_resolution(), max_output_tokens=1024
        )
        assert llm.max_output_tokens_value == 1024

    def test_falls_back_when_config_has_no_limit(self) -> None:
        provider = LiteLLMProvider(provider_type="anthropic", base_url=FAKE_BASE, api_key="k", transport=ok_transport())
        llm = NovelOSCrewLLM(
            provider=provider, resolution=make_resolution(max_output_tokens=None)
        )
        assert llm.max_output_tokens_value == 4096

    def test_hits_expected_url(self) -> None:
        sink: dict = {}
        llm = make_llm(capture_transport(sink))
        llm.call("测试")
        assert sink["url"] == f"{FAKE_BASE}/v1/messages"

    def test_tools_ignored_with_warning(self, caplog: pytest.LogCaptureFixture) -> None:
        """规格 9.7 第 3 条：传入 tools 要忽略并留痕。"""
        llm = make_llm(ok_transport())
        with caplog.at_level("WARNING"):
            llm.call("测试", tools=[{"name": "query_db"}])

        combined = "\n".join(r.getMessage() for r in caplog.records)
        assert "已忽略" in combined
        assert "ContextPacket" in combined


# ============================================================================
# token 用量累计（规格 3.6）
# ============================================================================


class TestUsageTracking:
    def test_accumulates_across_calls(self) -> None:
        llm = make_llm(ok_transport())

        llm.call("第一次")
        llm.call("第二次")

        assert llm.call_count == 2
        # 50 + 5（cache_read_input_tokens）= 55，两次调用共 110。
        #
        # 这个数字比旧实现大 10，是**语义修正而非放宽断言**：
        # Anthropic 的 input_tokens **不含**缓存命中部分，OpenAI 的
        # prompt_tokens **含**，LiteLLM 统一到 OpenAI 语义。旧的手写适配器
        # 直接读 Anthropic 原始字段，等于少算了缓存那部分输入 tokens ——
        # 写进 agent_runs 的成本会偏低（规格 3.6）。新数字更准确。
        assert llm.total_input_tokens == 110
        assert llm.total_output_tokens == 40
        assert llm.total_cached_tokens == 10

    def test_starts_at_zero(self) -> None:
        llm = make_llm(ok_transport())
        assert (llm.call_count, llm.total_input_tokens, llm.total_output_tokens) == (0, 0, 0)

    def test_failed_call_does_not_count(self) -> None:
        """失败的调用不该计入用量。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "slow down"}})

        llm = make_llm(httpx.MockTransport(handler))
        with pytest.raises(ProviderError):
            llm.call("测试")

        assert llm.call_count == 0
        assert llm.total_input_tokens == 0


# ============================================================================
# 错误传播
# ============================================================================


class TestErrorPropagation:
    def test_provider_error_propagates(self) -> None:
        """不吞异常：让 LangGraph 节点按规格 17.5、23.1 决定重试或上报。"""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "bad key"}})

        llm = make_llm(httpx.MockTransport(handler))
        with pytest.raises(ProviderError) as exc:
            llm.call("测试")

        assert exc.value.error_type is ProviderErrorType.AUTH_FAILED

    def test_timeout_propagates(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out", request=request)

        llm = make_llm(httpx.MockTransport(handler))
        with pytest.raises(ProviderError) as exc:
            llm.call("测试")

        assert exc.value.error_type is ProviderErrorType.TIMEOUT


# ============================================================================
# build_crew_llm：唯一入口
# ============================================================================


class _StubSecretStore:
    def load_key(self, ref: str) -> str:
        return "test-key-not-real"


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


class TestBuildCrewLlm:
    def test_builds_from_agent_id(self, db: Database) -> None:
        """强制走四级解析，因此不可能出现 CrewAI 自行选模型。"""
        store = ModelConfigStore(db)
        provider = store.create_provider(
            display_name="测试站",
            provider_type=ProviderType.ANTHROPIC,
            base_url=FAKE_BASE,
            api_key_ref="ref-1",
            api_key_last4="1234",
        )
        model = store.create_model_config(
            provider_id=provider.provider_id,
            model_name=FAKE_MODEL,
            context_window=200_000,
            max_output_tokens=4096,
        )
        store.bind_capability_slot(
            CapabilitySlot.PLANNING_REASONING, model_config_id=model.model_config_id
        )

        llm = build_crew_llm(
            agent_id="plot_planner",
            resolver=ModelResolver(db),
            secret_store=_StubSecretStore(),
            transport=ok_transport("已规划。"),
        )

        assert isinstance(llm, NovelOSCrewLLM)
        assert llm.agent_id == "plot_planner"
        assert llm.resolution.resolved_by is ResolvedBy.CAPABILITY_SLOT
        assert llm.call("请规划") == "已规划。"

    def test_unbound_agent_raises(self, db: Database) -> None:
        """未绑定模型时不能构造 LLM——阻断而不是回退。"""
        with pytest.raises(ModelNotBoundError):
            build_crew_llm(
                agent_id="plot_planner",
                resolver=ModelResolver(db),
                secret_store=_StubSecretStore(),
            )
