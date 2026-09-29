"""测试 agents 模块（规格 17 章）。

覆盖：
- BaseAgent 的三次重试逻辑（17.5）
- AgentEnvelope 的构造期约束
- AgentEnvelope.to_agent_run_dict() 的字段映射（表 1）
- IntentDispatcherAgent 和 SettingStructurerAgent 的基本功能
"""

import json
from unittest.mock import patch

import pytest
from pydantic import BaseModel, ValidationError

from agents.base import AgentExecutionResult, BaseAgent
from providers.base import TokenUsage
from agents.envelope import AgentEnvelope, AgentRunStatus, Evidence
from agents.intent_dispatcher import IntentDispatcherAgent
from agents.setting_structurer import SettingStructurerAgent
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.chat import IntentResult, IntentType, SettingProposal


class TestAgentEnvelope:
    """测试 AgentEnvelope 的构造期约束和转换方法。"""

    def test_ok_status_requires_output(self):
        """status=ok 时必须有 output（规格 17.5）。"""
        with pytest.raises(ValueError, match="status 为 ok 时 output 不得为空"):
            AgentEnvelope(
                capability_slot="test",
                agent_id="test_agent",
                prompt_version="v1",
                model_id="fake/test",
                input_packet_hash="abc123",
                output=None,  # 空 output
                status=AgentRunStatus.OK,  # 却声称成功
            )

    def test_error_status_requires_error_detail(self):
        """非 ok 状态必须填写 error_detail。"""
        with pytest.raises(ValueError, match="非 ok 状态必须填写 error_detail"):
            AgentEnvelope(
                capability_slot="test",
                agent_id="test_agent",
                prompt_version="v1",
                model_id="fake/test",
                input_packet_hash="abc123",
                output=None,
                status=AgentRunStatus.SCHEMA_ERROR,
                error_type="validation_error",
                error_detail=None,  # 缺少 error_detail
            )

    def test_to_agent_run_dict_field_mapping(self):
        """测试 to_agent_run_dict() 的字段映射（表 1）。"""

        class FakeOutput(BaseModel):
            message: str

        envelope = AgentEnvelope(
            job_id="job-001",
            node_name="test_node",
            capability_slot="test_slot",
            agent_id="test_agent",
            prompt_version="v1",
            model_id="fake/test-model",  # 测试用假模型
            input_packet_hash="abc123def456",
            output=FakeOutput(message="测试输出"),
            evidence=[
                Evidence(source_type="test", source_id="src-001", excerpt="测试片段")
            ],
            tokens_in=100,
            tokens_out=50,
            latency_ms=1234,
            status=AgentRunStatus.OK,
            retry_count=1,
        )

        result = envelope.to_agent_run_dict()

        # 检查表 1 的映射
        assert result["job_id"] == "job-001"
        assert result["node_name"] == "test_node"
        assert result["capability_slot"] == "test_slot"
        assert result["agent_id"] == "test_agent"
        assert result["prompt_version"] == "v1"

        # model_id 拆分成 provider + model_name
        assert result["provider"] == "fake"
        assert result["model_name"] == "test-model"
        assert result["model_config_id"] is None  # Phase 5 暂时为 None

        # input 映射到 input_packet_hash
        assert result["input_packet_hash"] == "abc123def456"

        # output_payload 序列化为 JSON
        assert result["output_payload"] == json.dumps(
            {"message": "测试输出"}, ensure_ascii=False
        )

        # evidence 序列化为 JSON
        evidence_json = json.loads(result["evidence"])
        assert len(evidence_json) == 1
        assert evidence_json[0]["source_type"] == "test"

        # tokens_in/out 映射到 input_tokens/output_tokens
        assert result["input_tokens"] == 100
        assert result["output_tokens"] == 50

        # 其他字段
        assert result["latency_ms"] == 1234
        assert result["status"] == "ok"
        assert result["retry_count"] == 1

        # 补充字段
        assert result["contract_version"] == "1.0"
        assert result["schema_version"] == "1.0"
        assert result["cached_tokens"] == 0
        assert result["cost"] == 0.0


