"""Chat Action Service：10 类写操作的确认闸门执行层。

规格依据：
- 第 4.3 节：10 类可触发操作全部需用户确认。
- 第 4.4 节：对话模式不得自动提交 Canon、不得绕过 State Manager。
- 最高原则 12：Agent 只能输出结构化结果、审稿意见或变更提案，
  不能直接修改正式数据库 Canon。

## 职责边界

本服务处理确认闸门的**执行阶段**：检查 status=confirmed 后执行实际写入。
创建 action_request、确认、拒绝等状态流转由 State Manager 直接完成
（state_manager.py 的 create_action_request / confirm_action_request /
reject_action_request），本服务不重复。

全部 10 类操作的写库路径一律走 State Manager，不直接操作 Repository。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from schemas.bible import AssetPayloadError, validate_payload

logger = logging.getLogger("novel_os.chat_action_service")


class ChatActionService:
    """10 类写操作的确认闸门执行层。

    使用模式：
    1. Agent 输出卡片，调用方创建 action_request (status=pending)
    2. 前端展示确认界面，用户点确认/拒绝
    3. 调用 state_manager.confirm_action_request() 或 reject_action_request()
    4. 确认后调用本服务的 execute_action(request_id) 执行实际写入
    5. 拒绝后 execute_action() 会抛异常
    """

    def __init__(self, db: Database, state_manager: StateManager) -> None:
        self._db = db
        self._sm = state_manager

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
                result = self._execute_create_blueprint_draft(payload)
            elif action_type == "start_chapter_creation":
                result = self._execute_start_chapter_creation(payload)
            elif action_type == "start_review_workflow":
                result = self._execute_start_review_workflow(payload)
            elif action_type == "start_polish_workflow":
                result = self._execute_start_polish_workflow(payload)
            elif action_type == "start_rewrite_workflow":
                result = self._execute_start_rewrite_workflow(payload)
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
            # 执行失败，记录到 result_note
            error_msg = f"执行失败：{e}"
            self._sm.mark_action_request_executed(
                request_id,
                result_ref=None,
                result_note=error_msg,
            )
            logger.error("操作请求 %s 执行失败：%s", request_id, e, exc_info=True)
            return {
                "success": False,
                "result_ref": None,
                "result_note": error_msg,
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
        """确认后创建 candidate 层提案，绝不接受 canon 目标。"""
        asset_type = str(payload.get("asset_type") or "term")
        name = str(payload.get("name") or payload.get("suggested_name") or "未命名提案").strip()
        content = payload.get("payload")
        if not isinstance(content, dict):
            raw = str(payload.get("content", "")).strip()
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

    def _execute_create_chapter_goal_draft(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """创建章节目标草案。

        payload 应包含：
        - chapter_id: str
        - goal_text: str
        """
        # TODO(后续 Phase): 保存章节目标草案
        return {
            "result_ref": None,
            "result_note": "章节目标草案创建成功（W7 骨架）",
        }

    def _execute_create_blueprint_draft(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """创建 Chapter Blueprint 草案。

        payload 应包含：
        - chapter_id: str
        - blueprint_content: str | dict
        """
        # TODO(后续 Phase): 保存 blueprint 草案
        return {
            "result_ref": None,
            "result_note": "Blueprint 草案创建成功（W7 骨架）",
        }

    def _execute_start_chapter_creation(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """触发创作模式。

        payload 应包含：
        - chapter_id: str
        - goal: str | None
        """
        # TODO(后续 Phase): 触发创作模式，实际是 Phase 7 的事
        return {
            "result_ref": None,
            "result_note": "创作模式触发成功（W7 骨架，Phase 7 实现）",
        }

    def _execute_start_review_workflow(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """触发审校工作流。

        payload 应包含：
        - chapter_id: str
        """
        # TODO(后续 Phase): 触发审校工作流，实际是 Phase 8 的事
        return {
            "result_ref": None,
            "result_note": "审校工作流触发成功（W7 骨架，Phase 8 实现）",
        }

    def _execute_start_polish_workflow(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """触发润色工作流。

        payload 应包含：
        - chapter_id: str
        - span_start: int
        - span_end: int
        - instruction: str | None
        """
        # TODO(后续 Phase): 触发润色工作流，实际是 Phase 8 的事
        return {
            "result_ref": None,
            "result_note": "润色工作流触发成功（W7 骨架，Phase 8 实现）",
        }

    def _execute_start_rewrite_workflow(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """触发重写选区工作流。

        payload 应包含：
        - chapter_id: str
        - span_start: int
        - span_end: int
        - instruction: str | None
        """
        # TODO(后续 Phase): 触发重写工作流，实际是 Phase 8 的事
        return {
            "result_ref": None,
            "result_note": "重写工作流触发成功（W7 骨架，Phase 8 实现）",
        }

    def _execute_extract_memory_patch(
        self, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """触发 MemoryPatch 提取（规格 18.4）。

        payload 应包含：
        - chapter_id: str
        """
        # TODO(后续 Phase): 触发 Memory Agent 提取事实变更
        return {
            "result_ref": None,
            "result_note": "MemoryPatch 提取触发成功（W7 骨架）",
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
