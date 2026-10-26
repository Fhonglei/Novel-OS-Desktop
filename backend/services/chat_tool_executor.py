"""对话工具的执行层。

规格依据：4.2 节（只读能力）、4.3 节（10 类操作全部需确认）、
最高原则 11（State Manager 是唯一 Canon 写入口）、12、13、17。

## 这一层为什么在 services/ 而不是 agents/

`agents/` 下的代码不得访问数据库（`test_architecture_guards.py` 静态强制）。
工具执行恰恰要查库，所以它必须在服务层。

这不是绕过约束，而是约束本来的形状：Agent 负责「决定调什么工具」，
执行层负责「真的去取」。模型看到的只有工具名与结果，看不到 SQL、
看不到 Repository、也拿不到 `StateManager`。

## 这一层不建操作请求

写入工具产出的是**卡片**，卡片交由 `StateManager.append_chat_message` 落库 ——
那里会在同一事务内建 `chat_action_requests`（status=pending）并把 `request_id`
写回卡片字典。

在这里自己建单据会造成两个后果：一是卡片与单据分两次写，中间失败就留下
一个点了没反应的死钮（那正是 `append_chat_message` 文档里记着的、已经修过
一次的缺陷）；二是同一件事有两条实现路径，将来只会改其中一条。

设定提案仍产出待确认卡。工作台执行工具委托 WorkspaceAgentGateway，由它记录步骤、
等待必要审批，再调用原业务接口；本层不直接操作小说数据库。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import ValidationError

from schemas.bible import AssetType
from schemas.chat import CardType
from schemas.workspace_operations import WorkspacePathValidationError
from schemas.chat_tools import (  # noqa: F401 — ReadChapterArgs 等由 TOOL_ARGS 间接使用
    TOOL_ARGS,
    AskUserArgs,
    ProposeSettingsArgs,
    ReadChapterArgs,
    ReadForeshadowsArgs,
    ReadSettingsArgs,
    SearchProjectArgs,
    ToolKind,
    ToolName,
    ToolOutcome,
    ToolResult,
    tool_kind,
)

logger = logging.getLogger(__name__)


#: 读取设定时，`AssetType` 到 `ChatQueryService` 方法名的映射。
#:
#: 只有三类有专用查询方法（角色、地点、物品）。其余类型走
#: `_read_assets_by_type` 的通用路径 —— 那条路直接用 `BibleRepository`
#: 按类型取，形状统一。
_DEDICATED_ASSET_QUERIES: dict[AssetType, str] = {
    AssetType.CHARACTER: "query_characters",
    AssetType.LOCATION: "query_locations",
    AssetType.ITEM: "query_items",
}


class ChatToolExecutorError(RuntimeError):
    """执行层自身出错（不是模型给错参数）。面向用户的信息必须是中文。"""


class ChatToolExecutor:
    """执行模型请求的工具调用。

    ## 为什么每个工具的失败都返回 `ToolResult` 而不抛异常

    模型给错参数是常态：章号写成不存在的 99、`asset_type` 拼错、检索词为空。
    抛异常会中断整个回合，用户看到「生成失败」——而模型本来只需要换个参数
    再试一次。

    所以只有**执行层自己坏了**（依赖没注入、数据库不可用）才抛异常。
    模型可修正的错误一律回成 `FAILED` 并附上「怎么改」。
    """

    def __init__(
        self,
        *,
        query_service: Any,
        bible_repo: Any,
        chapter_repo: Any,
        workspace_gateway: Any = None,
    ) -> None:
        """
        Args:
            query_service: `ChatQueryService`，12 类只读查询已经在那里实现好了。
                这一层不重写查询逻辑——重写会产出第二套「什么算查到了」的判断。
            bible_repo: 按类型取设定用。`query_service` 只给三类专用方法，
                其余类型走这里。
            chapter_repo: 只用来回答「本书一共几章」——那是 `read_chapter`
                失败时要告诉模型的信息（见 `_read_chapter`）。
        """
        self._query = query_service
        self._bible_repo = bible_repo
        self._chapter_repo = chapter_repo
        self._workspace = workspace_gateway

    # ========================================================================
    # 入口
    # ========================================================================

    def execute(
        self, *, project_id: str, call_id: str, tool_name: str, arguments: str
    ) -> ToolResult:
        """执行一次工具调用。

        `arguments` 是模型给的原始 JSON 文本（见 `providers.base.ToolCall`）。
        解析与校验都在这里做，失败一律回成 `FAILED` 让模型改。
        """
        try:
            name = ToolName(tool_name)
        except ValueError:
            # 模型幻觉出一个不存在的工具名。列出真实清单让它改——只说
            # 「未知工具」它可能会换一个同样不存在的名字再试。
            available = "、".join(n.value for n in ToolName)
            return ToolResult(
                call_id=call_id,
                tool_name=tool_name,
                outcome=ToolOutcome.FAILED,
                message=f"没有名为 {tool_name} 的工具。可用的工具是：{available}。",
            )

        parsed = self._parse_arguments(name, arguments)
        if isinstance(parsed, ToolResult):
            # 解析或校验失败，已经组好 FAILED 结果。
            return parsed.model_copy(update={"call_id": call_id})

        if name in {ToolName.READ_TASK_RECORD, ToolName.SET_WORKSPACE_PREFERENCES, ToolName.DISCOVER_OPERATIONS, ToolName.READ_WORKSPACE, ToolName.EXECUTE_OPERATION, ToolName.OPEN_WORKSPACE_VIEW,
                    ToolName.LIST_DELEGATIONS, ToolName.DELEGATE_AGENT, ToolName.INSPECT_DELEGATION, ToolName.UPDATE_PLAN}:
            try:
                if self._workspace is None:
                    raise ValueError("工作台执行入口尚未就绪，请重新打开助手。")
                if name is ToolName.READ_TASK_RECORD:
                    data = self._workspace.read_task_record(**parsed.model_dump())
                elif name is ToolName.SET_WORKSPACE_PREFERENCES:
                    data = self._workspace.request_preferences(**parsed.model_dump())
                elif name is ToolName.LIST_DELEGATIONS:
                    data = {**self._workspace.delegation.catalog(), "tasks": json.loads(self._workspace.context())["delegations"]}
                elif name is ToolName.DELEGATE_AGENT:
                    data = self._workspace.delegation.delegate(**parsed.model_dump())
                elif name is ToolName.INSPECT_DELEGATION:
                    data = self._workspace.delegation.inspect(**parsed.model_dump())
                elif name is ToolName.UPDATE_PLAN:
                    data = self._workspace.delegation.plan(**parsed.model_dump())
                elif name is ToolName.DISCOVER_OPERATIONS:
                    data = self._workspace.discover(**parsed.model_dump())
                elif name is ToolName.OPEN_WORKSPACE_VIEW:
                    data = self._workspace.navigate(**parsed.model_dump())
                else:
                    data = self._workspace.call(**parsed.model_dump(), read_only=name is ToolName.READ_WORKSPACE)
                if data.get("status") == "deferred_restore":
                    return ToolResult(call_id=call_id, tool_name=tool_name, outcome=ToolOutcome.AWAITING_ANSWER,
                                      pending_question=data["message"], message=data["message"])
                if data.get("outcome") in {"failed", "verification_failed", "unknown"} or data.get("status") in {"unknown", "interrupted"}:
                    return ToolResult(call_id=call_id, tool_name=tool_name, outcome=ToolOutcome.FAILED,
                                      data=data, message=data.get("verification", {}).get("message")
                                      or data.get("message") or "操作结果待核对，请查询实际对象或任务，勿重复提交。")
                return ToolResult(call_id=call_id, tool_name=tool_name, outcome=ToolOutcome.OK, data=data)
            except WorkspacePathValidationError as exc:
                return ToolResult(call_id=call_id, tool_name=tool_name, outcome=ToolOutcome.FAILED,
                                  data={"preflight_rejection": "path_parameters", "executed": False}, message=str(exc))
            except ValueError as exc:
                return ToolResult(call_id=call_id, tool_name=tool_name, outcome=ToolOutcome.FAILED, message=str(exc))
        handler = self._handlers()[name]
        try:
            return handler(project_id, parsed, call_id)
        except ChatToolExecutorError:
            raise
        except Exception as exc:  # noqa: BLE001
            # 执行中的意外不该让整个回合崩掉，但也不能假装成功。
            # 记日志留细节，回给模型的是一句它能据以决定「换个工具还是
            # 告诉用户我做不到」的话。
            logger.exception("工具 %s 执行时出错", name.value)
            return ToolResult(
                call_id=call_id,
                tool_name=name.value,
                outcome=ToolOutcome.FAILED,
                message=(
                    f"工具 {name.value} 执行时出错，这次没有取到数据。"
                    "可以换一个工具，或者直接告诉作者这一项暂时查不到。"
                ),
            )

    def _parse_arguments(self, name: ToolName, arguments: str) -> Any:
        """把原始 JSON 解析并校验成参数模型。失败返回 `ToolResult`。"""
        try:
            raw = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError as exc:
            return ToolResult(
                call_id="",
                tool_name=name.value,
                outcome=ToolOutcome.FAILED,
                message=(
                    f"参数不是合法的 JSON（{exc.msg}）。请重新给出这次调用的参数。"
                ),
            )
        if not isinstance(raw, dict):
            return ToolResult(
                call_id="",
                tool_name=name.value,
                outcome=ToolOutcome.FAILED,
                message="参数必须是一个 JSON 对象。",
            )

        try:
            return TOOL_ARGS[name].model_validate(raw)
        except ValidationError as exc:
            # 把 pydantic 的报错压成模型能读懂的一句话。
            #
            # 直接给 `str(exc)` 的问题：那里面有 pydantic 的 url、类型名与
            # 英文提示，模型会照着那些术语改，而不是照着业务要求改。
            problems = "；".join(
                f"{'.'.join(str(p) for p in err['loc']) or '参数'}：{err['msg']}"
                for err in exc.errors()[:5]
            )
            return ToolResult(
                call_id="",
                tool_name=name.value,
                outcome=ToolOutcome.FAILED,
                message=f"参数不符合要求 —— {problems}。请修正后重新调用。",
            )

    def _handlers(self) -> dict[ToolName, Any]:
        """工具 → 处理函数。

        写成字典而不是 `if/elif` 链：加工具时漏接线会得到 KeyError（当场可见），
        而 `if/elif` 链漏一个分支会静默落到最后的 else 上。
        """
        return {
            ToolName.READ_PROJECT_INFO: self._read_project_info,
            ToolName.READ_SETTINGS: self._read_settings,
            ToolName.READ_OUTLINE: self._read_outline,
            ToolName.READ_CHAPTER: self._read_chapter,
            ToolName.READ_REDLINES: self._read_redlines,
            ToolName.READ_FORESHADOWS: self._read_foreshadows,
            ToolName.SEARCH_PROJECT: self._search_project,
            ToolName.ASK_USER: self._ask_user,
            ToolName.PROPOSE_SETTINGS: self._propose_settings,
        }

    # ========================================================================
    # 读取工具（规格 4.2，无闸门）
    # ========================================================================

    def _ok(self, call_id: str, name: ToolName, data: dict[str, Any]) -> ToolResult:
        return ToolResult(
            call_id=call_id, tool_name=name.value,
            outcome=ToolOutcome.OK, data=data,
        )

    def _read_project_info(
        self, project_id: str, args: Any, call_id: str
    ) -> ToolResult:
        return self._ok(
            call_id, ToolName.READ_PROJECT_INFO,
            {
                "project": self._query.query_project_info(project_id),
                "creation_params": self._query.query_creation_params(project_id),
            },
        )

    def _read_settings(
        self, project_id: str, args: ReadSettingsArgs, call_id: str
    ) -> ToolResult:
        """读设定。默认只给已确认的（Canon）。

        ## 为什么默认排除提案

        最高原则 17：停在提案层的设定不影响后续生成。默认把它们混进来，
        模型会拿一条用户还没批准的设定当既成事实往下写，而用户在成品里
        看不出哪一段是基于未确认内容生成的 —— 那正是这条原则要防的。
        """
        allowed_statuses = (
            None if args.include_proposals else frozenset({"canon"})
        )

        if args.asset_type is not None:
            data = {
                args.asset_type.value: self._assets_of_type(
                    project_id, args.asset_type, allowed_statuses
                )
            }
        else:
            data = {
                asset_type.value: self._assets_of_type(
                    project_id, asset_type, allowed_statuses
                )
                for asset_type in AssetType
            }
            # 去掉空类型：一次全读会得到九个键，其中多数是空数组，
            # 而那些空数组每轮都要重发给模型。
            data = {key: value for key, value in data.items() if value}

        if not data:
            return ToolResult(
                call_id=call_id,
                tool_name=ToolName.READ_SETTINGS.value,
                outcome=ToolOutcome.OK,
                data={},
                message=(
                    "这本书目前还没有任何已确认的设定。"
                    "如果作者刚建项目，接下来该做的是问清他的构想，"
                    "然后用 propose_settings 提交初始设定。"
                ),
            )
        return self._ok(call_id, ToolName.READ_SETTINGS, data)

    def _assets_of_type(
        self,
        project_id: str,
        asset_type: AssetType,
        allowed_statuses: frozenset[str] | None,
    ) -> list[dict[str, Any]]:
        """按类型取设定，压成给模型看的形状。

        不返回 `asset_id`：模型不需要内部 id，给了它反而可能在后续调用里
        编一个类似的。它指称一条设定靠名字。
        """
        records = self._bible_repo.list_by_type(project_id, asset_type.value)
        out: list[dict[str, Any]] = []
        for record in records:
            status = getattr(record, "status", None)
            if allowed_statuses is not None and status not in allowed_statuses:
                continue
            item: dict[str, Any] = {
                "name": record.name,
                "summary": getattr(record, "summary", None),
            }
            payload = getattr(record, "payload", None)
            if payload:
                item["detail"] = payload
            if allowed_statuses is None:
                # 混读时必须标出状态，否则模型分不清哪条是既成事实。
                item["status"] = status
            out.append(item)
        return out

    def _read_outline(self, project_id: str, args: Any, call_id: str) -> ToolResult:
        return self._ok(
            call_id, ToolName.READ_OUTLINE, self._query.query_outline(project_id)
        )

    def _read_chapter(
        self, project_id: str, args: ReadChapterArgs, call_id: str
    ) -> ToolResult:
        """读某章正文。

        失败时把「本书一共几章」一起告诉模型：只说「第 99 章不存在」，
        模型下一步可能试第 98 章，再试第 97 章。给出总章数它一次就能问对。
        """
        result = self._query.query_chapter_content(project_id, args.chapter_number)
        if isinstance(result, dict) and result.get('error_type') == 'chapter_not_committed':
            # 未提交章节是正常的查询结果，不能把首次规划永久卡在失败终验。
            return self._ok(call_id, ToolName.READ_CHAPTER, {
                'available': False, 'kind': 'no_result', 'content_layer': 'committed',
                'chapter_id': result['chapter_id'], 'chapter_number': args.chapter_number,
                'status': result['status'], 'reason': result['error'],
                'guidance': '未读取任何草稿或正文。章节目标与草稿请通过工作台章节查询读取，草稿不作为正式事实。'})
        error = result.get("error") if isinstance(result, dict) else None
        if error:
            return ToolResult(
                call_id=call_id,
                tool_name=ToolName.READ_CHAPTER.value,
                outcome=ToolOutcome.FAILED,
                message=f"{error}。{self._chapter_count_hint(project_id)}",
            )
        return self._ok(call_id, ToolName.READ_CHAPTER, result)

    def _chapter_count_hint(self, project_id: str) -> str:
        """「本书目前有 N 章」。取不到就不说，不猜。"""
        try:
            chapters = self._chapter_repo.list_by_project(project_id)
        except Exception:  # noqa: BLE001
            return ""
        return f"本书目前有 {len(chapters)} 章。" if chapters else "本书目前还没有章节。"

    def _read_redlines(self, project_id: str, args: Any, call_id: str) -> ToolResult:
        return self._ok(
            call_id, ToolName.READ_REDLINES, self._query.query_redlines(project_id)
        )

    def _read_foreshadows(
        self, project_id: str, args: ReadForeshadowsArgs, call_id: str
    ) -> ToolResult:
        result = self._query.query_foreshadows(project_id)
        if args.status and isinstance(result, dict):
            items = result.get("foreshadows")
            if isinstance(items, list):
                result = {
                    **result,
                    "foreshadows": [
                        item for item in items
                        if str(item.get("status", "")) == args.status
                    ],
                }
        return self._ok(call_id, ToolName.READ_FORESHADOWS, result)

    def _search_project(
        self, project_id: str, args: SearchProjectArgs, call_id: str
    ) -> ToolResult:
        return self._ok(
            call_id, ToolName.SEARCH_PROJECT,
            self._query.query_fulltext(project_id, args.keyword),
        )

    # ========================================================================
    # 提问工具（不碰数据，但会暂停循环）
    # ========================================================================

    def _ask_user(
        self, project_id: str, args: AskUserArgs, call_id: str
    ) -> ToolResult:
        """把问题与选项交给界面，循环就此暂停。

        ## 为什么不落 `chat_action_requests`

        那张表是「会改数据的动作」的闸门（规格 4.3）。提问不改任何数据 ——
        它的产出只是往输入框里回填一句话，而那句话之后还要走完整的意图分发。
        把它塞进闸门表会让「待确认操作」的计数里混进一批不改数据的条目，
        用户在确认列表里看到的东西不再都是需要他授权的。

        ## 为什么也不造操作卡

        规格 4.6 明列 15 张操作卡，全部是「点了会触发某个操作」的东西。
        带选项的提问不属于那一类：它的按钮不触发操作，只是把一句话填进输入框。

        硬塞进 `CardType` 有两处代价：`len(CardType) == 15` 是钉在规格上的
        断言（改它等于改规格），而语义上会让「操作卡」这个概念里混进一类
        不操作任何东西的卡 —— 之后每处按 card_type 分派的代码都要多一个例外。

        所以问题与选项走 `ToolResult` 自己的字段。它们不落库，理由见
        `ToolOutcome.AWAITING_ANSWER`：问题正文已经在消息里，选项只是当轮的
        输入辅助，刷新后用户照样能自己打字回答。
        """
        return ToolResult(
            call_id=call_id,
            tool_name=ToolName.ASK_USER.value,
            outcome=ToolOutcome.AWAITING_ANSWER,
            message=args.question,
            pending_question=args.question,
            pending_options=list(args.options),
        )

    # ========================================================================
    # 写入工具（规格 4.3，必过闸门）
    # ========================================================================

    def _propose_settings(
        self, project_id: str, args: ProposeSettingsArgs, call_id: str
    ) -> ToolResult:
        """把一批设定造成一张待确认卡。

        ## 这个方法不写任何数据

        它返回卡片，落库由 `StateManager.append_chat_message` 做，那里同事务
        建 `chat_action_requests`（pending）。用户确认后才由
        `ChatActionService` 落成 candidate，而 candidate 还要在设定库里逐条
        批准才成为 Canon（最高原则 13、17）。

        也就是说这条链上有两道用户确认，来源是 AI 不改变这一点。

        ## 为什么一批一张卡，而不是一条一张

        每条一张卡的话，初始化一本书要点五次确认才只是**提出**提案，
        再点五次才进 Canon —— 十次点击比手动录入还慢，用户会绕开它。
        一批一张卡把点击从 2N 降到 1 + N，而闸门一道没少。
        """
        names = "、".join(item.name for item in args.items)
        if self._workspace is not None and self._workspace.durable:
            try:
                self._workspace.assert_proposal_allowed([item.model_dump(mode="json") for item in args.items])
            except ValueError as exc:
                return ToolResult(call_id=call_id, tool_name=ToolName.PROPOSE_SETTINGS.value, outcome=ToolOutcome.FAILED, message=str(exc))
        return ToolResult(
            call_id=call_id,
            tool_name=ToolName.PROPOSE_SETTINGS.value,
            outcome=ToolOutcome.AWAITING_CONFIRMATION,
            message=(
                f"已整理出 {len(args.items)} 条设定（{names}），等待作者确认。"
                "确认后它们会成为提案，还需要在设定库里逐条批准才会正式生效。"
            ),
            cards=[
                {
                    "card_type": CardType.SAVE_AS_CANDIDATE.value,
                    "title": f"确认导入 {len(args.items)} 条设定",
                    "note": names,
                    "payload": {
                        # 批次形状：`items` 在，就是批量提案。
                        # `_execute_create_candidate_proposal` 按这个键分派。
                        "items": [
                            {
                                "asset_type": item.asset_type.value,
                                "name": item.name,
                                "content": item.content,
                                "rationale": item.rationale,
                            }
                            for item in args.items
                        ],
                    },
                    "requires_confirmation": True,
                }
            ],
        )

    # ========================================================================
    # 自检
    # ========================================================================

    def assert_wiring(self) -> None:
        """每个工具都接了处理函数。

        在构造后调用一次，把「加了工具忘接线」从运行期 KeyError 提前到
        启动期 —— 那种 KeyError 会在用户正好触发那个工具时才出现。
        """
        workspace_tools = {ToolName.READ_TASK_RECORD, ToolName.DISCOVER_OPERATIONS, ToolName.READ_WORKSPACE, ToolName.EXECUTE_OPERATION, ToolName.OPEN_WORKSPACE_VIEW,
                           ToolName.LIST_DELEGATIONS, ToolName.DELEGATE_AGENT, ToolName.INSPECT_DELEGATION, ToolName.UPDATE_PLAN, ToolName.SET_WORKSPACE_PREFERENCES}
        missing = sorted(n.value for n in ToolName if n not in self._handlers() and n not in workspace_tools)
        if missing:
            raise ChatToolExecutorError(
                f"这些工具没有接处理函数：{missing}。"
                "加工具时必须同步在 `_handlers()` 里接线。"
            )

    @staticmethod
    def writes_data(tool_name: str) -> bool:
        """这个工具会不会改数据。供守卫测试与日志使用。"""
        try:
            return tool_kind(ToolName(tool_name)) is ToolKind.WRITE
        except ValueError:
            return False
