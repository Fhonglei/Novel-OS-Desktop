"""Planning Crew 工厂测试（任务 3：规格 9.7 的 8 条约束逐条守卫）。

不使用真实 API Key、不发起真实网络请求：模型调用走 httpx.MockTransport。
"""

from __future__ import annotations

import json

import httpx
import pytest
from crewai import Process

from providers.litellm_provider import LiteLLMProvider
from providers.crew_llm import NovelOSCrewLLM
from schemas.model_config import (
    CapabilitySlot,
    ModelResolution,
    ProviderType,
    ResolvedBy,
    ResolvedModel,
)
from workflows.adapters import PlanningCrewAdapter, PlanningCrewBlueprintError
from workflows.crews.planning_crew import (
    PLANNING_CREW_MAX_ROUNDS,
    PLANNING_CREW_MEMBERS,
    CrewMemberSpec,
    PlanningCrewConfigError,
    build_planning_crew,
)

FAKE_BASE = "https://provider.example.com"
FAKE_MODEL = "fake-planning-model"


def make_resolution(agent_id: str) -> ModelResolution:
    resolved = ResolvedModel(
        model_config_id=f"mc-{agent_id}",
        model_name=FAKE_MODEL,
        wire_model_id=FAKE_MODEL,
        provider_id="p-1",
        provider_type=ProviderType.ANTHROPIC,
        base_url=FAKE_BASE,
        api_key_ref="ref-1",
        context_window=100_000,
        max_output_tokens=4096,
        supports_structured=True,
        supports_streaming=False,
        supports_embedding=False,
        embedding_dimensions=None,
    )
    return ModelResolution(
        agent_id=agent_id,
        capability_slot=CapabilitySlot.PLANNING_REASONING,
        resolved_model=resolved,
        resolved_by=ResolvedBy.CAPABILITY_SLOT,
    )


def scripted_transport(text: str) -> httpx.MockTransport:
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
                "usage": {"input_tokens": 30, "output_tokens": 15},
            },
        )

    return httpx.MockTransport(handler)


def make_llm(agent_id: str, response_text: str) -> NovelOSCrewLLM:
    provider = LiteLLMProvider(provider_type="anthropic", 
        base_url=FAKE_BASE,
        api_key="test-key-not-real",
        transport=scripted_transport(response_text),
    )
    return NovelOSCrewLLM(provider=provider, resolution=make_resolution(agent_id))


def all_member_llms(response_text: str = "分析要点") -> dict[str, NovelOSCrewLLM]:
    return {
        member.agent_id: make_llm(member.agent_id, response_text)
        for member in PLANNING_CREW_MEMBERS
    }


def all_task_descriptions() -> dict[str, str]:
    return {member.agent_id: f"请完成{member.role}的分析。" for member in PLANNING_CREW_MEMBERS}


# ============================================================================
# 规格 9.7 的 8 条约束：逐条守卫
# ============================================================================


