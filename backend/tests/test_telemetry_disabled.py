"""遥测必须关闭的验证测试。

规格依据：第 9.8 节「必须有一条测试断言遥测未发出（mock OTLP exporter，
断言无调用）」，以及第 24.3 节验收清单「CrewAI 与 LangGraph 均未向外发送
任何遥测数据」。

测试分三层：
1. 环境变量层：断言三个开关在导入 crewai 之前已设好。
2. 判定逻辑层：直接调用 CrewAI 自己的 _is_telemetry_disabled()，断言返回 True。
3. 网络层：mock OTLP exporter 的 export 方法，实际构造并 kickoff 一个 Crew，
   断言 export 从未被调用。

第 3 层是真正有说服力的那一层：前两层只证明配置对了，
第 3 层证明配置确实阻断了出网行为。
"""

from __future__ import annotations

import os

import pytest


class TestTelemetryEnvVars:
    """第 1 层：环境变量。"""

    def test_crewai_telemetry_disabled(self) -> None:
        assert os.environ.get("CREWAI_DISABLE_TELEMETRY") == "true"

    def test_otel_sdk_disabled(self) -> None:
        assert os.environ.get("OTEL_SDK_DISABLED") == "true"

    def test_crewai_tracking_disabled(self) -> None:
        # vendor 源码 crewai_core/telemetry.py:226 还会读这个变量，
        # 规格只提了前两个，这里补齐第三个，不留缝隙。
        assert os.environ.get("CREWAI_DISABLE_TRACKING") == "true"

    @pytest.mark.parametrize(
        "var",
        [
            "LANGCHAIN_TRACING_V2",
            "LANGCHAIN_TRACING",
            "LANGSMITH_TRACING",
            "LANGSMITH_API_KEY",
            "LANGCHAIN_API_KEY",
            "LANGCHAIN_ENDPOINT",
            "LANGSMITH_ENDPOINT",
        ],
    )
    def test_no_langsmith_cloud_tracing(self, var: str) -> None:
        """规格 9.8：不设置任何 LangSmith / LangChain 云端追踪变量。"""
        assert os.environ.get(var) is None, f"{var} 不应被设置，它会开启云端追踪"


class TestCrewAITelemetryVerdict:
    """第 2 层：CrewAI 自己的判定逻辑。"""

    def test_crewai_reports_telemetry_disabled(self) -> None:
        """直接问 CrewAI：你觉得自己被禁用了吗。

        这条测试的价值在于「跟着上游走」：如果将来升级 CrewAI 时
        它改了判定用的环境变量名，这条会立刻失败，而不是静默恢复上报。
        """
        from crewai_core.telemetry import Telemetry

        assert Telemetry._is_telemetry_disabled() is True

    def test_telemetry_instance_does_not_execute(self) -> None:
        """实例化后 _should_execute_telemetry() 必须为 False。"""
        from crewai_core.telemetry import Telemetry

        telemetry = Telemetry()
        assert telemetry._should_execute_telemetry() is False


