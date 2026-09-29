"""大纲导演 Agent（规格 7.1、13 章、17.5 节、24.1 节）。

全部用 Fake Provider，不发任何网络请求、不读任何 API Key（规格 24.1）。

覆盖两条主线：

1. **正常路径**：结构化 OutlinePatch 出得来，信封字段对得上，
   ContextPacket 与停滞告警真的进了 prompt。
2. **失败路径**：非法 JSON、空响应、超时、限流、Schema 错误各自
   归到正确的 status，且都走满三次重试（规格 17.5）。

另有一条架构约束：这个 Agent 不得导入 Repository / Database / StateManager。
`test_architecture_guards.py` 扫整个 agents/ 目录，本文件再单独钉一次
outline_director——它是唯一需要「现有大纲 revision」的 Agent，
最容易被改成自己去查库。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from agents.base import AgentOutputFormatError
from agents.envelope import AgentRunStatus
from agents.outline_director import OutlineDirectorAgent
from providers.fake import FakeBehavior, FakeProvider, FakeProviderConfig
from schemas.bible import NarrativeLineState, OutlineLevel
from schemas.outline import (
    NarrativeLineStallAlert,
    OutlineDirectorTask,
    OutlinePatch,
    OutlineSnapshot,
)

AGENT_FILE = Path(__file__).resolve().parent.parent / "agents" / "outline_director.py"


# ----------------------------------------------------------------------
# 构造输入
# ----------------------------------------------------------------------


def near_term_task(**overrides) -> OutlineDirectorTask:
    payload = {
        "project_id": "proj-0001",
        "patch_id": "patch-0001",
        "objective": "为第 1 到 5 章生成近纲。",
        "required_level": OutlineLevel.NEAR_TERM,
        "covers_from": 1,
        "covers_to": 5,
    }
    payload.update(overrides)
    return OutlineDirectorTask(**payload)


def volume_task(**overrides) -> OutlineDirectorTask:
    payload = {
        "project_id": "proj-0001",
        "patch_id": "patch-vol-1",
        "objective": "生成第一卷卷纲。",
        "required_level": OutlineLevel.VOLUME,
        "volume_number": 1,
    }
    payload.update(overrides)
    return OutlineDirectorTask(**payload)


def stall_alert(line_id: str = "line-002") -> NarrativeLineStallAlert:
    return NarrativeLineStallAlert(
        line_asset_id=line_id, title="被遗忘的支线", last_active_chapter=3,
        current_chapter=15, stall_threshold=10, inactive_chapters=12,
        state=NarrativeLineState.ACTIVE,
        message="叙事线《被遗忘的支线》已连续 12 章未推进，超过停滞阈值 10 章。",
    )


def near_term_patch_payload(**overrides) -> dict:
    """一份合契约的 OutlinePatch，供 FakeProvider 返回。"""
    payload = {
        "patch_id": "patch-0001",
        "project_id": "proj-0001",
        "items": [
            {
                "operation": "create",
                "draft": {
                    "level": "near_term",
                    "name": "第 1 到 5 章近纲",
                    "content": "开篇立住主角处境，第 5 章落在转折。",
                    "covers_from": 1,
                    "covers_to": 5,
                    "beats": ["第 1 章：日常被打断", "第 5 章：主动权回到主角手上"],
                    "narrative_lines": [{"line_asset_id": "line-002", "role": "advance"}],
                },
                "target_status": "plan",
            }
        ],
        "reason": "冷启动生成前 5 章近纲，并安排推进停滞的 line-002。",
        "requires_user_confirm": True,
    }
    payload.update(overrides)
    return payload


def agent_with(behavior: FakeBehavior = FakeBehavior.NORMAL,
               structured: dict | None = None,
               responses: list[str] | None = None) -> tuple[OutlineDirectorAgent, FakeProvider]:
    config = FakeProviderConfig(behavior=behavior)
    if structured is not None:
        config.structured_response = structured
    if responses is not None:
        config.responses = responses
    provider = FakeProvider(config)
    return OutlineDirectorAgent(provider, model_id="fake/test-model"), provider


# ----------------------------------------------------------------------
# 正常路径
# ----------------------------------------------------------------------


class TestStructuredOutput:
    def test_returns_outline_patch_with_ok_envelope(self) -> None:
        agent, provider = agent_with(structured=near_term_patch_payload())

        envelope = agent.run(near_term_task(), context_packet="## 红线\n不得提前暴露身份",
                             stall_alerts=[stall_alert()])

        assert envelope.status is AgentRunStatus.OK
        assert envelope.retry_count == 0
        assert isinstance(envelope.output, OutlinePatch)
        assert len(provider.calls) == 1

    def test_envelope_carries_spec_17_1_fields(self) -> None:
        """信封字段与规格 17.1 对应，agent_id 与槽位不得写错。"""
        agent, _ = agent_with(structured=near_term_patch_payload())

        envelope = agent.run(near_term_task(), job_id="job-1", node_name="coldstart_outline")

        assert envelope.agent_id == "outline_director"
        assert envelope.capability_slot == "planning_reasoning"
        assert envelope.prompt_version == "v1"
        assert envelope.model_id == "fake/test-model"
        assert envelope.job_id == "job-1"
        assert envelope.node_name == "coldstart_outline"
        assert envelope.input_packet_hash
        assert envelope.error_type is None

    def test_output_preserves_every_required_field(self) -> None:
        """project_id、patch_id、reason、items、level、覆盖范围、叙事线关联、
        expected_revision、target_status 必须原样保留下来。"""
        payload = near_term_patch_payload()
        payload["items"].append({
            "operation": "update",
            "asset_id": "outline-asset-001",
            "expected_revision": 3,
            "draft": {
                "level": "near_term",
                "name": "旧近纲修正",
                "content": "修正内容",
                "covers_from": 1,
                "covers_to": 5,
                "beats": [],
                "narrative_lines": [],
            },
            "target_status": "candidate",
        })
        agent, _ = agent_with(structured=payload)

        patch = agent.run(near_term_task()).output

        assert patch.project_id == "proj-0001"
        assert patch.patch_id == "patch-0001"
        assert "停滞" in patch.reason
        assert patch.requires_user_confirm is True
        created, updated = patch.items
        assert created.draft.level is OutlineLevel.NEAR_TERM
        assert (created.draft.covers_from, created.draft.covers_to) == (1, 5)
        assert created.draft.narrative_lines[0].line_asset_id == "line-002"
        assert created.draft.narrative_lines[0].role == "advance"
        assert created.draft.beats
        assert created.target_status.value == "plan"
        assert created.expected_revision is None
        assert updated.asset_id == "outline-asset-001"
        assert updated.expected_revision == 3
        assert updated.target_status.value == "candidate"

    def test_volume_level_task_round_trips(self) -> None:
        payload = near_term_patch_payload(
            patch_id="patch-vol-1",
            items=[{
                "operation": "create",
                "draft": {
                    "level": "volume", "name": "第一卷卷纲", "content": "本卷走向",
                    "volume_number": 1, "beats": ["第一阶段"], "narrative_lines": [],
                },
                "target_status": "plan",
            }],
        )
        agent, _ = agent_with(structured=payload)

        patch = agent.run(volume_task()).output

        assert patch.items[0].draft.level is OutlineLevel.VOLUME
        assert patch.items[0].draft.volume_number == 1

    def test_json_fence_is_tolerated(self) -> None:
        """模型习惯性套 ```json 围栏时不应整次失败。"""
        body = json.dumps(near_term_patch_payload(), ensure_ascii=False)
        agent, _ = agent_with(responses=[f"```json\n{body}\n```"])

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.OK


class TestPromptInputs:
    """ContextPacket 与结构化停滞告警必须真的进 prompt。"""

    def test_context_packet_and_alerts_reach_the_model(self) -> None:
        agent, provider = agent_with(structured=near_term_patch_payload())

        agent.run(near_term_task(completed_chapters=[1, 2]),
                  context_packet="## 红线\n不得提前暴露主角身份",
                  stall_alerts=[stall_alert()])

        prompt = provider.calls[0].messages[0]["content"]
        assert "不得提前暴露主角身份" in prompt
        assert "被遗忘的支线" in prompt
        assert "line-002" in prompt
        assert "第 1 章" in prompt and "第 2 章" in prompt

    def test_task_constraints_reach_the_model(self) -> None:
        """服务层给定的范围必须出现在 prompt 里，否则 Agent 无从遵守。"""
        agent, provider = agent_with(structured=near_term_patch_payload())

        agent.run(near_term_task())

        prompt = provider.calls[0].messages[0]["content"]
        assert '"required_level": "near_term"' in prompt
        assert '"covers_from": 1' in prompt
        assert '"covers_to": 5' in prompt

    def test_existing_outline_snapshot_reaches_the_model(self) -> None:
        """现有大纲快照含 revision——Agent 靠它填 expected_revision。"""
        agent, provider = agent_with(structured=near_term_patch_payload())
        snapshot = OutlineSnapshot(
            asset_id="outline-asset-001", level=OutlineLevel.VOLUME, name="第一卷卷纲",
            status="plan", revision=3, volume_number=1, summary="本卷走向",
        )

        agent.run(near_term_task(existing_outlines=[snapshot]))

        prompt = provider.calls[0].messages[0]["content"]
        assert "outline-asset-001" in prompt
        assert '"revision": 3' in prompt

    def test_absent_inputs_are_stated_not_left_blank(self) -> None:
        """没有告警 / 没有已完成章节时要明说，不能留空白让模型自己猜。"""
        agent, provider = agent_with(structured=near_term_patch_payload())

        agent.run(near_term_task())

        prompt = provider.calls[0].messages[0]["content"]
        assert "当前没有停滞的进行中叙事线" in prompt
        assert "还没有已完成章节" in prompt
        assert "还没有已确认的大纲" in prompt

    def test_output_schema_is_injected(self) -> None:
        agent, provider = agent_with(structured=near_term_patch_payload())

        agent.run(near_term_task())

        prompt = provider.calls[0].messages[0]["content"]
        assert "patch_id" in prompt and "expected_revision" in prompt
        assert provider.calls[0].response_schema is not None

    def test_temperature_comes_from_meta_yaml(self) -> None:
        """温度读 meta.yaml（规格 28.1），不在代码里写死。"""
        agent, provider = agent_with(structured=near_term_patch_payload())

        agent.run(near_term_task())

        assert provider.calls[0].temperature == pytest.approx(0.6)


# ----------------------------------------------------------------------
# 失败路径（规格 17.5、23.1、24.1）
# ----------------------------------------------------------------------


class TestFailureHandling:
    def test_invalid_json_is_schema_error_after_three_attempts(self) -> None:
        agent, provider = agent_with(FakeBehavior.INVALID_JSON)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert envelope.error_type == "output_format_error"
        assert envelope.retry_count == 2
        assert envelope.output is None
        assert len(provider.calls) == 3
        assert "不是合法 JSON" in envelope.error_detail
        for attempt in (1, 2, 3):
            assert f"第 {attempt} 次尝试失败" in envelope.error_detail

    def test_empty_response_is_model_error(self) -> None:
        """空响应不是「格式错了」，是「根本没输出」，归 model_error。"""
        agent, provider = agent_with(FakeBehavior.EMPTY)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.MODEL_ERROR
        assert envelope.error_type == "provider_empty_response"
        assert envelope.retry_count == 2
        assert len(provider.calls) == 3
        assert "空内容" in envelope.error_detail

    def test_timeout_is_model_error(self) -> None:
        agent, provider = agent_with(FakeBehavior.TIMEOUT)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.MODEL_ERROR
        assert envelope.error_type == "provider_timeout"
        # 超时不在本层重试：内层 `RetryingProvider` 已经带退避试过了
        # （规格 17.5），本层再试只是把等待乘三，而且追加的 schema 提醒
        # 让 prompt 变长——超时本就可能是长度引起的。
        assert envelope.retry_count == 0
        assert len(provider.calls) == 1
        assert "模型调用超时" in envelope.error_detail

    def test_rate_limited_is_model_error(self) -> None:
        agent, provider = agent_with(FakeBehavior.RATE_LIMITED)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.MODEL_ERROR
        assert envelope.error_type == "provider_rate_limited"
        assert "限流" in envelope.error_detail
        assert "429" in envelope.error_detail
        # 同上一条：限流归内层退避管，本层一次就返回。
        assert len(provider.calls) == 1

    def test_not_found_is_model_error_with_request_url(self) -> None:
        """404 必须带实际请求地址（规格 25.1.1 第 5 条）。"""
        agent, _ = agent_with(FakeBehavior.NOT_FOUND)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.MODEL_ERROR
        assert envelope.error_type == "provider_not_found"
        assert "fake.invalid" in envelope.error_detail

    def test_schema_violation_is_schema_error(self) -> None:
        """JSON 合法但不合契约 → validation_error（与既有 Agent 同一口径）。"""
        broken = near_term_patch_payload()
        broken["items"][0]["draft"]["level"] = "whole_book"  # 不存在的第四种层级
        agent, provider = agent_with(structured=broken)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert envelope.error_type == "validation_error"
        assert envelope.retry_count == 2
        assert len(provider.calls) == 3

    def test_canon_target_status_is_rejected_by_contract(self) -> None:
        """Agent 请求写 Canon 时在契约层就被拒（规格最高原则 11、12）。"""
        sneaky = near_term_patch_payload()
        sneaky["items"][0]["target_status"] = "canon"
        agent, _ = agent_with(structured=sneaky)

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert envelope.output is None

    def test_natural_language_only_response_is_rejected(self) -> None:
        """只回自然语言必须失败，不能被当成成功。"""
        agent, _ = agent_with(responses=["好的，我已经把前五章近纲写好并保存了。"])

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert envelope.output is None

    def test_json_array_top_level_is_rejected(self) -> None:
        agent, _ = agent_with(responses=[json.dumps([near_term_patch_payload()])])

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.SCHEMA_ERROR
        assert "不是 JSON 对象" in envelope.error_detail

    def test_retry_prompts_escalate(self) -> None:
        """第二次附错误信息，第三次再加严格要求（规格 17.5）。

        顺序曾经反了：第二次只说「严格遵守」、不说错在哪。
        """
        agent, provider = agent_with(FakeBehavior.INVALID_JSON)

        agent.run(near_term_task())

        first, second, third = (call.messages[0]["content"] for call in provider.calls)
        assert "重试上下文" not in first and "严格遵守" not in first
        assert "重试上下文" in second
        assert "严格遵守" not in second
        assert "重试上下文" in third
        assert "严格遵守" in third

    def test_recovers_on_second_attempt(self) -> None:
        """第一次非法 JSON、第二次合规时应成功，retry_count 记 1。"""
        good = json.dumps(near_term_patch_payload(), ensure_ascii=False)
        agent, provider = agent_with(responses=["{不是 JSON", good])

        envelope = agent.run(near_term_task())

        assert envelope.status is AgentRunStatus.OK
        assert envelope.retry_count == 1
        assert len(provider.calls) == 2

    def test_never_exceeds_three_attempts(self) -> None:
        """上限仍是三次——用一个**会重试**的失败来验，不能用超时。

        超时在本层根本不重试（见 `test_timeout_is_model_error`），拿它来测
        「不超过三次」会永远通过，测不到上限那件事。
        """
        agent, provider = agent_with(FakeBehavior.INVALID_JSON)

        agent.run(near_term_task())

        assert len(provider.calls) == 3


# ----------------------------------------------------------------------
# 架构约束
# ----------------------------------------------------------------------


class TestAgentStaysOutOfTheDatabase:
    """Agent 不得导入 Repository / Database / StateManager（规格 7.5、9.7）。"""

    FORBIDDEN_MODULES = {
        "database", "database.repositories", "database.state_manager",
        "database.connection", "sqlite3",
    }
    FORBIDDEN_NAMES = {"StateManager", "Database", "BibleRepository", "ChapterRepository"}

    def test_no_database_imports(self) -> None:
        tree = ast.parse(AGENT_FILE.read_text(encoding="utf-8"), filename=str(AGENT_FILE))

        modules: set[str] = set()
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name)
                    modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
                modules.add(node.module.split(".")[0])
                for alias in node.names:
                    names.add(alias.name)

        assert not (self.FORBIDDEN_MODULES & modules), (
            f"outline_director 导入了数据库模块 {sorted(self.FORBIDDEN_MODULES & modules)}"
        )
        assert not (self.FORBIDDEN_NAMES & names)

    def test_no_sql_in_the_agent(self) -> None:
        """连 SQL 字符串都不该出现——出现就说明有人想让它自己查库。"""
        text = AGENT_FILE.read_text(encoding="utf-8").lower()
        for verb in ("select ", "insert into", "update ", "delete from"):
            assert verb not in text, f"outline_director 里出现了 SQL 片段 {verb!r}"

    def test_agent_requires_injected_provider(self) -> None:
        """Provider 必须注入。Agent 自己不认识 Provider 注册表。"""
        with pytest.raises(TypeError):
            OutlineDirectorAgent(provider=FakeProvider())  # type: ignore[call-arg]

    def test_full_prompt_is_not_embedded_in_python(self) -> None:
        """完整 prompt 必须在文件里，不能写进 Python（规格 28.1）。

        判据：Agent 源码里不得出现 prompt 的段落标题与规则正文。
        用拼接构造被查片段，避免本文件自身被 test_outline_prompt_files.py
        的「prompt 有没有被抄进 Python」扫描命中。
        """
        text = AGENT_FILE.read_text(encoding="utf-8")
        assert "## ROLE" not in text
        assert "## RULES" not in text
        assert "你是" + "大纲导演" not in text
