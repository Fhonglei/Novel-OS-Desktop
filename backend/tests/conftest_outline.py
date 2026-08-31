"""W18 大纲测试的共享构件。

放在独立模块而不是 conftest.py，与 `conftest_db.py` 同一理由：这些是被
多个测试文件显式导入的构造函数，写成 fixture 反而绕。

收敛的是三处重复：
1. `OutlineDirectorService` 的六个依赖手工组装；
2. Fake Provider / Fake Agent 的构造；
3. 「创建提案 → 用户确认 → 应用」这条三步流程。

注入点只有 Provider 一个（`app.state.outline_director_provider`），
与生产路径完全一致——测试不绕过 `_director_service` 的 503 判定。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from agents.envelope import AgentEnvelope, AgentRunStatus
from database.connection import Database
from database.repositories import BibleRepository, ChapterRepository, ProjectRepository
from database.state_manager import StateManager
from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    TokenUsage,
)
from schemas.outline import (
    NarrativeLineLinkInput,
    OutlineDraft,
    OutlinePatch,
    OutlinePatchItem,
    OutlinePatchOperation,
)
from services.narrative_line_service import NarrativeLineService
from services.outline_director_service import OutlineDirectorService
from services.outline_service import OutlineService


class ScriptedOutlineProvider(ModelProvider):
    """按脚本返回 OutlinePatch JSON 的 Provider。不发任何网络请求。

    直接实现 `ModelProvider` 而不是复用 `providers.fake.FakeProvider`：
    滚动更新的测试需要按调用序返回不同的 Patch（例如第一次给越界范围、
    第二次给合规范围），而 FakeProvider 的 `structured_response` 是单一值。
    """

    provider_type = "fake"

    def __init__(self, patches: list[dict[str, Any]] | dict[str, Any]) -> None:
        self._patches = patches if isinstance(patches, list) else [patches]
        self.calls: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.calls.append(request)
        index = min(len(self.calls) - 1, len(self._patches) - 1)
        return CompletionResponse(
            text=json.dumps(self._patches[index], ensure_ascii=False),
            model_name=request.model_name,
            usage=TokenUsage(input_tokens=10, output_tokens=20),
        )

    async def stream_complete(self, request: CompletionRequest, usage_sink=None):  # pragma: no cover
        response = await self.complete(request)
        yield response.text
        if usage_sink is not None:
            usage_sink(response.usage)

    async def test_connection(self) -> dict[str, Any]:  # pragma: no cover
        return {"ok": True, "models": ["test-model"], "latency_ms": 1}


class FakeDirectorAgent:
    """直接返回预置信封的 Agent 替身，跳过 prompt 与 Provider。

    用于只关心服务层编排的测试。要验证 prompt / 重试 / Provider 归因时
    用 `ScriptedOutlineProvider` 配真实的 `OutlineDirectorAgent`。
    """

    def __init__(self, patch: OutlinePatch | None, *, status: AgentRunStatus = AgentRunStatus.OK,
                 error_detail: str | None = None) -> None:
        self.patch = patch
        self.status = status
        self.error_detail = error_detail
        self.tasks: list[Any] = []
        self.contexts: list[str] = []
        self.alerts: list[Any] = []

    def run(self, task, *, context_packet, stall_alerts, job_id, node_name):
        self.tasks.append(task)
        self.contexts.append(context_packet)
        self.alerts.append(stall_alerts)
        return AgentEnvelope(
            job_id=job_id,
            node_name=node_name,
            capability_slot="planning_reasoning",
            agent_id="outline_director",
            prompt_version="v1",
            model_id="fake/test-model",
            input_packet_hash="test-hash",
            output=self.patch,
            status=self.status,
            error_detail=self.error_detail,
        )


class ContextStub:
    """ContextBuilder 替身。candidate 不会出现在里面，因为它什么都不查。"""

    def __init__(self, rendered: str = "## 已确认设定\n主角不能提前暴露身份") -> None:
        self.calls: list[dict[str, Any]] = []
        self._rendered = rendered

    def build_for_chat(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(render=lambda: self._rendered)


def make_outline_service(db: Database) -> tuple[OutlineService, StateManager]:
    state = StateManager(db)
    return OutlineService(BibleRepository(db), state, ChapterRepository(db)), state


def make_line_service(db: Database, *, writable: bool = True) -> NarrativeLineService:
    return NarrativeLineService(
        BibleRepository(db), ChapterRepository(db),
        StateManager(db) if writable else None,
    )


def make_director_service(
    db: Database, agent: Any, *, context: ContextStub | None = None
) -> OutlineDirectorService:
    """组装编排服务。依赖与生产路径 `_director_service` 一一对应。"""
    return OutlineDirectorService(
        agent=agent,
        outline_service=make_outline_service(db)[0],
        narrative_line_service=make_line_service(db),
        project_repo=ProjectRepository(db),
        bible_repo=BibleRepository(db),
        chapter_repo=ChapterRepository(db),
        context_builder=context or ContextStub(),
    )


def create_outline_patch(
    project_id: str,
    *,
    patch_id: str = "patch-w18",
    level: str = "near_term",
    name: str = "近纲",
    content: str = "立住主角处境",
    covers: tuple[int, int] | None = (1, 5),
    volume_number: int | None = None,
    status: str = "plan",
    line_ids: list[str] | None = None,
    reason: str = "W18 测试",
) -> OutlinePatch:
    draft = OutlineDraft(
        level=level, name=name, content=content,
        covers_from=covers[0] if covers else None,
        covers_to=covers[1] if covers else None,
        volume_number=volume_number,
        narrative_lines=[NarrativeLineLinkInput(line_asset_id=i) for i in (line_ids or [])],
    )
    item = OutlinePatchItem(
        operation=OutlinePatchOperation.CREATE, draft=draft, target_status=status
    )
    return OutlinePatch(patch_id=patch_id, project_id=project_id, items=[item], reason=reason)


def update_outline_patch(
    project_id: str,
    asset_id: str,
    *,
    expected_revision: int,
    patch_id: str = "patch-w18-update",
    name: str = "近纲（滚动更新）",
    content: str = "按已写内容重排未写章节",
    covers: tuple[int, int] = (1, 5),
    status: str = "plan",
    line_ids: list[str] | None = None,
    reason: str = "滚动更新近纲",
) -> OutlinePatch:
    draft = OutlineDraft(
        level="near_term", name=name, content=content,
        covers_from=covers[0], covers_to=covers[1],
        narrative_lines=[NarrativeLineLinkInput(line_asset_id=i) for i in (line_ids or [])],
    )
    item = OutlinePatchItem(
        operation=OutlinePatchOperation.UPDATE, draft=draft, asset_id=asset_id,
        expected_revision=expected_revision, target_status=status,
    )
    return OutlinePatch(patch_id=patch_id, project_id=project_id, items=[item], reason=reason)


def apply_now(service: OutlineService, state: StateManager, patch: OutlinePatch) -> list[str]:
    """创建提案 → 用户确认 → 应用。返回资产 id 列表。

    刻意保留三步：省掉任何一步都会绕过确认闸门，而那正是被测的性质。
    """
    request_id = service.create_proposal(patch).patch.request_id
    state.confirm_action_request(request_id)
    return service.apply_confirmed_proposal(request_id)


def patch_payload(
    project_id: str,
    *,
    patch_id: str = "patch-w18-agent",
    level: str = "near_term",
    covers: tuple[int, int] | None = (1, 5),
    volume_number: int | None = None,
    operation: str = "create",
    asset_id: str | None = None,
    expected_revision: int | None = None,
    status: str = "plan",
    line_ids: list[str] | None = None,
    reason: str = "W18 Agent 输出",
) -> dict[str, Any]:
    """给 `ScriptedOutlineProvider` 用的原始 JSON 载荷。"""
    draft: dict[str, Any] = {
        "level": level,
        "name": "卷纲" if level == "volume" else "近纲",
        "content": "从处境到转折。",
        "beats": ["确立处境", "形成转折"],
        "narrative_lines": [{"line_asset_id": i, "role": "advance"} for i in (line_ids or [])],
    }
    if covers is not None:
        draft["covers_from"], draft["covers_to"] = covers
    if volume_number is not None:
        draft["volume_number"] = volume_number
    item: dict[str, Any] = {"operation": operation, "draft": draft, "target_status": status}
    if asset_id is not None:
        item["asset_id"] = asset_id
    if expected_revision is not None:
        item["expected_revision"] = expected_revision
    return {
        "patch_id": patch_id,
        "project_id": project_id,
        "items": [item],
        "reason": reason,
        "requires_user_confirm": True,
    }