class TestNoOutboundTelemetry:
    """第 3 层：网络层。mock exporter，断言零调用。"""

    def test_otlp_exporter_never_called_on_crew_kickoff(self, monkeypatch) -> None:
        """构造并运行一个真实 Crew，断言 OTLP exporter 的 export 从未被调用。

        这里不 mock CrewAI 自己的代码，只 mock 最外层的 OTLPSpanExporter.export，
        也就是真正会发 HTTP 请求的那个方法。这样测的是端到端行为，
        而不是「我相信配置生效了」。
        """
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        export_calls: list[object] = []

        def _record_export(self, spans, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            export_calls.append(spans)
            raise AssertionError(
                "OTLPSpanExporter.export 被调用了，说明遥测没有真正关闭。"
                "检查 backend/main.py 顶部的环境变量是否在 import crewai 之前设置。"
            )

        monkeypatch.setattr(OTLPSpanExporter, "export", _record_export)

        from crewai import Agent, Crew, Process, Task

        from tests.support.fake_llm import FakeCrewLLM

        # 规格 9.7 的约束在这里同时体现：memory=False、无 knowledge_sources、
        # 无 tools、Process.sequential、llm 显式注入。
        agent = Agent(
            role="测试角色",
            goal="验证遥测未发出",
            backstory="这是一个只在测试中存在的最小 Agent。",
            llm=FakeCrewLLM(),
            verbose=False,
            allow_delegation=False,
        )
        task = Task(
            description="返回一句固定文本即可。",
            expected_output="一句固定文本。",
            agent=agent,
        )
        crew = Crew(
            agents=[agent],
            tasks=[task],
            process=Process.sequential,
            memory=False,
            verbose=False,
        )

        crew.kickoff()

        assert export_calls == [], "遥测 exporter 不应被调用"


class TestCrewTracingDisabled:
    """第 4 层：Crew 自己那条 tracing 通道。

    与上面三层不是同一件事。上面关的是 OpenTelemetry（`CREWAI_DISABLE_TELEMETRY`
    那一套）；CrewAI 另有一个 tracing 特性，经 `crewai.plus_api.PlusAPI` 把
    Task description 与 Agent 输出成批 POST 到 CrewAI Enterprise。

    本项目的 Task description 里嵌着 ContextPacket 的渲染结果，也就是用户的
    正文与设定。所以这条通道必须与遥测一样被钉死（规格 9.8、19.4）。

    判据取 `should_enable_tracing`——它是 CrewAI 自己的「要不要开」单一真相源，
    断言它对我们构造出的每个 Crew 都返回 False，比检查某个环境变量更贴近行为。
    """

    def test_every_crew_factory_disables_tracing(self) -> None:
        """三个 Crew 工厂产出的 Crew 都必须 tracing=False。

        为什么不能靠默认值：默认是 None，含义是「去查环境变量与同意文件」，
        而同意文件的判据是 `data.get("trace_consent", False) is not False`
        ——文件里出现一个 null 就被判成同意。`tracing=False` 是
        `should_enable_tracing` 的第一优先级覆盖，不经过那段判断。
        """
        from crewai.events.listeners.tracing.utils import should_enable_tracing

        from tests.support.fake_llm import FakeCrewLLM
        from workflows.crews.editorial_review_crew import (
            EDITORIAL_REVIEW_MEMBERS,
            build_editorial_review_crew,
        )
        from workflows.crews.planning_crew import (
            PLANNING_CREW_MEMBERS,
            build_planning_crew,
        )

        planning = build_planning_crew(
            llms={m.agent_id: FakeCrewLLM() for m in PLANNING_CREW_MEMBERS},
            task_descriptions={m.agent_id: "测试用描述。" for m in PLANNING_CREW_MEMBERS},
            expected_output="一个 JSON 对象。",
        )
        editorial = build_editorial_review_crew(
            llms={m.agent_id: FakeCrewLLM() for m in EDITORIAL_REVIEW_MEMBERS},
            context={"chapter_text": "测试正文。"},
        )

        for name, crew in (("Planning Crew", planning), ("Editorial Review Crew", editorial)):
            assert crew.tracing is False, (
                f"{name} 没有显式设 tracing=False。"
                "它会把 Task description（内含用户正文与设定）POST 到 CrewAI Enterprise。"
            )
            assert should_enable_tracing(override=crew.tracing) is False, (
                f"{name} 的 tracing 判定结果不是 False。"
            )

    def test_roundtable_crew_disables_tracing(self) -> None:
        """圆桌 Crew 单独一条：它的装配参数与上面两个不同源。"""
        import inspect

        from workflows.crews import roundtable_crew

        source = inspect.getsource(roundtable_crew)
        assert "tracing=False" in source, (
            "roundtable_crew 没有显式设 tracing=False。"
            "圆桌讨论的 Task description 里同样有用户的设定内容。"
        )
