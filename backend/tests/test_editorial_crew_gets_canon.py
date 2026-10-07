"""审校 Crew 必须真的拿到 ContextPacket 的**内容**，不是它的 id。

## 这里守的是什么

三个成员的 backstory 写着「只依据注入的正文和 ContextPacket」，而节点传下来的
`context` 里只有 `context_packet_id`。Crew 构造时对整个 context 做
`json.dumps`，于是模型收到的是那串 id——一个它没有任何办法解开的字符串
（Agent 不得访问数据库，最高原则 12 的同源约束）。

后果不是「审校变弱」，是提示词对模型说了假话：它被告知手里有 Canon，实际没有，
而 `Finding.category` 允许 `redline` / `fact` / `character` / `naming`，
全是必须有 Canon 才判得了的类别。一个被要求查事实一致性、手里却没有事实的
审校者只能凭空编——产出的是「看起来有依据的假意见」，比不审更糟。

规格 11.2 第 1 项要求红线「永远注入，不可裁剪」，而这条路径上它一次都没注入过。
（红线本身仍有专门的红线检测 Agent 走 `AgentCheckerAdapter` 把关，那条一直是
对的。所以这不是「红线失守」，是这三个成员在无据判断。）

## 为什么断言里要查关键词而不是查调用

「适配器调了 bridge」不等于「模型看得见设定」——中间还隔着 Crew 的
`json.dumps` 与任务描述拼装。这里一律断言**最终交给 Crew 的任务描述文本**里
有没有那几个设定词，也就是模型真正读到的东西。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from crewai.tasks.task_output import TaskOutput

from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS, build_editorial_review_crew
from workflows.editorial_adapter import EditorialReviewCrewAdapter

#: 只要出现在任务描述里就说明这条设定到了模型手上。
_REDLINE = "沈砚不得动用青岚宗禁术「焚魂」"
_WORLD_RULE = "离水面三丈即完全失效"


class _Packet:
    """最小 ContextPacket 替身。`render()` 是唯一产出注入文本的地方。"""

    def render(self) -> str:
        return f"## 红线与禁止项\n\n{_REDLINE}\n\n## 世界规则\n\n{_WORLD_RULE}"


class _Bridge:
    def __init__(self, packet: Any = None, error: Exception | None = None) -> None:
        self._packet = packet if packet is not None else _Packet()
        self._error = error
        self.calls: list[tuple[str, str]] = []

    def get(self, *, packet_id: str, project_id: str) -> Any:
        self.calls.append((packet_id, project_id))
        if self._error is not None:
            raise self._error
        return self._packet


class _Result:
    raw = json.dumps([], ensure_ascii=False)
    tasks_output = [
        TaskOutput(name=member.agent_id, agent=member.role, description=member.goal, raw="[]")
        for member in EDITORIAL_REVIEW_MEMBERS
    ]


class _CapturingCrew:
    """记下 build 时收到的 context，并返回空意见列表（合法结局）。"""

    def __init__(self) -> None:
        self.context: dict[str, Any] = {}

    def kickoff(self) -> _Result:
        return _Result()


@pytest.fixture
def captured() -> dict[str, Any]:
    return {}


def _adapter(captured: dict[str, Any], bridge: Any) -> EditorialReviewCrewAdapter:
    def builder(*, llms: dict[str, Any], context: dict[str, Any]) -> _CapturingCrew:
        captured["context"] = context
        # 真调一次生产的 Crew 构造，把任务描述也一并抓下来：适配器把内容放进
        # context 之后，还得由构造函数拼进任务描述，模型才看得见。这两步都要验。
        captured["descriptions"] = _task_descriptions(llms=llms, context=context)
        return _CapturingCrew()

    return EditorialReviewCrewAdapter(
        lambda **kwargs: object(), crew_builder=builder, bridge=bridge
    )


def _task_descriptions(*, llms: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """用真实构造函数装配一次，取出三条任务描述。

    `build_editorial_review_crew` 要求每个成员都有显式 LLM，缺一个就抛错——
    这里按成员清单补齐，不在测试里另抄一份 agent_id。
    """
    from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS

    # CrewAI 的 `Agent.llm` 只接字符串或 `BaseLLM`，给 `object()` 会被 Pydantic
    # 拒掉。这里用一个明显是假的模型名——本测试只看任务描述文本，不发请求。
    crew = build_editorial_review_crew(
        llms={member.agent_id: "stub/not-a-real-model" for member in EDITORIAL_REVIEW_MEMBERS},
        context=context,
    )
    return [str(task.description) for task in crew.tasks]


def _context() -> dict[str, Any]:
    return {
        "project_id": "project-1",
        "context_packet_id": "packet-1",
        "prose_draft": "夜里三点，河面上的雾还没散。",
        "chapter_blueprint": {"chapter_goal": "交出铜印。"},
    }


def test_packet_content_reaches_the_model(captured) -> None:
    """红线与世界规则必须出现在模型真正读到的任务描述里。"""
    bridge = _Bridge()
    _adapter(captured, bridge).review(
        context=_context(), job_id="job-1", node_name="review_editorial"
    )

    assert bridge.calls == [("packet-1", "project-1")], "适配器应当按 id 取一次包。"
    for description in captured["descriptions"]:
        assert _REDLINE in description, "红线没进任务描述——模型看不到它。"
        assert _WORLD_RULE in description, "世界规则没进任务描述。"


def test_packet_id_alone_is_not_enough(captured) -> None:
    """没有 bridge 时不能假装有设定，必须明确告知模型缺依据。

    这条正面钉住「降级要说出来」：静默降级会让模型继续以为手里有 Canon
    （backstory 那句话是写死的），于是产出看起来有依据的假意见。
    """
    _adapter(captured, None).review(
        context=_context(), job_id="job-1", node_name="review_editorial"
    )

    for description in captured["descriptions"]:
        assert "未能注入 ContextPacket" in description
        assert "不要给出 fact / redline / character / naming 类别的意见" in description


def test_bridge_failure_degrades_but_does_not_fail_generation(captured) -> None:
    """取包失败不能让整章生成挂掉，但要告知模型缺依据。

    审校是质量环节；因为取不到上下文而让用户已经等了几十秒的正文失败，
    代价比少一轮审校大。
    """
    bridge = _Bridge(error=RuntimeError("包不见了"))
    result = _adapter(captured, bridge).review(
        context=_context(), job_id="job-1", node_name="review_editorial"
    )

    assert result == []
    for description in captured["descriptions"]:
        assert "未能注入 ContextPacket" in description


def test_packet_is_a_text_block_not_escaped_json(captured) -> None:
    """包必须以文本块出现，不能被压成 JSON 里的转义串。

    `render()` 已按规格 11.2 的固定顺序加好中文小标题，正是为了让模型区分
    「这是红线」和「这是前情摘要」。`json.dumps` 会把换行压成 `\\n` 转义、
    标题混进一行，等于把那层结构又抹掉。
    """
    _adapter(captured, _Bridge()).review(
        context=_context(), job_id="job-1", node_name="review_editorial"
    )

    for description in captured["descriptions"]:
        assert "## 红线与禁止项" in description
        # 转义串的特征：字面的反斜杠 n 紧跟在标题后面。
        assert "## 红线与禁止项\\n" not in description


def test_planning_crew_members_get_canon() -> None:
    """策划 Crew 六个成员也必须拿到设定内容。

    这条与审校那条是同一个缺陷的两处：成员里「世界观」的职责是守护世界规则、
    「人物」是守角色认知边界，而它们原本只收到 `context_packet_id`。
    蓝图是正文写手的执行依据，一份违规的蓝图会直接变成违规的正文。
    """
    from workflows.adapters import PlanningCrewAdapter

    captured: dict[str, Any] = {}

    def fake_build(*, llms, task_descriptions, expected_output):
        captured["descriptions"] = task_descriptions
        return _CapturingCrew()

    adapter = PlanningCrewAdapter(lambda **kwargs: object(), bridge=_Bridge())
    # 蓝图校验会拒空结果，这里只关心任务描述，所以吞掉后续校验异常。
    import workflows.adapters as adapters_module

    original = adapters_module.build_planning_crew
    adapters_module.build_planning_crew = fake_build
    try:
        with pytest.raises(Exception):
            adapter.plan_chapter(
                context=_context(), job_id="job-1", node_name="plan_chapter"
            )
    finally:
        adapters_module.build_planning_crew = original

    assert captured["descriptions"], "没有抓到任务描述。"
    for description in captured["descriptions"].values():
        assert _REDLINE in description, "红线没进策划成员的任务描述。"
        assert _WORLD_RULE in description, "世界规则没进策划成员的任务描述。"


@pytest.mark.parametrize(
    ("adapter_name", "why"),
    [
        (
            "EditorialReviewCrewAdapter",
            "三个审校成员会只收到 context_packet_id 而不是包的内容",
        ),
        (
            "PlanningCrewAdapter",
            "六个策划成员会被要求守一份看不见的约束",
        ),
    ],
)
def test_main_passes_bridge_to_crew_adapters(adapter_name: str, why: str) -> None:
    """生产必须真的把 bridge 传进去。

    单测里适配器会取包，不足以说明生产在取——上一个版本的适配器根本不收这个
    参数，而所有单测都是绿的。所以静态查一次 `runtime/services.py` 的构造点。
    """
    source = (Path(__file__).resolve().parents[1] / "runtime/services.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name != adapter_name:
            continue
        assert any(kw.arg == "bridge" for kw in node.keywords), (
            f"runtime/services.py 构造 {adapter_name} 时没传 bridge，{why}。"
        )
        return

    pytest.fail(f"在 runtime/services.py 里找不到 {adapter_name} 的构造点。")
