"""整章正文的输出额度：按目标字数计算、模型上限不够时在请求前失败、生成前预检。

断言的是**线上真正收到的请求体**（`max_tokens`）或「根本没有发出请求」，
不只断言 Agent 的 state：额度算对了却没进请求体，是这类缺陷最常见的样子。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from agents.prose_writer import ProseWriterAgent
from providers.litellm_provider import LiteLLMProvider
from utils.prose_budget import (
    DEFAULT_PROSE_TOKENS,
    THINKING_TOKEN_RESERVE,
    TOKENS_PER_HAN_CHAR,
    prose_token_budget,
    tokens_for_words,
)
from utils.tokens import DEFAULT_ESTIMATOR

PROSE = "　　林舟把海图压在灯下，潮水正在退。\n\n　　他数了三遍礁石。"


def _reply(text: str = PROSE) -> dict[str, Any]:
    return {"id": "c", "object": "chat.completion", "created": 0, "model": "synthetic",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}}


def _writer(sink: list[dict], *, ceiling: int | None = None) -> ProseWriterAgent:
    def handler(request: httpx.Request) -> httpx.Response:
        sink.append(json.loads(request.content))
        return httpx.Response(200, json=_reply())

    provider = LiteLLMProvider(provider_type="openai_compatible", base_url="http://127.0.0.1:19999",
                               api_key="synthetic-key", transport=httpx.MockTransport(handler))
    return ProseWriterAgent(provider=provider, model_id="openai_compatible/synthetic",
                            model_max_output_tokens=ceiling, max_attempts=3)


def _write(agent: ProseWriterAgent, target: int | None, tolerance: float | None = None):
    return agent.write_prose(
        context_packet="合成背景", chapter_blueprint={"scene_list": []}, pacing_plan={},
        foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
        chapter_target_words=target, chapter_word_tolerance=tolerance,
    )


class TestCoefficient:
    def test_han_coefficient_is_not_below_the_estimator_on_the_prompt_example(self) -> None:
        """系数从现有估算器推出：不能低于 v1 正例正文的实测比值。

        估算器或样本改了而系数没跟上，这里会红——系数不会悄悄变成拍脑袋的数字。
        """
        text = (Path(__file__).resolve().parents[1] / "prompts/prose_writer/v1.md").read_text(encoding="utf-8")
        block = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
        content = json.loads(block.group(1))["content"]
        han = len(re.findall(r"[一-鿿]", content))
        measured = DEFAULT_ESTIMATOR.estimate_without_overhead(content) / han
        assert TOKENS_PER_HAN_CHAR >= measured
        # 也不能高出太多：高到一倍以上就是在掩盖别的问题，不是「保守」。
        assert TOKENS_PER_HAN_CHAR < measured * 1.2

    def test_budget_from_target_words(self) -> None:
        budget = prose_token_budget(3000, 0.2)
        assert budget.upper_words == 3600
        assert budget.body_tokens == tokens_for_words(3600)
        assert budget.preferred_tokens == budget.body_tokens + THINKING_TOKEN_RESERVE

    @pytest.mark.parametrize("target", [None, 0])
    def test_no_target_keeps_previous_preference(self, target) -> None:
        budget = prose_token_budget(target, 0.2)
        assert budget.upper_words is None
        assert budget.preferred_tokens == DEFAULT_PROSE_TOKENS == 8192


class TestRequestedTokens:
    def test_without_target_requests_the_previous_8192(self) -> None:
        sink: list[dict] = []
        result = _write(_writer(sink), None)
        assert result.output is not None, result.error_detail
        assert [body["max_tokens"] for body in sink] == [8192]

    def test_with_target_requests_body_plus_thinking_reserve(self) -> None:
        sink: list[dict] = []
        _write(_writer(sink), 3000, 0.2)
        assert sink[0]["max_tokens"] == prose_token_budget(3000, 0.2).preferred_tokens

    def test_model_without_declared_ceiling_is_not_guessed(self) -> None:
        """模型上限未填：原样用偏好值，不猜一个上限去夹。"""
        sink: list[dict] = []
        _write(_writer(sink, ceiling=None), 20000, 0.2)
        assert sink[0]["max_tokens"] == prose_token_budget(20000, 0.2).preferred_tokens

    def test_ceiling_enough_for_body_but_not_reserve_still_sends(self, caplog) -> None:
        budget = prose_token_budget(3000, 0.2)
        ceiling = budget.body_tokens + 100
        sink: list[dict] = []
        with caplog.at_level("INFO", logger="agents.prose_writer"):
            _write(_writer(sink, ceiling=ceiling), 3000, 0.2)
        # 合成正文远低于目标字数，Agent 会重试；这里只关心发出去的额度。
        assert sink and all(body["max_tokens"] == ceiling for body in sink)
        assert "思考预留" in caplog.text

    def test_ceiling_below_body_fails_before_any_request(self) -> None:
        budget = prose_token_budget(3000, 0.2)
        sink: list[dict] = []
        result = _write(_writer(sink, ceiling=budget.body_tokens - 1), 3000, 0.2)
        assert sink == [], "上限放不下正文时不得发出请求"
        assert result.output is None
        assert result.retry_count == 0, "放不下就是放不下，不重试"
        assert result.error_type == "provider_invalid_request"
        for fragment in ("3000", str(budget.body_tokens), str(budget.body_tokens - 1),
                         "输出上限更高的模型", "调低本章的目标字数"):
            assert fragment in result.error_detail


class _Gate:
    def __init__(self, ceiling: int | None) -> None:
        self.ceiling = ceiling
        self.asked: list[str] = []

    def assert_ready_for(self, agent_ids: list[str]) -> None:
        pass

    def output_limit_for(self, agent_id: str) -> int | None:
        self.asked.append(agent_id)
        return self.ceiling


class _Executor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def start_operation(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    def update_blueprint(self, **kwargs: Any) -> dict:
        return kwargs["blueprint"]


@pytest.fixture
def generate(temp_data_dir: Path):
    """经 HTTP 入口启动整章生成，返回 (调用函数, 执行器)。"""
    from fastapi.testclient import TestClient

    from database.repositories import ChapterRepository, JobRepository, ProjectRepository
    from main import create_app, generate_launch_token
    from services.chapter_operations_service import ChapterOperationsService
    from utils.auth import TOKEN_HEADER
    from utils.paths import RuntimePaths

    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        client.headers.update({TOKEN_HEADER: token})
        project = client.post("/api/projects", json={"title": "额度预检"}).json()
        volume = client.post(f"/api/projects/{project['project_id']}/volumes", json={"title": "卷一"}).json()
        chapter = client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "章一"}).json()
        executor = _Executor()

        def start(gate: _Gate, params: dict | None = None):
            db = app.state.db
            app.state.chapter_operations_service = ChapterOperationsService(
                chapter_repo=ChapterRepository(db), project_repo=ProjectRepository(db),
                job_repo=JobRepository(db), job_store=app.state.job_store,
                executor=executor, generation_readiness_gate=gate,
            )
            body: dict[str, Any] = {"project_id": project["project_id"]}
            if params is not None:
                body["generation_params"] = params
            return client.post(f"/api/chapters/{chapter['chapter_id']}/generate", json=body)

        yield start, executor


class TestPreflight:
    PARAMS = {"candidate_count": 1, "revision_max_rounds": 0,
              "chapter_target_words": 3000, "chapter_word_tolerance": 0.2}

    def test_too_small_ceiling_is_rejected_before_the_job_starts(self, generate) -> None:
        start, executor = generate
        budget = prose_token_budget(3000, 0.2)
        gate = _Gate(budget.body_tokens - 1)
        response = start(gate, self.PARAMS)
        assert response.status_code == 503
        assert "调低本章的目标字数" in response.json()["detail"]
        assert gate.asked == ["prose_writer"]
        assert executor.calls == [], "预检失败不得启动任务（否则规划的钱已经花了）"

    def test_wizard_override_is_what_gets_checked(self, generate) -> None:
        """读的是合并覆盖之后的 payload：本次调低目标字数就能放行。"""
        start, executor = generate
        gate = _Gate(prose_token_budget(3000, 0.2).body_tokens - 1)
        response = start(gate, {**self.PARAMS, "chapter_target_words": 1500})
        assert response.status_code == 202, response.text
        assert len(executor.calls) == 1

    @pytest.mark.parametrize("ceiling", [None, 200000])
    def test_unknown_or_large_ceiling_passes(self, generate, ceiling) -> None:
        start, executor = generate
        assert start(_Gate(ceiling), self.PARAMS).status_code == 202
        assert len(executor.calls) == 1

    def test_production_resolver_provides_the_limit_query(self) -> None:
        """预检对没有 `output_limit_for` 的就绪门不拦（测试替身、旧实现）。

        所以生产就绪门必须真有这个方法：改名或删掉不会报错，只会让预检静默失效。
        """
        from models.resolver import ModelResolver

        assert callable(getattr(ModelResolver, "output_limit_for", None))
