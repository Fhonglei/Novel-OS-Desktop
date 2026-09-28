"""Chat Action Service：10 类写操作的确认闸门执行层。

规格依据：
- 第 4.3 节：10 类可触发操作全部需用户确认。
- 第 4.4 节：对话模式不得自动提交 Canon、不得绕过 State Manager。
- 最高原则 12：Agent 只能输出结构化结果、审稿意见或变更提案，
  不能直接修改正式数据库 Canon。

## 职责边界

本服务处理确认闸门的**执行阶段**：检查 status=confirmed 后执行实际写入。
创建 action_request、确认、拒绝等状态流转由 State Manager 完成
（`create_action_request` / `confirm_action_request` / `reject_action_request`），
本服务不重复。单据在 `append_chat_message` 写操作卡的同一事务里创建。

全部 10 类操作的写库路径一律走 State Manager，不直接操作 Repository。

## 触发工作流的四类操作走 job，不同步跑

`start_chapter_creation` / `start_review_workflow` / `start_polish_workflow` /
`start_rewrite_workflow` 委托给 `ChapterOperationsService`——与
`/api/chapters/{id}/generate`、`/review`、`/api/selection/polish`、`/rewrite`
完全同一条通路，只是入口从「用户点按钮」换成「用户批准对话里的卡」。

为什么不在这里同步跑工作流：那四个端点都返回 202 + job_id，因为一轮生成是
分钟级的。在确认接口里同步跑会让 HTTP 连接挂住几分钟，前端超时后用户以为
失败了，而工作流其实还在跑——然后他再点一次，于是同一章跑两遍。

`result_ref` 返回 job_id，前端据此去任务面板看进度。

## 曾经的骨架实现

这 10 个方法里有 7 个原先返回「触发成功（W7 骨架，Phase 8 实现）」却什么都
不做。那比报错更坏：前端照实报「操作已执行」，用户以为审校跑了、以为设定存了。
Phase 7/8 的实现早已存在（`ChapterOperationsService`、`chapter_goal_items`），
骨架只是没人回来接线。现在全部接到真实通路；接不上的一律**如实报错**，
不再返回假成功。
"""

from __future__ import annotations

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from schemas.bible import AssetPayloadError, validate_payload
from schemas.chapter_operations import (
    GenerateBlueprintRequest,
    GenerateChapterRequest,
    ReviewChapterRequest,
    SelectionOperation,
    SelectionOperationRequest,
)

if TYPE_CHECKING:  # pragma: no cover - 仅为类型标注
    from services.chapter_operations_service import ChapterOperationsService
    from services.postcommit_service import PostcommitService

logger = logging.getLogger("novel_os.chat_action_service")

#: `instruction` 的长度上限，与 `schemas.chapter_operations` 的三个 DTO 一致。
#: 抄一份常量而不是引用私有字段：DTO 用 `Field(max_length=...)`，取不到那个
#: 数字而不写死，就只能等 pydantic 抛校验错——那个错误文案面向开发者。
#: 两边一致由 `test_chat_action_service.py` 钉住。
MAX_INSTRUCTION_CHARS = 5000