class TestBaseAgentRetryLogic:
    """测试 BaseAgent 的三次重试逻辑（规格 17.5）。"""

    @patch("agents.base.load_prompt")
    def test_first_attempt_success(self, mock_load_prompt):
        """第一次尝试成功，返回 status=ok, retry_count=0。"""
        mock_load_prompt.return_value = "test prompt"

        class SuccessAgent(BaseAgent[IntentResult]):
            def _execute(
                self, prompt: str, retry_count: int
            ) -> AgentExecutionResult[IntentResult]:
                return AgentExecutionResult(
                    output=IntentResult(
                        intent=IntentType.CASUAL_CHAT,
                        confidence=0.9,
                        reasoning="测试",
                    ),
                    usage=TokenUsage(input_tokens=11, output_tokens=7, cached_tokens=3),
                )

        agent = SuccessAgent(
            agent_id="test_agent",
            capability_slot="test",
            output_schema=IntentResult,
            model_id="fake/test",
        )

        envelope = agent.run(context={"test": "value"})

        assert envelope.status == AgentRunStatus.OK
        assert envelope.retry_count == 0
        assert envelope.output is not None
        assert envelope.output.intent == IntentType.CASUAL_CHAT

    @patch("agents.base.load_prompt")
    def test_second_attempt_carries_first_error(self, mock_load_prompt):
        """第二次尝试附带第一次的错误信息，还不加严格提醒（规格 17.5）。"""
        mock_load_prompt.return_value = "base prompt"

        class RetryTrackingAgent(BaseAgent[IntentResult]):
            executed_prompts = []

            def _execute(
                self, prompt: str, retry_count: int
            ) -> AgentExecutionResult[IntentResult]:
                self.executed_prompts.append(prompt)

                # 第一次失败
                if retry_count == 0:
                    raise ValidationError.from_exception_data(
                        "test", [{"type": "missing", "loc": ("field",), "input": {}}]
                    )

                # 第二次成功
                return AgentExecutionResult(
                    output=IntentResult(
                        intent=IntentType.CASUAL_CHAT,
                        confidence=0.8,
                        reasoning="测试",
                    ),
                    usage=TokenUsage(input_tokens=12, output_tokens=8, cached_tokens=4),
                )

        agent = RetryTrackingAgent(
            agent_id="test_agent",
            capability_slot="test",
            output_schema=IntentResult,
            model_id="fake/test",
        )

        envelope = agent.run(context={"test": "value"})

        # 第二次尝试成功
        assert envelope.status == AgentRunStatus.OK
        assert envelope.retry_count == 1

        # 第二次告诉模型错在哪：笼统的「严格」不说错在哪，几乎不改变结果。
        second_prompt = agent.executed_prompts[1]
        assert "重试上下文" in second_prompt
        assert "第 1 次尝试失败" in second_prompt
        assert "Field required" in second_prompt
        assert "严格遵守" not in second_prompt

    @patch("agents.base.load_prompt")
    def test_third_attempt_adds_error_context(self, mock_load_prompt):
        """第三次尝试带前两次的错误信息，并换更严格的输出提示。"""
        mock_load_prompt.return_value = "base prompt"

        class ThirdRetryAgent(BaseAgent[IntentResult]):
            executed_prompts = []

            def _execute(
                self, prompt: str, retry_count: int
            ) -> AgentExecutionResult[IntentResult]:
                self.executed_prompts.append(prompt)

                # 前两次失败
                if retry_count < 2:
                    raise ValidationError.from_exception_data(
                        "test",
                        [
                            {
                                "type": "missing",
                                "loc": ("field",),
                                "input": {},
                                "msg": f"失败 {retry_count + 1}",
                            }
                        ],
                    )

                # 第三次成功
                return AgentExecutionResult(
                    output=IntentResult(
                        intent=IntentType.CASUAL_CHAT,
                        confidence=0.7,
                        reasoning="测试",
                    ),
                    usage=TokenUsage(input_tokens=13, output_tokens=9, cached_tokens=5),
                )

        agent = ThirdRetryAgent(
            agent_id="test_agent",
            capability_slot="test",
            output_schema=IntentResult,
            model_id="fake/test",
        )

        envelope = agent.run(context={"test": "value"})

        # 第三次尝试成功
        assert envelope.status == AgentRunStatus.OK
        assert envelope.retry_count == 2

        # 检查第三次的 prompt 包含错误上下文
        third_prompt = agent.executed_prompts[2]
        assert "重试上下文" in third_prompt
        assert "第 1 次尝试失败" in third_prompt
        assert "第 2 次尝试失败" in third_prompt
        assert "严格遵守" in third_prompt

    @patch("agents.base.load_prompt")
    def test_all_three_attempts_fail(self, mock_load_prompt):
        """三次尝试全失败，返回 status=schema_error。"""
        mock_load_prompt.return_value = "base prompt"

        class AlwaysFailAgent(BaseAgent[IntentResult]):
            def _execute(
                self, prompt: str, retry_count: int
            ) -> AgentExecutionResult[IntentResult]:
                raise ValidationError.from_exception_data(
                    "test", [{"type": "missing", "loc": ("field",), "input": {}}]
                )

        agent = AlwaysFailAgent(
            agent_id="test_agent",
            capability_slot="test",
            output_schema=IntentResult,
            model_id="fake/test",
        )

        envelope = agent.run(context={"test": "value"})

        # 返回 schema_error
        assert envelope.status == AgentRunStatus.SCHEMA_ERROR
        assert envelope.error_type == "validation_error"
        assert envelope.retry_count == 2  # 最后一次是第三次（retry_count=2）
        assert envelope.output is None

        # error_detail 包含三次的错误信息
        assert "第 1 次尝试失败" in envelope.error_detail
        assert "第 2 次尝试失败" in envelope.error_detail
        assert "第 3 次尝试失败" in envelope.error_detail


