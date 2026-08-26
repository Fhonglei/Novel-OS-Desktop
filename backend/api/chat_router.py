"""AI Studio 对话 API。

规格依据：第 26.4 节（8 个接口）、第 4 章（两个模式历史独立）、
第 18.2 节（对话流程）、第 4.3 节（10 类操作需确认）。

本阶段落地：

    POST   /api/chat/sessions                   新建会话（chat/create 模式）
    GET    /api/chat/sessions                   列出会话
    DELETE /api/chat/sessions/{id}              清空某模式历史
    GET    /api/chat/sessions/{id}/messages     取消息历史
    POST   /api/chat/sessions/{id}/messages     发送消息
    GET    /api/chat/sessions/{id}/stream       SSE 流式接收回复
    POST   /api/chat/intent                     调试：只跑意图分类
    POST   /api/chat/actions/{action_type}      执行 Action Card
    GET    /api/chat/coldstart/{project_id}     冷启动 8 步检测与引导（规格 29.1）

## POST messages 的 job_id 张力

规格 26 首段：「所有耗时接口返回 job_id，前端用 SSE 或 WebSocket 订阅进度。」
规格 26.4 第 5 条：POST messages 返回 job_id。

但 Phase 5 的 `jobs` 表 `thread_id NOT NULL UNIQUE` 属 LangGraph（Phase 7），
当前无 job 写入路径。且意图分发在 Phase 5 是秒级（mock Agent），不算耗时。

**Phase 5 设计决定**：POST messages **同步执行**并立即返回完整响应
（含 message_id / intent / content / cards），不创建 job 行。
SSE stream 接口用 fake 分段推送已生成文本（Phase 5 无真实模型流）。

Phase 7 接入真实模型后可改为异步 + job + 真实流式。

## 分层约束

router 只做参数校验、调用 service、拼响应。
不直接 import database，不直接调 Repository。
架构守卫（test_architecture_guards.py）必须继续全绿。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from database.connection import Database
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    ChatRepository,
    ProjectRepository,
)
from database.state_manager import CanonWriteError, StateManager
from models.resolver import ModelResolutionError
from schemas.chat import IntentResult
from services.chat_agent_factory import ChatAgentFactory
from services.chat_action_service import ChatActionService
from services.chat_service import AgentNotConfiguredError, ChatService
from services.coldstart_service import (
    ColdstartProjectNotFoundError,
    ColdstartService,
)

logger = logging.getLogger(__name__)


# ========================================================================
# DTO
# ========================================================================


class SessionCreateRequest(BaseModel):
    project_id: str = Field(min_length=1)
    mode: str = Field(pattern="^(chat|create)$")


class SessionCreateResponse(BaseModel):
    session_id: str
    project_id: str
    mode: str
    created_at: str


class MessageSendRequest(BaseModel):
    content: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class MessageSendResponse(BaseModel):
    message_id: str
    intent: str
    confidence: float
    content: str
    cards: list[dict[str, Any]]
    needs_clarification: bool
    clarifying_question: str | None


class IntentDebugRequest(BaseModel):
    project_id: str = Field(min_length=1)
    user_input: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class ActionExecuteRequest(BaseModel):
    request_id: str = Field(min_length=1)


class ActionExecuteResponse(BaseModel):
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None


class ActionRejectRequest(BaseModel):
    reason: str = Field(default="用户拒绝")


# ========================================================================
# 依赖注入
# ========================================================================


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(status_code=503, detail="数据库未就绪")
    return database


def _chat_service(request: Request) -> ChatService:
    """每次请求构造 ChatService；模型只会在 Agent run 时才惰性解析。"""
    db = _db(request)
    secret_store = getattr(request.app.state, "secret_store", None)
    if secret_store is None:
        raise HTTPException(status_code=503, detail="密钥存储未就绪")
    injected_factory = getattr(request.app.state, "chat_agent_factory", None)
    return ChatService(
        db,
        StateManager(db),
        agent_factory=injected_factory or ChatAgentFactory(db, secret_store),
    )


def _chat_action_service(request: Request) -> ChatActionService:
    db = _db(request)
    return ChatActionService(db, StateManager(db))


def _state_manager(request: Request) -> StateManager:
    return StateManager(_db(request))


def _chat_repo(request: Request) -> ChatRepository:
    db = _db(request)
    return ChatRepository(db)


def _coldstart_service(request: Request) -> ColdstartService:
    """构造冷启动服务。

    三个 Repository 在这里组装：服务层不碰 Database，与 ChatQueryService
    同一纪律（规格最高原则 11、7.5 节）。
    """
    db = _db(request)
    return ColdstartService(
        project_repo=ProjectRepository(db),
        bible_repo=BibleRepository(db),
        chapter_repo=ChapterRepository(db),
    )


# ========================================================================
# 路由
# ========================================================================


def build_chat_router() -> APIRouter:
    router = APIRouter(prefix="/api/chat", tags=["chat"])

    # ========================================================================
    # 会话管理
    # ========================================================================

    @router.post("/sessions", response_model=SessionCreateResponse, status_code=201)
    def create_session(
        body: SessionCreateRequest, request: Request
    ) -> SessionCreateResponse:
        """新建会话（规格 26.4 接口 1）。

        mode 必须是 chat 或 create，两个模式历史独立（规格第 4 章）。
        """
        service = _chat_service(request)
        repo = _chat_repo(request)
        session_id = service.create_session(project_id=body.project_id, mode=body.mode)
        # 创建后立即查询完整会话信息
        session = repo.get_session(session_id=session_id)
        if not session:
            raise HTTPException(status_code=500, detail="会话创建后查询失败")
        return SessionCreateResponse(**session)

    @router.get("/sessions")
    def list_sessions(
        request: Request, project_id: str, mode: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """列出会话（规格 26.4 接口 2）。

        必须传 mode：两个模式历史独立，不存在「把两个模式一起查出来」的需求。
        """
        if mode not in ("chat", "create"):
            raise HTTPException(status_code=400, detail="mode 必须是 chat 或 create")
        repo = _chat_repo(request)
        return repo.list_sessions(project_id, mode=mode, limit=limit)

    @router.delete("/sessions/{session_id}")
    def delete_session(session_id: str, request: Request) -> dict[str, Any]:
        """删除某个会话（规格 26.4 接口 3）。

        删除会话本身及其消息和操作卡，操作请求保留为审计记录。
        """
        service = _chat_service(request)
        service.delete_session(session_id)
        return {"ok": True, "session_id": session_id}

    # ========================================================================
    # 消息收发
    # ========================================================================

    @router.get("/sessions/{session_id}/messages")
    def list_messages(
        session_id: str, request: Request, limit: int = 200, before_seq: int | None = None
    ) -> list[dict[str, Any]]:
        """取消息历史（规格 26.4 接口 4）。

        按 seq 升序返回（旧消息在前），before_seq 用于往前翻页。
        """
        repo = _chat_repo(request)
        messages = repo.list_messages(session_id, limit=limit, before_seq=before_seq)

        # 每条消息附带其操作卡
        for msg in messages:
            if msg["role"] == "assistant":
                msg["cards"] = repo.list_cards(msg["message_id"])
            else:
                msg["cards"] = []

        return messages

    @router.post("/sessions/{session_id}/messages", response_model=MessageSendResponse)
    def send_message(
        session_id: str, body: MessageSendRequest, request: Request
    ) -> MessageSendResponse:
        """发送消息（规格 26.4 接口 5）。

        Phase 5 设计决定：同步执行并立即返回完整响应，不创建 job 行。
        规格 26 首段说「耗时接口返回 job_id」，Phase 5 意图分发是秒级，
        不算耗时。Phase 7 接入真实模型后可改为异步 + job。

        SSE stream 接口（接口 6）用 fake 分段推送已生成文本。
        """
        service = _chat_service(request)
        repo = _chat_repo(request)

        # 获取 session 以验证存在性与取 project_id
        session = repo.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="会话不存在")

        try:
            result = service.handle_user_message(
                session_id=session_id,
                project_id=session["project_id"],
                user_input=body.content,
                tags=body.tags,
            )
        except (ModelResolutionError, AgentNotConfiguredError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return MessageSendResponse(**result)

    @router.get("/sessions/{session_id}/stream")
    async def stream_response(session_id: str, request: Request) -> StreamingResponse:
        """SSE 流式接收回复（规格 26.4 接口 6）。

        Phase 5 实现：取最后一条 assistant 消息，fake 分段推送（按空格切片）。
        Phase 7 接真实模型流时替换为订阅 job 的实时输出。

        SSE 事件格式：
        - event: data, data: {"type": "content", "text": "..."}
        - event: card, data: {"card": {...}}
        - event: done, data: {"message_id": "..."}
        - event: error, data: {"error": "..."}
        """
        repo = _chat_repo(request)
        # list_messages 按 seq ASC 排序，取最后 10 条然后取尾部
        messages = repo.list_messages(session_id, limit=10)
        if not messages:
            raise HTTPException(status_code=404, detail="会话无消息")

        last_msg = messages[-1]  # 现在是真正的最后一条
        if last_msg["role"] != "assistant":
            raise HTTPException(status_code=400, detail="最后一条不是 assistant 消息")

        async def event_generator():
            try:
                content = last_msg.get("content") or ""
                # fake 分段：按空格切，每段间隔 50ms
                chunks = content.split()
                for chunk in chunks:
                    yield f"event: data\ndata: {json.dumps({'type': 'content', 'text': chunk + ' '}, ensure_ascii=False)}\n\n"
                    await asyncio.sleep(0.05)

                # 推送卡片
                cards = repo.list_cards(last_msg["message_id"])
                for card in cards:
                    yield f"event: card\ndata: {json.dumps({'card': card}, ensure_ascii=False)}\n\n"

                # 终止事件
                yield f"event: done\ndata: {json.dumps({'message_id': last_msg['message_id']}, ensure_ascii=False)}\n\n"

            except Exception as exc:  # noqa: BLE001
                logger.exception("SSE 流推送失败")
                yield f"event: error\ndata: {json.dumps({'error': str(exc)}, ensure_ascii=False)}\n\n"

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    # ========================================================================
    # 调试接口
    # ========================================================================

    @router.post("/intent", response_model=IntentResult)
    def debug_intent(body: IntentDebugRequest, request: Request) -> IntentResult:
        """单独跑意图分类（规格 26.4 接口 7）。

        调试用途：不写 chat_messages，不建 action_request，只返回意图判定。
        """
        service = _chat_service(request)
        # 用一个临时会话（不落库）构建上下文
        from services.context_builder import ContextBuilder

        db = _db(request)
        context_builder = ContextBuilder(db)
        packet = context_builder.build_for_chat(
            project_id=body.project_id, tags=body.tags, persist=False
        )
        context_text = packet.render()

        try:
            intent_envelope = service._intent_agent.run(  # noqa: SLF001
                user_message=body.user_input,
                recent_turns="",  # 调试接口无历史
                context_packet=context_text,
            )
        except (ModelResolutionError, AgentNotConfiguredError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if intent_envelope.output is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "意图 Agent 连续三次调用后仍未返回有效结果："
                    f"{intent_envelope.error_detail or intent_envelope.error_type or '未知原因'}"
                ),
            )

        return intent_envelope.output

    # ========================================================================
    # 操作执行
    # ========================================================================

    @router.post("/actions/execute", response_model=ActionExecuteResponse)
    def execute_action(
        body: ActionExecuteRequest, request: Request
    ) -> ActionExecuteResponse:
        """执行 Action Card（规格 26.4 接口 8）。

        调用前必须先调 confirm_action(request_id)，status=confirmed 才能执行。
        """
        action_service = _chat_action_service(request)
        try:
            result = action_service.execute_action(body.request_id)
            return ActionExecuteResponse(status="completed", result=result)
        except ValueError as exc:
            return ActionExecuteResponse(status="failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("执行 action_request %s 失败", body.request_id)
            return ActionExecuteResponse(status="failed", error=f"执行失败：{exc}")

    @router.post("/actions/{request_id}/confirm")
    def confirm_action(request_id: str, request: Request) -> dict[str, Any]:
        """确认操作请求（前端点「确认」按钮时调用）。

        补充接口：规格 4.3 确认闸门需要两个端点（确认/拒绝），26.4 只列了
        执行接口本身。确认/拒绝是状态流转，落在 State Manager
        （state_manager.create_action_request 的文档同一分工），
        不经 ChatActionService —— 那一层只管「已确认后怎么执行」。
        """
        sm = _state_manager(request)
        try:
            sm.confirm_action_request(request_id)
        except CanonWriteError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "request_id": request_id, "status": "confirmed"}

    @router.post("/actions/{request_id}/reject")
    def reject_action(
        request_id: str, request: Request, body: ActionRejectRequest | None = None
    ) -> dict[str, Any]:
        """拒绝操作请求（前端点「拒绝」按钮时调用）。"""
        sm = _state_manager(request)
        reason = body.reason if body else "用户拒绝"
        try:
            sm.reject_action_request(request_id, reason=reason)
        except CanonWriteError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "request_id": request_id, "status": "rejected"}

    # ========================================================================
    # 冷启动引导（规格 29.1）
    # ========================================================================

    @router.get("/coldstart/{project_id}")
    def check_coldstart(project_id: str, request: Request) -> dict[str, Any]:
        """冷启动 8 步检测与引导（规格 29.1）。

        按顺序检测 8 步，返回第一个不满足的步骤与引导信息；8 步全过时返回
        `ready=True`。第 5、6 步属 Phase 6，第 7 步属 Phase 8，缺失时按规格
        29.1 末句返回结构化 `ui_hint`，由前端打开对应界面。

        **不返回 response_model。** 响应的可选字段（`ui_hint`、`skippable`、
        `phase`、`missing`）按步骤按需出现，钉死一个模型会把它们变成恒定的
        `null`，前端就得改成对空值的判断而不是「这个字段在不在」。
        """
        service = _coldstart_service(request)
        try:
            return service.check_and_guide(project_id)
        except ColdstartProjectNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return router
