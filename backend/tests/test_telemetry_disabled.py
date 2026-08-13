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