class TestConstraint1_MemoryDisabled:
    def test_crew_memory_is_explicitly_false(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        assert crew.memory is False


class TestConstraint2_NoKnowledge:
    def test_crew_knowledge_sources_is_none(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        assert crew.knowledge_sources is None

    def test_crew_knowledge_is_none(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        assert crew.knowledge is None


class TestConstraint3_NoTools:
    def test_every_agent_has_empty_tools(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        for agent in crew.agents:
            assert list(agent.tools or []) == []


class TestConstraint4_SequentialOnly:
    def test_process_is_sequential(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        assert crew.process == Process.sequential

    def test_no_manager_agent_or_manager_llm(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        assert crew.manager_agent is None
        assert crew.manager_llm is None

    def test_agents_do_not_allow_delegation(self):
        """委派本质上是让 Agent 互相调度，接近 hierarchical 的效果。"""
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        for agent in crew.agents:
            assert agent.allow_delegation is False


class TestConstraint5_NoDatabaseAccess:
    def test_crews_package_does_not_import_database(self):
        """静态检查：本约束的主要保障是架构守卫，这里补一层显式确认。"""
        import ast
        from pathlib import Path

        crews_dir = Path(__file__).parent.parent / "workflows" / "crews"
        forbidden = {"database", "sqlite3", "models.resolver", "services.secret_store"}

        for path in crews_dir.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = {alias.name for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names = {node.module} if node.module else set()
                else:
                    continue
                assert not (names & forbidden), f"{path.name} 导入了禁止模块：{names & forbidden}"


class TestConstraint6_ExplicitLLMInjection:
    def test_missing_llm_for_a_member_raises_chinese_error(self):
        incomplete = all_member_llms()
        del incomplete[PLANNING_CREW_MEMBERS[0].agent_id]

        with pytest.raises(PlanningCrewConfigError) as excinfo:
            build_planning_crew(
                llms=incomplete,
                task_descriptions=all_task_descriptions(),
                expected_output="ChapterBlueprint",
            )
        assert PLANNING_CREW_MEMBERS[0].agent_id in str(excinfo.value)

    def test_every_agent_llm_is_novel_os_crew_llm_not_string(self):
        """确认没有任何 Agent 的 llm 是裸字符串——那会让 CrewAI 自行构造。"""
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        for agent in crew.agents:
            assert isinstance(agent.llm, NovelOSCrewLLM)

    def test_llm_instances_are_the_exact_ones_injected(self):
        """更严格的一步：不仅类型对，注入的具体实例也要一致。"""
        llms = all_member_llms()
        crew = build_planning_crew(
            llms=llms,
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        agents_by_role = {agent.role: agent for agent in crew.agents}
        for member in PLANNING_CREW_MEMBERS:
            assert agents_by_role[member.role].llm is llms[member.agent_id]


class TestConstraint7_TelemetryOff:
    def test_env_vars_disabled(self):
        import os

        assert os.environ.get("CREWAI_DISABLE_TELEMETRY") == "true"
        assert os.environ.get("OTEL_SDK_DISABLED") == "true"


class TestConstraint8_SchemaValidation:
    def test_missing_task_description_raises_chinese_error(self):
        incomplete = all_task_descriptions()
        del incomplete[PLANNING_CREW_MEMBERS[0].agent_id]

        with pytest.raises(PlanningCrewConfigError):
            build_planning_crew(
                llms=all_member_llms(),
                task_descriptions=incomplete,
                expected_output="ChapterBlueprint",
            )

    def test_empty_members_list_raises(self):
        with pytest.raises(PlanningCrewConfigError):
            build_planning_crew(llms={}, task_descriptions={}, expected_output="x", members=())


class TestMaxRounds:
    def test_max_rounds_constant_is_three(self):
        """规格 9.7 表格：Planning Crew 最大轮数 3。"""
        assert PLANNING_CREW_MAX_ROUNDS == 3

    def test_every_agent_max_iter_matches_max_rounds(self):
        crew = build_planning_crew(
            llms=all_member_llms(),
            task_descriptions=all_task_descriptions(),
            expected_output="ChapterBlueprint",
        )
        for agent in crew.agents:
            assert agent.max_iter == PLANNING_CREW_MAX_ROUNDS


class TestMembersMatchSpecTable:
    """规格 9.7 表格：剧情策划、人物、世界观、连载节奏、伏笔、叙事线。"""

    def test_six_members(self):
        assert len(PLANNING_CREW_MEMBERS) == 6

    def test_agent_ids_match_seed_agents_table(self):
        expected = {
            "plot_planner", "character_keeper", "worldbuilding_keeper",
            "pacing_controller", "foreshadow_tracker", "narrative_line_keeper",
        }
        actual = {m.agent_id for m in PLANNING_CREW_MEMBERS}
        assert actual == expected


# ============================================================================
# PlanningCrewAdapter：接到 plan_chapter 节点上的适配器
# ============================================================================


class TestPlanningCrewAdapter:
    def test_plan_chapter_parses_valid_json_blueprint(self):
        blueprint = {
            "scene_list": [{"scene_id": 1, "summary": "开场"}],
            "key_beats": ["主角发现线索"],
            "chapter_goal": "推进主线",
            "reader_pull": {
                "opening_hook": "发现线索", "central_question": "线索指向何处",
                "question_resolution": "partial", "ending_hook": "出现新线索",
                "hook_type": "suspense", "expectation_curve": "逐步上升",
            },
        }
        raw_json = json.dumps(blueprint, ensure_ascii=False)

        def llm_factory(*, agent_id, job_id):
            return make_llm(agent_id, raw_json)

        adapter = PlanningCrewAdapter(llm_factory)
        result = adapter.plan_chapter(
            context={"foo": "bar"}, job_id="job_1", node_name="plan_chapter"
        )

        assert result["chapter_goal"] == "推进主线"
        assert result["scene_list"] == blueprint["scene_list"]

    def test_plan_chapter_rejects_non_json_output(self):
        def llm_factory(*, agent_id, job_id):
            return make_llm(agent_id, "这是一段自由文本，不是 JSON。")

        adapter = PlanningCrewAdapter(llm_factory)

        with pytest.raises(PlanningCrewBlueprintError) as excinfo:
            adapter.plan_chapter(
                context={}, job_id="job_1", node_name="plan_chapter"
            )
        assert "JSON" in str(excinfo.value)

    def test_plan_chapter_rejects_json_missing_required_fields(self):
        raw_json = json.dumps({"scene_list": []}, ensure_ascii=False)

        def llm_factory(*, agent_id, job_id):
            return make_llm(agent_id, raw_json)

        adapter = PlanningCrewAdapter(llm_factory)

        with pytest.raises(PlanningCrewBlueprintError) as excinfo:
            adapter.plan_chapter(
                context={}, job_id="job_1", node_name="plan_chapter"
            )
        assert "key_beats" in str(excinfo.value)
        assert "chapter_goal" in str(excinfo.value)

    def test_plan_chapter_rejects_non_object_json(self):
        raw_json = json.dumps(["not", "an", "object"])

        def llm_factory(*, agent_id, job_id):
            return make_llm(agent_id, raw_json)

        adapter = PlanningCrewAdapter(llm_factory)

        with pytest.raises(PlanningCrewBlueprintError):
            adapter.plan_chapter(context={}, job_id="job_1", node_name="plan_chapter")


class TestCrewMemberSpec:
    def test_spec_is_frozen(self):
        spec = CrewMemberSpec(
            agent_id="x", role="角色", goal="目标", backstory="背景"
        )
        with pytest.raises(Exception):
            spec.agent_id = "y"
