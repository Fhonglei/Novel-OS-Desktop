"""题材、视角、场景数、章末钩子必须真的到达模型（规格 29.2）。

此前这四项能在作品设置里存、能改，却不进生成链：用户把「强制章末钩子」关掉、
把视角改成第一人称，写手与章节规划拿到的输入一模一样。UI 上的开关看起来是
生效的，所以这种缺陷不会有人报——只会觉得「模型不听话」。

链路是 服务层 payload → 节点渲染 → 适配器 → 写手 prompt，以及 payload →
规划 Crew 的任务描述。每一环漏掉症状都一样，所以每一环都钉一次。
"""

from __future__ import annotations

from typing import Any

import pytest

from agents.prose_writer import ProseWriterAgent
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.workflow import ChapterWorkflowState
from utils.creative_requirements import render_creative_requirements


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------


def test_each_setting_becomes_an_executable_sentence() -> None:
    text = render_creative_requirements({
        "genre": "mystery", "pov_mode": "first", "hook_required": True,
        "scenes_per_chapter_min": 2, "scenes_per_chapter_max": 4,
    })
    assert "悬疑" in text
    assert "第一人称" in text and "「我」" in text
    assert "2 到 4 个场景" in text
    assert "章末钩子：必须有" in text
    # 枚举值是给程序看的，不能原样漏给模型。
    assert "mystery" not in text and "first" not in text


def test_hook_off_is_stated_not_omitted() -> None:
    """关掉钩子也要明说：不说的话，模型按网文惯性照样硬造悬念，开关等于没用。"""
    assert "不强制" in render_creative_requirements({"hook_required": False})


def test_default_genre_and_unknown_values_are_not_invented() -> None:
    """没设的项不写，不替用户编一个题材或视角。"""
    text = render_creative_requirements({"genre": "default", "pov_mode": "weird"})
    assert "题材" not in text.split("（")[0]
    assert "未设置" in text or "没有设置" in text


def test_custom_genre_is_shown_verbatim() -> None:
    assert "赛博修仙" in render_creative_requirements({"genre": "赛博修仙"})


def test_equal_scene_bounds_read_naturally() -> None:
    assert "3 个场景" in render_creative_requirements(
        {"scenes_per_chapter_min": 3, "scenes_per_chapter_max": 3}
    )


# ---------------------------------------------------------------------------
# 写手 prompt
# ---------------------------------------------------------------------------


def test_prose_writer_prompt_carries_the_requirements() -> None:
    provider = FakeProvider(FakeProviderConfig(
        structured_response={"content": "正文", "word_count": 2, "paragraph_count": 1}
    ))
    agent = ProseWriterAgent(provider=provider, model_id="fake/model")
    agent.write_prose(
        context_packet="上下文",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "目标", "reader_pull": {}},
        pacing_plan={}, foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
        creative_requirements=render_creative_requirements({"pov_mode": "first", "hook_required": False}),
    )
    prompt = provider.calls[-1].messages[0]["content"]
    assert "第一人称" in prompt
    assert "章末钩子：不强制" in prompt
    # 占位符必须被替换掉，而不是原样留在 prompt 里。
    assert "{{creative_requirements}}" not in prompt


def test_prose_writer_without_requirements_says_so() -> None:
    provider = FakeProvider(FakeProviderConfig(
        structured_response={"content": "正文", "word_count": 2, "paragraph_count": 1}
    ))
    ProseWriterAgent(provider=provider, model_id="fake/model").write_prose(
        context_packet="上下文",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "目标", "reader_pull": {}},
        pacing_plan={}, foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
    )
    assert "没有设置题材" in provider.calls[-1].messages[0]["content"]


# ---------------------------------------------------------------------------
# 节点 → 适配器
# ---------------------------------------------------------------------------


class _CapturingWriter:
    def __init__(self) -> None:
        self.contexts: list[dict[str, Any]] = []

    def write(self, *, context: dict[str, Any], job_id: str, node_name: str) -> str:
        self.contexts.append(context)
        return "正文。"


class _NoCancel:
    def check(self, job_id: str) -> None:
        return None


def test_write_prose_node_renders_requirements_from_payload() -> None:
    """节点从 payload 渲染（生产路径的 intent_request 是 {operation, payload} 形状）。"""
    from workflows.nodes import make_write_prose

    writer = _CapturingWriter()
    node = make_write_prose(writer, _NoCancel())
    state = ChapterWorkflowState(
        job_id="job-1", project_id="p", thread_id="t", context_packet_id="packet-1",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "目标"},
        intent_request={"operation": "chapter_generate", "payload": {
            "pov_mode": "third_omniscient", "hook_required": True,
        }},
    )
    node(state)

    requirements = writer.contexts[-1]["creative_requirements"]
    assert "全知" in requirements
    assert "必须有" in requirements


# ---------------------------------------------------------------------------
# 规划 Crew
# ---------------------------------------------------------------------------


def test_planning_crew_members_see_the_requirements(monkeypatch: pytest.MonkeyPatch) -> None:
    """场景数与章末钩子正是蓝图要决定的东西：规划不知道就排不对。"""
    import workflows.adapters as adapters_module
    from workflows.adapters import PlanningCrewAdapter

    captured: dict[str, Any] = {}

    class _Crew:
        def kickoff(self) -> Any:
            raise RuntimeError("只看任务描述")

    def fake_build(*, llms, task_descriptions, expected_output):
        captured["descriptions"] = task_descriptions
        return _Crew()

    monkeypatch.setattr(adapters_module, "build_planning_crew", fake_build)
    adapter = PlanningCrewAdapter(lambda **kwargs: object(), bridge=None)
    with pytest.raises(Exception):
        adapter.plan_chapter(
            context={
                "context_packet_id": None,
                "intent_request": {"operation": "chapter_generate", "payload": {
                    "scenes_per_chapter_min": 2, "scenes_per_chapter_max": 3, "hook_required": True,
                }},
            },
            job_id="job-1", node_name="plan_chapter",
        )

    assert captured["descriptions"]
    for description in captured["descriptions"].values():
        assert "2 到 3 个场景" in description
        assert "章末钩子：必须有" in description
