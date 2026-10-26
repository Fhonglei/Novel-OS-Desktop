"""AI Studio 对话 API。

规格依据：第 26.4 节（8 个接口）、第 4 章（两个模式历史独立）、
第 18.2 节（对话流程）、第 4.3 节（10 类操作需确认）。

本阶段落地：

    POST   /api/chat/sessions                   新建会话（chat/create 模式）
    GET    /api/chat/sessions                   列出会话
    DELETE /api/chat/sessions/{id}              清空某模式历史
    GET    /api/chat/sessions/{id}/messages     取消息历史
    POST   /api/chat/sessions/{id}/messages     发送消息（同步返回完整回复）
    POST   /api/chat/sessions/{id}/stream       发送消息并 SSE 流式接收回复
    POST   /api/chat/messages/{id}/structure    把某条 AI 回复整理成设定提案卡
    POST   /api/chat/intent                     调试：只跑意图分类
    POST   /api/chat/actions/{action_type}      执行 Action Card
    GET    /api/chat/coldstart/{project_id}     冷启动 8 步检测与引导（规格 29.1）

## POST messages 的 job_id 张力

规格 26 首段：「所有耗时接口返回 job_id，前端用 SSE 或 WebSocket 订阅进度。」
规格 26.4 第 5 条：POST messages 返回 job_id。

但 Phase 5 的 `jobs` 表 `thread_id NOT NULL UNIQUE` 属 LangGraph（Phase 7），
当前无 job 写入路径。且意图分发在 Phase 5 是秒级（mock Agent），不算耗时。

**设计决定**：POST messages **同步执行**并立即返回完整响应
（含 message_id / intent / content / cards），不创建 job 行。

## stream 是 POST，而且自己收消息

原先 `GET /stream` 只是把**已经落库**的最后一条 assistant 消息重播一遍
（按空格切片，中文根本切不开，等于没切）。那个设计还直接导致了审计 P0-1：
前端先 `listMessages()` 拿到那条回复，又订阅重播把同样的内容累加一遍，
于是每条回复显示两次。

现在它是 `POST`：一次请求里完成「收下这句话 → 判意图 → 边生成边推」。
理由是流式的产物**在请求期间才存在** —— 先 POST 再 GET 订阅的话，中间
那段字没有任何地方存着，谁都拿不到。落库仍然发生在流的末尾，前端收到
`done` 后重拉历史，「服务端持久化历史是唯一来源」这条不变。

## 分层约束

router 只做参数校验、调用 service、拼响应。
不直接 import database，不直接调 Repository。
架构守卫（test_architecture_guards.py）必须继续全绿。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, UploadFile, File
from pathlib import Path
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, model_validator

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
from services.chat_service import (
    AgentCallFailedError,
    AgentNotConfiguredError,
    ChatService,
    ChatServiceError,
    ChatRequestError,
)
from services.chat_turn_control import ChatTurnControl
from services.workspace_agent import WorkspaceAgentGateway, WorkspaceAgentStore
from services.coldstart_service import (
    ColdstartProjectNotFoundError,
    ColdstartService,
)

logger = logging.getLogger(__name__)
_CHAT_TURNS = ChatTurnControl()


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

    #: 用户在输入框旁边选的档位：「回答」还是「写正文」。
    #:
    #: ## 为什么要单列一个字段
    #:
    #: 前端原先把它塞进 `tags` 里发过来（`intent:prose`），而 `tags` 的去向是
    #: `ContextBuilder.build_for_chat` → `LorebookRepository.find_by_tags` ——
    #: 那是**按标签检索设定条目**的通道。一个界面档位混在内容检索标签里，
    #: 只是因为没有 Lorebook 条目叫 `intent:prose` 才没造成错检索。
    #:
    #: 更要紧的是它到不了该到的地方：意图分发 Agent 收不到这个信号，于是用户
    #: 选了「写正文」再说一句话，写不写正文仍然全凭措辞碰运气 —— 一个看起来
    #: 能决定行为的控件其实决定不了任何事，比没有这个控件更糟。
    requested_action: Literal["answer", "prose"] | None = None

    #: 用户此刻在看哪一章。造审校卡、润色/重写卡、Canon 确认卡时必须有它——
    #: 那四张卡的契约都要求 `chapter_id`（min_length=1）。为空表示前端没有
    #: 当前章（刚建项目、或还没打开任何章节）。
    chapter_id: str | None = None

    #: 选区偏移，与 `findings.span_start`/`span_end` 同一套字符口径。
    #: 只有润色/重写两张卡要。两者必须同时给，单给一个造不出合法选区。
    span_start: int | None = Field(default=None, ge=0)
    span_end: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_span(self) -> MessageSendRequest:
        """选区要么都不给，要么给一对合法的。

        半个选区宁可当场拒收：让它进到造卡那一层，结果是造出一张
        `span_end <= span_start` 的卡，而那张卡要到用户点确认、执行时才报错。
        错误离成因越远越难查。
        """
        if (self.span_start is None) != (self.span_end is None):
            raise ValueError("选区必须同时给出起始与结束位置，只给一个无法定位。")
        if (
            self.span_start is not None
            and self.span_end is not None
            and self.span_end <= self.span_start
        ):
            raise ValueError(
                f"选区结束位置（{self.span_end}）必须大于起始位置（{self.span_start}）。"
            )
        return self


class MessageSendResponse(BaseModel):
    message_id: str
    intent: str
    confidence: float
    content: str
    cards: list[dict[str, Any]]
    needs_clarification: bool
    clarifying_question: str | None


class MessageStructureResponse(BaseModel):
    """「把这条回复整理成设定」的产物。

    刻意**不复用** `MessageSendResponse`：这条路径没有意图分发，`intent` 与
    `confidence` 填什么都是假的（填 `input_setting` 会让审计记录显示用户说过
    一句他没说的话）。字段少三个，但每个都成立。

    `cards` 与另外两条出口同形——参数在顶层，不带 `payload`
    （见 `ChatService._contract_shaped_cards`）。
    """

    message_id: str
    content: str
    cards: list[dict[str, Any]]


class AgenticMessageRequest(MessageSendRequest):
    """两种对话路径共用明确的作用范围与行为约束。"""

    turn_id: str = Field(default_factory=lambda: str(uuid4()), min_length=1, max_length=128)
    # 前端可以引用尚未保存的文字；这段文字只是本轮资料，绝不作为正式事实。
    selection_text: str | None = Field(default=None, max_length=100000)
    requested_action: Literal["answer", "prose", "execute"] | None = None


class WorkspaceDecisionRequest(BaseModel):
    approved: bool


class AgenticMessageResponse(BaseModel):
    """工具对话的产物。

    `stop_reason` 决定前端读哪些字段（取值见 `ToolLoopStop`）：

    | stop_reason | 前端要读 |
    | --- | --- |
    | `answered` | `content` |
    | `awaiting_confirmation` | `cards` |
    | `awaiting_answer` | `pending_question` + `pending_options` |
    | `max_rounds` | `content`，并提示答复可能不完整 |
    """

    message_id: str
    content: str
    cards: list[dict[str, Any]]
    stop_reason: str
    pending_question: str | None = None
    pending_options: list[dict[str, Any]] = Field(default_factory=list)
    #: 这次跑了几轮模型调用。给用户看「它查了几步」，也给排查成本用。
    rounds: int
    #: 用了哪些工具，按顺序。让「AI 到底看了什么」可见 —— 否则用户只能
    #: 凭回复内容猜它有没有真的查过设定。
    tools_used: list[str] = Field(default_factory=list)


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


class ActionEditRequest(BaseModel):
    changes: dict[str, Any]


class ActionConfirmRequest(BaseModel):
    selected_item_indices: list[int] = Field(min_length=1)
    expected_payload_hash: str = Field(min_length=64, max_length=64)


# ========================================================================
# 界面档位与检索标签的分离
# ========================================================================

#: 前端历史上用的档位标签前缀。新前端改发 `requested_action` 字段，
#: 这个前缀留作兼容 —— 桌面端与浏览器端可能版本不同步，旧前端发来的
#: `intent:prose` 不应该悄悄退化成「档位没生效」。
_ACTION_TAG_PREFIX = "intent:"

_ACTION_BY_TAG = {
    f"{_ACTION_TAG_PREFIX}answer": "answer",
    f"{_ACTION_TAG_PREFIX}prose": "prose",
}


def _action_from_tags(tags: list[str]) -> Literal["answer", "prose"] | None:
    """从旧前端的标签里取出档位。

    只认这两个已知值。多个都在时不猜 —— 返回 None 让意图分发按措辞判断，
    这比挑一个更诚实。
    """
    matched = {_ACTION_BY_TAG[tag] for tag in tags if tag in _ACTION_BY_TAG}
    if len(matched) != 1:
        return None
    action = matched.pop()
    return "prose" if action == "prose" else "answer"


def _lorebook_tags(tags: list[str]) -> list[str]:
    """滤掉界面档位，只留下真正用于 Lorebook 检索的标签。

    `tags` 的去向是 `find_by_tags`，那是内容检索。界面控件的值不该参与
    检索匹配 —— 现在没造成错检索只是因为碰巧没有条目叫 `intent:prose`，
    而「碰巧没撞上」不是设计。
    """
    return [tag for tag in tags if not tag.startswith(_ACTION_TAG_PREFIX)]


def _sse_frame(event: dict[str, Any]) -> str:
    """把服务层的事件字典编成一帧 SSE。

    服务层产出的是普通 dict，不认识 SSE —— 帧格式是传输层的事，混进服务层
    会让它没法被别的传输方式（WebSocket、测试直接迭代）复用。

    `ensure_ascii=False` 不是为了好看：SSE 帧按行分割，而 JSON 转义后的
    `\\uXXXX` 不含换行，两者都安全；但中文正文占三倍体积会让每帧变大三倍，
    逐字推送时这个开销是实打实的。
    """
    kind = event.get("type", "delta")
    if kind == "error":
        payload = {"error": event.get("message", "生成失败")}
    else:
        payload = {key: value for key, value in event.items() if key != "type"}
    return (
        f"event: {kind}\n"
        f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
    )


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
    """构造操作执行服务，并把两个下游服务从 `app.state` 接过来。

    取的是 `main.py` 在启动时装好的那两个实例，不在这里新造：`ChapterOperationsService`
    持有 job 执行器与就绪闸门，重新造一个会得到一个没有执行器的空壳——任务能排队
    但永远不会开始跑，而那种失败在界面上看起来就是「任务一直排队中」。

    取不到时**照样构造**，缺的能力在真正用到时报错（见 `_chapter_ops`）。
    在这里就 503 会把六类不需要它们的操作（提案、章节目标、Canon 界面）也一起
    挡掉，那是不必要的连带失败。
    """
    db = _db(request)
    return ChatActionService(
        db,
        StateManager(db),
        chapter_operations=getattr(request.app.state, "chapter_operations_service", None),
        postcommit=getattr(request.app.state, "postcommit_service", None),
    )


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

        要流式显示的调用方用同路径的 `POST .../stream`。这一条保留：
        测试、脚本与不关心逐字显示的调用方要的是「一次拿到完整结果」。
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
                tags=_lorebook_tags(body.tags),
                requested_action=body.requested_action or _action_from_tags(body.tags),
                chapter_id=body.chapter_id,
                span=(
                    (body.span_start, body.span_end)
                    if body.span_start is not None and body.span_end is not None
                    else None
                ),
            )
        except (ModelResolutionError, AgentNotConfiguredError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AgentCallFailedError as exc:
            # 配置没问题、这一次调用失败了（上游超时 / 限流 / 5xx / 格式重试用尽）。
            # 502 而不是 503：让用户重试或换模型，而不是去配置页。
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        return MessageSendResponse(**result)

    @router.post(
        "/sessions/{session_id}/agentic",
        response_model=AgenticMessageResponse,
    )
    async def send_message_agentic(
        session_id: str, body: AgenticMessageRequest, request: Request
    ) -> AgenticMessageResponse:
        """发送消息，让模型自己用工具查、问、提交（规格 4.2、4.3）。

        与 `POST .../messages` 的区别不在协议，在谁做决定：那条路由先分类
        再由服务层挑一条分支，这条让模型自己决定读什么、什么时候问作者。

        ## 为什么是独立路由而不是加个开关

        两条路的响应形状不同（这条没有 `intent` 与 `confidence`，多了
        `stop_reason` 与待回答的选项）。塞进同一个响应模型意味着一半字段
        永远是空的，而前端得先判是哪条路才知道该读哪些字段 —— 那种「按某个
        字段的值决定其余字段含义」的形状，是本仓库已经修过一次的坑
        （见 `MessageStructureResponse` 的说明）。

        ## 为什么同步而不是 job

        与 `send_message` 同一判断：这里是几轮秒级调用。真正耗时的是章节
        生成，那条走 job。工具循环最多 6 轮，撞上限时也会给出答复。
        """
        service = _chat_service(request)
        repo = _chat_repo(request)

        session = repo.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="会话不存在")

        try:
            turn = _CHAT_TURNS.begin(session_id, body.turn_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        try:
            gateway = WorkspaceAgentGateway(
                app=request.app, token=request.headers.get("X-Novel-OS-Token", ""),
                loop=asyncio.get_running_loop(), store=WorkspaceAgentStore(_db(request)),
                session_id=session_id, turn_id=body.turn_id, project_id=session["project_id"],
                cancelled=turn.cancel.is_set, allow_execute=body.requested_action == "execute",
            )
            result = await run_in_threadpool(service.handle_user_message_with_tools,
                session_id=session_id,
                project_id=session["project_id"],
                user_input=body.content,
                tags=_lorebook_tags(body.tags),
                requested_action=body.requested_action or _action_from_tags(body.tags),
                chapter_id=body.chapter_id,
                span=(body.span_start, body.span_end)
                if body.span_start is not None and body.span_end is not None else None,
                selection_text=body.selection_text,
                is_cancelled=turn.cancel.is_set,
                workspace_gateway=gateway,
            )
        except (ModelResolutionError, AgentNotConfiguredError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AgentCallFailedError as exc:
            # 配置没问题、这一次调用失败了（上游超时 / 限流 / 5xx / 格式重试用尽）。
            # 502 而不是 503：让用户重试或换模型，而不是去配置页。
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ChatRequestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ChatServiceError as exc:
            # 循环失败（上游不通、反复报错）。502 而不是 500：问题在上游，
            # 而错误文案已经是中文且说明了下一步（规格 23.1）。
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        finally:
            _CHAT_TURNS.finish(body.turn_id)

        return AgenticMessageResponse(**result)

    @router.get("/sessions/{session_id}/steps")
    def workspace_steps(session_id: str, request: Request) -> list[dict[str, Any]]:
        if not _chat_repo(request).get_session(session_id):
            raise HTTPException(status_code=404, detail="会话不存在")
        store = WorkspaceAgentStore(_db(request))
        rows = store.list(session_id)
        for row in rows:
            durable = _db(request).query_one("SELECT 1 FROM workspace_assistant_tasks WHERE job_id=?", (row["turn_id"],))
            if not durable and row["status"] in {"pending", "approved", "running"} and not _CHAT_TURNS.is_running(row["turn_id"]):
                status = "interrupted" if row["status"] == "running" else "cancelled"
                store.update(row["step_id"], status, {"message": "原执行进程已结束，请核对结果后重新发送任务。"})
                row["status"] = status
        return rows

    @router.post("/sessions/{session_id}/attachments")
    async def workspace_attachment(session_id: str, request: Request, file: UploadFile = File(...)) -> dict:
        if not _chat_repo(request).get_session(session_id):
            raise HTTPException(status_code=404, detail="会话不存在")
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".txt", ".md", ".pdf", ".docx", ".json", ".csv", ".zip"}:
            raise HTTPException(status_code=400, detail="支持 TXT、Markdown、PDF、Word、JSON、CSV 和 ZIP 文件。")
        attachment_id = uuid4().hex
        directory = _db(request).path.parent / "assistant-attachments"
        directory.mkdir(exist_ok=True)
        target = directory / (attachment_id + suffix)
        size = 0
        try:
            with target.open("xb") as output:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > 32 * 1024 * 1024:
                        raise HTTPException(status_code=413, detail="助手附件不能超过 32 MB。")
                    output.write(chunk)
            _db(request).execute(
                "INSERT INTO workspace_agent_attachments VALUES(?,?,?,?,?,?)",
                (attachment_id, session_id, file.filename or "附件", str(target), file.content_type or "application/octet-stream", size),
            )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        finally:
            await file.close()
        return {"attachment_id": attachment_id, "filename": file.filename, "bytes": size}

    @router.get("/sessions/{session_id}/attachments/{attachment_id}/text")
    def read_workspace_attachment(session_id: str, attachment_id: str, request: Request, offset: int = 0, limit: int = 12000) -> dict:
        """读取当前会话附件正文。按 next_offset 继续读取，直到为空；不写入设定库。"""
        row = _db(request).query_one("SELECT * FROM workspace_agent_attachments WHERE session_id=? AND attachment_id=?", (session_id, attachment_id))
        if row is None:
            raise HTTPException(status_code=404, detail="附件不存在或不属于当前会话。")
        if offset < 0 or not 1 <= limit <= 20000:
            raise HTTPException(status_code=400, detail="正文读取范围无效。")
        from services.assistant_attachment_text import read_attachment_text
        try:
            path = Path(row["stored_path"])
            cache = path.with_suffix(path.suffix + ".text-cache")
            if cache.exists():
                text = cache.read_text(encoding="utf-8")
            else:
                text = read_attachment_text(path)
                temporary = cache.with_suffix("." + uuid4().hex + ".tmp")
                try:
                    temporary.write_text(text, encoding="utf-8")
                    temporary.replace(cache)
                finally:
                    temporary.unlink(missing_ok=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail="文件解析失败，请检查文件是否损坏或加密，或转为 TXT 后重试。") from exc
        end = min(len(text), offset + limit)
        return {"attachment_id": attachment_id, "filename": row["filename"], "text": text[offset:end],
                "total_chars": len(text), "offset": offset, "next_offset": end if end < len(text) else None}

    @router.post("/sessions/{session_id}/steps/{step_id}/decision")
    def workspace_decision(session_id: str, step_id: str, body: WorkspaceDecisionRequest, request: Request) -> dict:
        try:
            WorkspaceAgentStore(_db(request)).decide(session_id, step_id, body.approved)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        assistant = getattr(request.app.state, "workspace_assistant", None)
        if assistant is not None:
            assistant.wake_session(session_id)
        return {"status": "approved" if body.approved else "rejected"}

    @router.post("/sessions/{session_id}/agentic/{turn_id}/cancel")
    def cancel_agentic(session_id: str, turn_id: str, request: Request) -> dict[str, Any]:
        if not _chat_repo(request).get_session(session_id):
            raise HTTPException(status_code=404, detail="会话不存在")
        try:
            status = _CHAT_TURNS.request_cancel(session_id, turn_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": status}

    @router.post("/sessions/{session_id}/stream")
    async def stream_response(
        session_id: str, body: MessageSendRequest, request: Request
    ) -> StreamingResponse:
        """发送消息并以 SSE 流式接收回复（规格 26.4 接口 6）。

        与 `POST .../messages` 是同一轮流程、同一批判断，只是回复边生成边推。

        SSE 事件：
        - `event: delta`，`data: {"text": "..."}` —— 回复的一小段。
        - `event: done`，`data: {...}` —— 与 POST messages 的响应体同构。
        - `event: error`，`data: {"error": "..."}` —— 这一轮没有存入历史。

        ## 为什么 404 在流开始之前判

        `StreamingResponse` 一旦返回，状态码就定了 200，之后只能在流里报错。
        「会话不存在」是调用方的参数错误，应当拿到 404 —— 所以在构造响应
        **之前**查一次。
        """
        repo = _chat_repo(request)
        session = repo.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="会话不存在")

        service = _chat_service(request)

        async def event_generator():
            async for event in service.stream_user_message(
                session_id=session_id,
                project_id=session["project_id"],
                user_input=body.content,
                tags=_lorebook_tags(body.tags),
                requested_action=body.requested_action
                or _action_from_tags(body.tags),
                chapter_id=body.chapter_id,
                span=(
                    (body.span_start, body.span_end)
                    if body.span_start is not None and body.span_end is not None
                    else None
                ),
            ):
                yield _sse_frame(event)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            #: 反代或浏览器缓冲会把流攒成一整块再交付，那样逐字显示就没了。
            #: 本项目只监听 127.0.0.1 没有反代，但 `X-Accel-Buffering`
            #: 留着不亏；`no-cache` 是必须的，SSE 被缓存会直接读到旧内容。
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post(
        "/messages/{message_id}/structure",
        response_model=MessageStructureResponse,
    )
    def structure_message(message_id: str, request: Request) -> MessageStructureResponse:
        """把某条 AI 回复整理成设定提案卡。

        ## 为什么需要这条路径

        所有设定类卡片的 payload 装的都是 `user_input`——用户自己那句话。于是
        「和 AI 讨论出一个人物，把它存进设定库」做不到：用户得把 AI 的回复
        手动复制、粘回输入框、再说一遍「把这个存成设定」。

        ## 路径为什么不挂在 session 下面

        整理的对象是**一条消息**，`message_id` 全局唯一，再要求调用方同时给出
        它属于哪个会话就多了一个可以填错的参数——填错时两者不一致，服务端还得
        决定信哪个。session_id 由服务端从消息行反查。

        ## 它不会让任何东西成为 Canon

        产出的是待确认卡。用户点确认才落成 candidate 提案，candidate 还要在
        设定库里再批一次（最高原则 17：对话产出不能自动污染小说记忆）。
        """
        service = _chat_service(request)
        try:
            result = service.structure_message(message_id)
        except ChatServiceError as exc:
            # 400 而不是 404：「消息不存在」「这条是你自己说的」「正文是空的」
            # 三者都是调用方拿着一个不能整理的 id 来的，区别只在文案。
            # 文案本身已经写明该怎么做（规格 23.1），原样透出。
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (ModelResolutionError, AgentNotConfiguredError) as exc:
            # 与 POST messages 同样映射 503：这是「本机还没配好设定整理槽位」，
            # 用户该去模型配置页，不是改这次请求。
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AgentCallFailedError as exc:
            # 配置没问题、这一次调用失败了（上游超时 / 限流 / 5xx / 格式重试用尽）。
            # 502 而不是 503：让用户重试或换模型，而不是去配置页。
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        return MessageStructureResponse(**result)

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
        except AgentCallFailedError as exc:
            # 配置没问题、这一次调用失败了（上游超时 / 限流 / 5xx / 格式重试用尽）。
            # 502 而不是 503：让用户重试或换模型，而不是去配置页。
            raise HTTPException(status_code=502, detail=str(exc)) from exc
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
            succeeded = result.get("success") is not False
            assistant = getattr(request.app.state, "workspace_assistant", None)
            action = _chat_repo(request).get_action_request(body.request_id)
            if assistant is not None and action and action.get("session_id"):
                assistant.wake_session(action["session_id"])
            return ActionExecuteResponse(
                status="partial" if succeeded and result.get("retryable") else "completed" if succeeded else "failed", result=result,
                error=None if succeeded else result.get("result_note", "操作未执行成功，请查看原因后重试。"),
            )
        except ValueError as exc:
            return ActionExecuteResponse(status="failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("执行 action_request %s 失败", body.request_id)
            return ActionExecuteResponse(status="failed", error=f"执行失败：{exc}")

    @router.post("/actions/{request_id}/confirm")
    def confirm_action(request_id: str, request: Request, body: ActionConfirmRequest | None = None) -> dict[str, Any]:
        """确认操作请求（前端点「确认」按钮时调用）。

        补充接口：规格 4.3 确认闸门需要两个端点（确认/拒绝），26.4 只列了
        执行接口本身。确认/拒绝是状态流转，落在 State Manager
        （state_manager.create_action_request 的文档同一分工），
        不经 ChatActionService —— 那一层只管「已确认后怎么执行」。
        """
        sm = _state_manager(request)
        try:
            if body is not None:
                from services.chat_candidate_batch import confirm_selection
                status = confirm_selection(request.app.state.db, sm, request_id,
                    selected=body.selected_item_indices, expected_hash=body.expected_payload_hash)
            else:
                sm.confirm_action_request(request_id)
                status = "confirmed"
        except CanonWriteError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "request_id": request_id, "status": status}

    @router.patch("/actions/{request_id}")
    def edit_action(request_id: str, body: ActionEditRequest, request: Request) -> dict[str, Any]:
        try:
            _chat_service(request).edit_pending_action(request_id, body.changes)
        except (ChatServiceError, CanonWriteError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "request_id": request_id, "status": "pending"}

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
        assistant = getattr(request.app.state, "workspace_assistant", None)
        action = _chat_repo(request).get_action_request(request_id)
        if assistant is not None and action and action.get("session_id"):
            assistant.wake_session(action["session_id"])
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