class ChatActionService:
    """10 类写操作的确认闸门执行层。

    使用模式：
    1. Agent 输出卡片，`append_chat_message` 在同一事务里建 action_request
       (status=pending)
    2. 前端展示确认界面，用户点确认/拒绝
    3. 调用 state_manager.confirm_action_request() 或 reject_action_request()
    4. 确认后调用本服务的 execute_action(request_id) 执行实际写入
    5. 拒绝后 execute_action() 会抛异常

    ## 两个可选依赖为什么可选

    `chapter_operations` 与 `postcommit` 由路由从 `app.state` 注入。做成可选是
    因为另外六类操作（提案、目标、Canon 界面）完全不需要它们，强制注入会让
    只测提案路径的用例也得先搭出一整套 job 执行器。

    **没注入时不是降级运行，而是如实报错**：对应操作会抛 `CanonWriteError`
    说明缺什么。规格 18.5 的纪律——不得静默失败、不得回退到内置实现。
    """

    def __init__(
        self,
        db: Database,
        state_manager: StateManager,
        *,
        chapter_operations: ChapterOperationsService | None = None,
        postcommit: PostcommitService | None = None,
    ) -> None:
        self._db = db
        self._sm = state_manager
        self._ops = chapter_operations
        self._postcommit = postcommit

    def execute_action(self, request_id: str) -> dict[str, Any]:
        """执行一条已确认的操作请求。

        **必须** status=confirmed 才执行。pending 或 rejected 抛异常。

        返回执行结果字典：
        - success: bool
        - result_ref: str | None  (产出的资产 id / 章节 id 等)
        - result_note: str        (中文说明)
        """
        # 1. 取出单据并检查状态
        row = self._db.query_one(
            """
            SELECT request_id, project_id, status, action_type, payload, summary
            FROM chat_action_requests
            WHERE request_id = ?
            """,
            (request_id,),
        )
        if row is None:
            raise CanonWriteError(f"操作请求 {request_id} 不存在。")

        status = row["status"]
        action_type = row["action_type"]
        payload = json.loads(row["payload"])

        # 2. 状态检查
        if status == "pending":
            raise CanonWriteError(
                f"操作请求 {request_id} 尚未确认（当前状态「pending」），不可执行。"
                "请在确认界面点击确认后再执行。"
            )
        if status == "rejected":
            raise CanonWriteError(
                f"操作请求 {request_id} 已被拒绝，不可执行。"
            )
        if status == "executed":
            raise CanonWriteError(
                f"操作请求 {request_id} 已执行过，不可重复执行。"
            )
        if status != "confirmed":
            raise CanonWriteError(
                f"操作请求 {request_id} 状态异常（{status}），无法执行。"
            )

        # 3. 分派执行
        logger.info("开始执行操作请求 %s（%s）", request_id, action_type)
        try:
            if action_type == "create_plan_proposal":
                result = self._execute_create_plan_proposal(
                    row["project_id"], payload
                )
            elif action_type == "create_candidate_proposal":
                result = self._execute_create_candidate_proposal(
                    row["project_id"], payload
                )
            elif action_type == "create_chapter_goal_draft":
                result = self._execute_create_chapter_goal_draft(payload)
            elif action_type == "create_blueprint_draft":
                result = self._execute_create_blueprint_draft(
                    row["project_id"], payload
                )
            elif action_type == "start_chapter_creation":
                result = self._execute_start_chapter_creation(
                    row["project_id"], payload
                )
            elif action_type == "start_review_workflow":
                result = self._execute_start_review_workflow(
                    row["project_id"], payload
                )
            elif action_type == "start_polish_workflow":
                result = self._execute_start_selection_workflow(
                    row["project_id"], payload, SelectionOperation.POLISH
                )
            elif action_type == "start_rewrite_workflow":
                result = self._execute_start_selection_workflow(
                    row["project_id"], payload, SelectionOperation.REWRITE
                )
            elif action_type == "extract_memory_patch":
                result = self._execute_extract_memory_patch(payload)
            elif action_type == "open_canon_confirm_ui":
                result = self._execute_open_canon_confirm_ui(payload)
            else:
                raise CanonWriteError(f"未知的操作类型：{action_type}")

            # 4. 标记执行完毕
            self._sm.mark_action_request_executed(
                request_id,
                result_ref=result.get("result_ref"),
                result_note=result.get("result_note", "执行成功"),
            )

            logger.info("操作请求 %s 执行完毕", request_id)
            return {"success": True, **result}

        except Exception as e:
            #: 失败**不转 executed**，只记原因，状态留在 confirmed。
            #:
            #: 原先这里调的是 `mark_action_request_executed`。`executed` 是终态，
            #: 于是一次失败就把这条批准永久烧掉：用户再点一次得到「已执行过，
            #: 不可重复执行」，而那件事一次都没成。骨架实现从不失败，所以这条
            #: 路径以前走不到；接上真实工作流后它是常见路径（这一章还没有正文、
            #: 必需槽位没绑模型、上游超时），必须可重试。
            error_msg = f"执行失败：{e}"
            self._sm.record_action_request_failure(request_id, result_note=error_msg)
            logger.error("操作请求 %s 执行失败：%s", request_id, e, exc_info=True)
            return {
                "success": False,
                "result_ref": None,
                "result_note": error_msg,
                #: 明确告诉前端「这条还能再点」，免得它按 success=False 就把钮禁掉。
                "retryable": True,
            }

    # ========================================================================
    # 10 类操作的执行实现
    # ========================================================================

    def _execute_create_plan_proposal(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """确认后创建 plan 层提案，绝不接受调用方指定 canon。"""
        content = str(payload.get("content", "")).strip()
        if not content:
            raise CanonWriteError("Plan 提案内容不能为空，请先补充讨论结论。")
        name = str(payload.get("suggested_name") or "对话生成的计划").strip()
        asset_id = self._sm.create_asset(
            project_id=project_id,
            asset_type="outline",
            name=name,
            summary=content[:200],
            payload={
                "level": "chapter",
                "covers_from": 1,
                "covers_to": 1,
                "content": content,
            },
            status="plan",
            tags=payload.get("tags") or [],
            reason="用户确认后的对话 Plan 提案",
        )
        return {"result_ref": asset_id, "result_note": "Plan 提案已创建，状态为 plan。"}

    def _execute_create_candidate_proposal(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """确认后创建 candidate 层提案，绝不接受 canon 目标。

        ## 两种载荷形状

        单条（历史形状）：`asset_type` / `name` / `content` 在顶层。
        批次（工具循环的 `propose_settings`）：`items` 是一个列表。

        按 `items` 在不在分派，而不是给批次单开一个 `ActionType`：规格 4.3 的
        10 类操作由数据库钉住（迁移 006 的 `chat_action_operation`），加一类要
        动迁移，而这两种载荷做的是同一件事——创建 candidate 提案。

        ## 为什么必须显式处理批次

        不处理的话，批次载荷会落到单条那条路上：`payload.get("asset_type")`
        取不到值，于是造出一条名叫「未命名提案」、类型 `term` 的资产，
        而用户卡面上写的是「确认导入 5 条设定」。**它不会报错**——五条设定
        变成一条垃圾记录，而界面显示操作成功。
        """
        items = payload.get("items")
        if isinstance(items, list) and items:
            return self._execute_candidate_batch(project_id, items)

        asset_type = str(payload.get("asset_type") or payload.get("target_asset_type") or "term")
        name = str(payload.get("name") or payload.get("suggested_name") or "未命名提案").strip()
        content = payload.get("proposed_fields") or payload.get("payload")
        if not isinstance(content, dict):
            raw = str(payload.get("content") or payload.get("source_text") or "").strip()
            content = {"custom_fields": {"proposal": raw or "待补充的候选设定"}}
        try:
            validate_payload(asset_type, content)
        except AssetPayloadError:
            # 提案阶段允许字段尚未完整或来自旧版卡片；保留原始内容到显式
            # custom_fields，确认后的资产仍经过对应 payload schema 校验。
            content = {
                "custom_fields": {
                    key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    for key, value in content.items()
                }
            }
        asset_id = self._sm.create_asset(
            project_id=project_id,
            asset_type=asset_type,
            name=name,
            summary=payload.get("summary"),
            payload=content,
            status="candidate",
            tags=payload.get("tags") or [],
            reason="用户确认后的对话 Candidate 提案",
        )
        return {"result_ref": asset_id, "result_note": "Candidate 提案已创建，状态为 candidate。"}

    def _execute_candidate_batch(
        self, project_id: str, items: list[Any]
    ) -> dict[str, Any]:
        """一次确认落一批 candidate（工具循环的 `propose_settings`）。

        ## 为什么部分失败也要把成功的那些留下

        整批回滚听起来更干净，但代价是：二十条里有一条 `asset_type` 不合法，
        用户点了确认，什么都没发生 —— 而他不知道是哪一条的问题，只能让 AI
        重来一遍。

        所以逐条落，失败的记进 `result_note`。用户看到「18 条已创建，2 条失败：
        XXX」，可以只补那两条。这个取舍对 candidate 层是安全的：它们不影响
        后续生成（规格 10.1），半批落库不会污染任何东西。

        ## `rationale` 为什么进 payload 而不是 summary

        `summary` 是设定本身的摘要，会进 ContextPacket 喂给写作 Agent。
        而 `rationale` 说的是「这条设定是怎么来的」——那是给用户审批用的元信息，
        混进 summary 会让它出现在写作提示词里，模型会把「作者说过这一点」
        当成设定内容的一部分。
        """
        created: list[str] = []
        failures: list[str] = []

        for raw in items:
            if not isinstance(raw, dict):
                failures.append(f"载荷不是对象：{raw!r}"[:80])
                continue
            name = str(raw.get("name") or "").strip()
            asset_type = str(raw.get("asset_type") or "").strip()
            body = str(raw.get("content") or "").strip()
            if not name or not asset_type:
                failures.append(f"缺名字或类型：{name or '(空)'}")
                continue

            fields: dict[str, str] = {"proposal": body or "待补充的候选设定"}
            rationale = str(raw.get("rationale") or "").strip()
            if rationale:
                fields["rationale"] = rationale

            try:
                asset_id = self._sm.create_asset(
                    project_id=project_id,
                    asset_type=asset_type,
                    name=name,
                    summary=body[:200] or None,
                    payload={"custom_fields": fields},
                    status="candidate",
                    tags=[],
                    reason="用户确认后的对话 Candidate 提案（批量）",
                )
            except Exception as exc:  # noqa: BLE001
                # 逐条兜住：一条的类型不合法不该让其余十九条一起丢。
                failures.append(f"{name}：{exc}"[:120])
                continue
            created.append(asset_id)

        if not created:
            raise CanonWriteError(
                "这一批设定一条都没能创建。"
                + ("原因：" + "；".join(failures) if failures else "")
            )

        note = f"已创建 {len(created)} 条 Candidate 提案，状态为 candidate。"
        if failures:
            note += f"另有 {len(failures)} 条失败：" + "；".join(failures)
        # `result_ref` 只放第一条：那一列是单个引用，放不下一批。
        # 完整清单在 note 里，而条数是用户真正要核对的东西。
        return {"result_ref": created[0], "result_note": note}

    def _execute_create_chapter_goal_draft(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """把章节目标写进这一章的目标清单。

        payload：`chapter_id`、`goal_text`。

        走 `StateManager.add_goal_item` 而不是直接 INSERT：`chapter_goal_items`
        在 `CHAPTER_CANON_TABLES` 里，架构守卫钉住了「只能经 State Manager 写」。
        章节不存在、目标为空都由那一层报中文错误，这里不重复判断。
        """
        chapter_id = self._require_chapter_id(payload)
        goal_text = str(payload.get("goal_text") or "").strip()
        if not goal_text:
            raise CanonWriteError(
                "章节目标内容为空，没有可保存的东西。请把这一章要达成什么写清楚再确认。"
            )
        item_id = self._sm.add_goal_item(chapter_id, goal_text)
        return {
            "result_ref": item_id,
            "result_note": f"章节目标草案已保存到这一章的目标清单：{goal_text[:40]}",
        }

    def _execute_create_blueprint_draft(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """发起 Chapter Blueprint 生成任务。

        payload：`chapter_id`、`blueprint_content`（str 或 dict，可空）。

        ## 为什么是「生成」而不是「直接存下这段文字」

        Blueprint 是结构化对象（`schemas.writing.ChapterBlueprint`：场景序列、
        出场角色、伏笔动作……），而这里拿到的 `blueprint_content` 是用户在对话里
        写的自然语言。把一段散文塞进 Blueprint 的某个字段，后续生成节点读到的
        就是个残缺对象——错误会推迟到生成时才炸，且看不出成因。

        所以把它当成**生成指令**交给 Blueprint 工作流：产出的仍是合法结构化
        对象，用户的要求也没丢。要精确改某几个字段，走
        `PUT /api/chapters/{id}/blueprint`（那条路径要 job_id + 完整对象）。
        """
        chapter_id = self._require_chapter_id(payload)
        raw = payload.get("blueprint_content")
        instruction = (
            raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        ) if raw else None
        accepted = self._chapter_ops().generate_blueprint(
            chapter_id,
            GenerateBlueprintRequest(
                project_id=project_id,
                instruction=self._bounded_instruction(instruction),
            ),
        )
        return {
            "result_ref": accepted.job.job_id,
            "result_note": (
                f"Blueprint 草案生成任务已排队（任务 {accepted.job.job_id}）。"
                "进度在任务面板里看，完成后可在向导里逐字段修改再定稿。"
            ),
        }

    def _execute_start_chapter_creation(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """发起章节正文生成任务。

        payload：`chapter_id`、`goal`（可空）、`blueprint_job_id`（可空）。

        与 `POST /api/chapters/{id}/generate` 同一条通路。`generate_chapter` 会
        先过 `_assert_generation_ready()`——必需槽位没绑模型时在这里就报错，
        不会先起一个注定失败的任务（规格 18.5、3.2）。
        """
        chapter_id = self._require_chapter_id(payload)
        blueprint_job_id = payload.get("blueprint_job_id")
        accepted = self._chapter_ops().generate_chapter(
            chapter_id,
            GenerateChapterRequest(
                project_id=project_id,
                instruction=self._bounded_instruction(payload.get("goal")),
                blueprint_job_id=str(blueprint_job_id) if blueprint_job_id else None,
            ),
        )
        return {
            "result_ref": accepted.job.job_id,
            "result_note": (
                f"章节生成任务已排队（任务 {accepted.job.job_id}）。"
                "生成结果先落草稿，需要你确认后才会成为正式内容。"
            ),
        }

    def _execute_start_review_workflow(
        self, project_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """发起审校任务。

        payload：`chapter_id`、`scope`（可空，full / quick，默认 full）。
        与 `POST /api/chapters/{id}/review` 同一条通路。
        """
        chapter_id = self._require_chapter_id(payload)
        scope = payload.get("scope")
        accepted = self._chapter_ops().review_chapter(
            chapter_id,
            #: scope 缺省交给 DTO 的默认值（full），别在这里再写一遍 "full"：
            #: 默认值改了两处会不一致。
            ReviewChapterRequest(
                project_id=project_id, **({"scope": scope} if scope else {})
            ),
        )
        return {
            "result_ref": accepted.job.job_id,
            "result_note": (
                f"审校任务已排队（任务 {accepted.job.job_id}）。"
                "审校只产出意见，不会改动正文。"
            ),
        }

    def _execute_start_selection_workflow(
        self, project_id: str, payload: dict[str, Any], operation: SelectionOperation
    ) -> dict[str, Any]:
        """发起选区润色 / 重写任务。

        payload：`chapter_id`、`span_start`、`span_end`、`instruction`（可空）。

        ## 字段名要翻译

        卡片契约用 `span_start` / `span_end`（与 `RevisionPatch` 一致），
        `SelectionOperationRequest` 用 `selection_start` / `selection_end`。
        名字不同是两边各自的历史，这里显式翻译；直接把 payload 展开进 DTO 会
        因为 `extra="forbid"` 报错，而那个错误看起来像「参数非法」而不是
        「字段名对不上」。

        润色与重写只差 `operation`，合成一个方法：两份复制粘贴的实现迟早只改
        一边。选区越界、章节没有正文由 `operate_selection` 报中文错误。
        """
        chapter_id = self._require_chapter_id(payload)
        span_start = payload.get("span_start")
        span_end = payload.get("span_end")
        if not isinstance(span_start, int) or not isinstance(span_end, int):
            raise CanonWriteError(
                "这条操作没有记下要改哪一段（缺少选区起止位置），无法执行。"
                "请在中栏重新选中要改的文字，再发起一次。"
            )
        action_name = "润色" if operation is SelectionOperation.POLISH else "重写"
        accepted = self._chapter_ops().operate_selection(
            operation,
            SelectionOperationRequest(
                project_id=project_id,
                chapter_id=chapter_id,
                selection_start=span_start,
                selection_end=span_end,
                instruction=self._bounded_instruction(payload.get("instruction")),
            ),
        )
        return {
            "result_ref": accepted.job.job_id,
            "result_note": (
                f"{action_name}任务已排队（任务 {accepted.job.job_id}），"
                f"范围是第 {span_start}–{span_end} 字。"
                f"{action_name}结果作为候选给出，替换前你还要再确认一次。"
            ),
        }

    def _execute_extract_memory_patch(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """执行这一章的 MemoryPatch 提取（规格 18.4）。

        payload：`chapter_id`。

        ## 为什么是「跑那一项后处理」而不是新起一条提取流程

        提取本身早已实现，在 `PostcommitService._handle_memory_patch`：它调注入
        的提取器、校验结果、按指纹去重、写 `memory_patches`。再写一份等于同一
        件事有两套实现，而两套实现迟早不一致——尤其去重逻辑，不一致就会让同一章
        的事实变更出现两份候选。

        所以这里只做一件事：把这一章已入队的 `memory_patch` 任务立刻跑一次。

        **提取出的是候选，不是 Canon。** 写库止于 `memory_patches` 表，是否落
        Canon 由用户在确认界面逐条决定（最高原则 12、13）。

        任务不存在时如实报错，不报「触发成功」：那说明这一章还没提交，
        后处理任务是在提交时入队的。
        """
        chapter_id = self._require_chapter_id(payload)
        result = self._postcommit_service().run_task_of_type(
            chapter_id=chapter_id, task_type="memory_patch"
        )
        if result is None:
            raise CanonWriteError(
                "这一章没有待执行的事实变更提取任务。提取任务在章节提交时入队，"
                "所以请先提交这一章；已经提取过的话，请直接到设定变更确认界面查看。"
            )
        if result.status != "completed":
            raise CanonWriteError(
                f"事实变更提取没有成功（{result.error or '原因未记录'}）。"
                "修好后可以再点一次确认重试。"
            )
        return {
            "result_ref": result.task_id,
            "result_note": (
                "本章事实变更已提取为候选，等待你在设定变更确认界面逐条确认。"
                "提取结果不会自动写入正式设定。"
            ),
        }

    def _execute_open_canon_confirm_ui(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """打开 Canon 变更确认界面。

        这张卡不实际写库，只是记录「用户点了打开确认界面」这件事。
        实际打开由前端处理。

        payload 应包含：
        - chapter_id: str
        """
        # 仅记录请求，不实际执行任何写操作
        return {
            "result_ref": payload.get("chapter_id"),
            "result_note": "确认界面打开请求已记录（前端处理）",
        }

    # ========================================================================
    # 公共辅助
    # ========================================================================

    @staticmethod
    def _require_chapter_id(payload: dict[str, Any]) -> str:
        """取出 payload 里的 chapter_id，缺了就报中文错误。

        单据的 payload 在离开 pending 后被触发器冻结，所以这里拿到的就是用户
        当初批准的那份。缺 chapter_id 说明造卡那一层出了问题，不能继续——
        拿空串去调下游，报出来的会是「章节 不存在」这种读不懂的话。
        """
        chapter_id = str(payload.get("chapter_id") or "").strip()
        if not chapter_id:
            raise CanonWriteError(
                "这条操作没有记下是哪一章，无法执行。"
                "请在左栏点开目标章节后重新发起一次。"
            )
        return chapter_id

    @staticmethod
    def _bounded_instruction(raw: Any) -> str | None:
        """把自由文本收成合法 `instruction`；空值返回 `None`。

        超长**不截断**。截断会悄悄改掉用户交代的要求（尾部往往正是「不要写成
        第一人称」这类约束），生成结果看起来正常却不是他要的。宁可当场说清。
        """
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        if len(text) > MAX_INSTRUCTION_CHARS:
            raise CanonWriteError(
                f"这条要求太长了（{len(text)} 字，上限 {MAX_INSTRUCTION_CHARS} 字）。"
                "请精简后重新发起——自动截掉一部分会改变你的要求，所以不做截断。"
            )
        return text

    def _chapter_ops(self) -> ChapterOperationsService:
        """取章节操作服务；没注入就如实报错，不静默跳过。"""
        if self._ops is None:
            raise CanonWriteError(
                "章节工作流服务未就绪，无法发起这项任务。"
                "请重启应用；若持续出现，请到控制台查看后端启动日志。"
            )
        return self._ops

    def _postcommit_service(self) -> PostcommitService:
        """取提交后处理服务；没注入就如实报错。"""
        if self._postcommit is None:
            raise CanonWriteError(
                "提交后处理服务未就绪，无法提取事实变更。"
                "请重启应用；若持续出现，请到控制台查看后端启动日志。"
            )
        return self._postcommit