class TestIntentDispatcherAgent:
    """测试 IntentDispatcherAgent 的基本功能。"""

    def test_run_returns_intent_result(self):
        """运行返回 IntentResult。"""
        agent = IntentDispatcherAgent(
            FakeProvider(FakeProviderConfig(structured_response={
                "intent": "casual_chat", "confidence": 0.85, "reasoning": "测试"
            })),
            model_id="fake/test",
        )

        envelope = agent.run(
            user_message="你好",
            recent_turns="",
            context_packet="",
        )

        assert envelope.status == AgentRunStatus.OK
        assert envelope.agent_id == "intent_dispatcher"
        assert envelope.capability_slot == "conversation_reasoning"
        assert isinstance(envelope.output, IntentResult)
        # Phase 5 占位实现返回 casual_chat
        assert envelope.output.intent == IntentType.CASUAL_CHAT

    def test_intent_catalog_generation(self):
        """测试意图清单生成。"""
        agent = IntentDispatcherAgent(FakeProvider(), model_id="fake/test")
        catalog = agent._generate_intent_catalog()

        # 检查包含 16 个意图
        assert "casual_chat" in catalog
        assert "input_setting" in catalog
        assert "unknown" in catalog
        # 检查格式：- intent_type: label
        assert "- casual_chat:" in catalog


class TestSettingStructurerAgent:
    """测试 SettingStructurerAgent 的基本功能。"""

    def test_run_returns_setting_proposal(self):
        """运行返回 SettingProposal。"""
        agent = SettingStructurerAgent(
            FakeProvider(FakeProviderConfig(structured_response={
                "source_text": "设定：角色A 是主角",
                "items": [{"asset_type": "character", "name": "角色A", "payload": {"identity": "主角"}}],
                "open_questions": [],
            })),
            model_id="fake/test",
        )

        envelope = agent.run(
            source_text="设定：角色A 是主角",
            target_asset_type="character",
            context_packet="",
        )

        assert envelope.status == AgentRunStatus.OK
        assert envelope.agent_id == "setting_structurer"
        assert envelope.capability_slot == "setting_structuring"
        assert isinstance(envelope.output, SettingProposal)
        # Phase 5 占位实现返回一条提案
        assert len(envelope.output.items) >= 1

    def test_asset_type_catalog_generation(self):
        """测试资产类型清单生成。"""
        agent = SettingStructurerAgent(FakeProvider(), model_id="fake/test")
        catalog = agent._generate_asset_type_catalog()

        # 检查包含资产类型
        assert "character" in catalog
        assert "faction" in catalog
        assert "world_rule" in catalog  # 注意：枚举值是 world_rule，不是 worldbuilding_rule
        # 检查格式：- asset_type: label
        assert "- character:" in catalog
