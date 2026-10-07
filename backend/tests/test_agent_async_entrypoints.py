"""在已有事件循环中走真实 Agent 入口，覆盖桥执行器初始化和复用。"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading

import pytest

from providers.base import CompletionResponse, ProviderError, ProviderErrorType, TokenUsage


WRITING_INPUT = {
    "context_packet": "已确认：甲在门前。", "chapter_blueprint": {}, "pacing_plan": {},
    "foreshadow_plan": {}, "character_constraints": [], "worldbuilding_constraints": [],
}
REVIEW_INPUT = {"prose_draft": "甲乙。", "context_packet": "无新增设定。", "chapter_blueprint": {}}
PROSE_OUTPUT = {"content": "甲推开门。", "word_count": 4, "paragraph_count": 1}
REVIEW_OUTPUT = {"perspective": "reader", "findings": [], "truth_events": [], "summary": "未发现问题。"}
ENTRYPOINTS = [
    ("prose_writer", "ProseWriterAgent", "write_prose", WRITING_INPUT, PROSE_OUTPUT),
    ("prose_continuer", "ProseContinuerAgent", "continue_prose",
     {"preceding_text": "甲站在门前。", "context_packet": "无新增设定。", "chapter_goal": "进门", "instruction": "续写动作"}, PROSE_OUTPUT),
    ("memory_extractor", "MemoryExtractorAgent", "extract",
     {"chapter_text": "甲乙。", "chapter_label": "第一章", "known_entities": "无新增实体。"},
     {"adds": [], "updates": [], "removes": [], "conflicts": []}),
    ("reviewers", "ReviewerReaderAgent", "run_review", REVIEW_INPUT, REVIEW_OUTPUT),
    ("reviewers", "ReviewerProfessionalAgent", "run_review", REVIEW_INPUT,
     {**REVIEW_OUTPUT, "perspective": "professional"}),
    ("reviewers", "ReviewerEditorAgent", "run_review", REVIEW_INPUT,
     {**REVIEW_OUTPUT, "perspective": "editor"}),
    ("draft_revisor", "DraftRevisorAgent", "revise_draft",
     {"prose_draft": "甲乙。", "findings": [], "chapter_blueprint": {}},
     {"patch_id": "patch-1", "target_finding_id": "finding-1", "original_text": "甲",
      "replacement_text": "丙", "start_offset": 0, "end_offset": 1, "reason": "修正称呼。"}),
    ("checkers", "ContinuityCheckerAgent", "run_check", REVIEW_INPUT,
     {**REVIEW_OUTPUT, "perspective": "continuity"}),
    ("checkers", "RedlineCheckerAgent", "run_check", REVIEW_INPUT,
     {**REVIEW_OUTPUT, "perspective": "redline"}),
]


class RecordingProvider:
    """仅代替上游响应，Agent、提示加载、公共异步桥及执行器都使用真实代码。"""

    def __init__(self, payload: dict, fails: bool):
        self.payload = payload
        self.fails = fails
        self.calls: list[dict] = []

    async def complete(self, request):
        self.calls.append({"thread_id": threading.get_ident(), "thread_name": threading.current_thread().name,
                           "loop": asyncio.get_running_loop(), "request": request})
        await asyncio.sleep(0)
        if self.fails:
            raise ProviderError(ProviderErrorType.AUTH_FAILED, "离线测试的预期鉴权失败。")
        return CompletionResponse(text=json.dumps(self.payload, ensure_ascii=False), model_name="unit-model",
                                  usage=TokenUsage(input_tokens=13, output_tokens=7))


@pytest.mark.parametrize("module_name,class_name,method_name,arguments,payload", ENTRYPOINTS,
                         ids=[item[1] for item in ENTRYPOINTS])
@pytest.mark.parametrize("fails", [False, True], ids=["success", "provider_error"])
def test_public_agent_entrypoint_inside_running_loop(monkeypatch, module_name, class_name, method_name, arguments, payload, fails):
    module = importlib.import_module("agents." + module_name)
    # 保留别的测试可能已持有的执行器，本用例只关闭自己创建的线程。
    monkeypatch.setattr(module, "_BRIDGE_EXECUTOR", None)
    provider = RecordingProvider(payload, fails)
    agent = getattr(module, class_name)(provider=provider, model_id="unit/unit-model", max_attempts=1)
    method = getattr(agent, method_name)
    current_thread = threading.get_ident()

    async def run_from_async_context():
        parent_loop = asyncio.get_running_loop()
        first = method(**arguments)
        executor = module._BRIDGE_EXECUTOR
        second = method(**arguments)
        assert module._BRIDGE_EXECUTOR is executor
        assert executor is not None
        return first, second, parent_loop

    try:
        first, second, parent_loop = asyncio.run(run_from_async_context())
        assert len(provider.calls) == 2
        assert len({call["thread_id"] for call in provider.calls}) == 1
        assert all(call["thread_id"] != current_thread for call in provider.calls)
        assert all(call["loop"] is not parent_loop and call["loop"].is_closed() for call in provider.calls)
        for result in (first, second):
            assert result.retry_count == 0
            if fails:
                assert result.status.value == "model_error"
                assert result.error_type == "provider_auth_failed"
                assert result.output is None
            else:
                assert result.status.value == "ok", result.error_detail
                assert result.output is not None
                assert (result.tokens_in, result.tokens_out) == (13, 7)
    finally:
        executor = module._BRIDGE_EXECUTOR
        if executor is not None:
            executor.shutdown(wait=True)
            module._BRIDGE_EXECUTOR = None
