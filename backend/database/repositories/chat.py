"""对话只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

import json
from typing import Any

from database.connection import Database


class ChatRepository:
    """AI Studio 对话的只读访问（迁移 006）。

    规格依据：第 4 章（两个模式历史独立、可分别清空）、4.3 节
    （10 类可触发操作需用户确认）、26.4 节的 8 个接口。

    **本类没有写方法**，与其他 Repository 一致：写入一律经 State Manager
    （规格最高原则 11）。对话表本身不是 Canon，但 `chat_action_requests`
    是通往 Canon 的闸门，写入口必须只有一个才谈得上审计。

    模式隔离体现在读路径上：凡是列会话、查历史、统计条数的方法都要求
    传 `mode`，没有「把两个模式一起查出来」的方法——那种方法一旦存在，
    调用方就会顺手用它，规格第 4 章的「历史独立」会从边缘慢慢失效。
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    # ---------- 会话 ----------

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)
        )
        return dict(row) if row else None

    def list_sessions(
        self, project_id: str, *, mode: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """列出某个模式的会话（规格 26.4 `GET /api/chat/sessions`）。

        `mode` 是必填而非可选：见类文档。
        """
        rows = self._db.query_all(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM chat_messages m
                        WHERE m.session_id = s.session_id) AS message_count
            FROM chat_sessions AS s
            WHERE s.project_id = ? AND s.mode = ?
            ORDER BY COALESCE(s.last_message_at, s.updated_at) DESC
            LIMIT ?
            """,
            (project_id, mode, limit),
        )
        return [dict(row) for row in rows]

    def count_sessions(self, project_id: str, *, mode: str) -> int:
        return int(
            self._db.query_scalar(
                "SELECT COUNT(*) FROM chat_sessions WHERE project_id = ? AND mode = ?",
                (project_id, mode),
            )
            or 0
        )

    # ---------- 消息 ----------

    def list_messages(
        self, session_id: str, *, limit: int = 200, before_seq: int | None = None
    ) -> list[dict[str, Any]]:
        """按 seq 升序取消息（规格 26.4 `GET /api/chat/sessions/{id}/messages`）。

        `before_seq` 用于往前翻页。按 seq 而不是 created_at 排序：
        同一秒内的多条消息用时间戳排不稳定。
        """
        """
        ## 为什么要 JOIN 一次 context_packets

        「这句话是在哪一章说的」此前只活在前端内存里（`AiDock` 的
        `messageChapters`），刷新或换会话就没了，历史消息的章节标签集体消失。

        章节归属其实已经在库里：`chat_messages.packet_id` 指向
        `context_packets`，而那张表有 `chapter_id`。所以不需要加列，
        沿这条链取出来即可——加列要动迁移、归档表清单与两份写死列表，
        代价远大于一次 LEFT JOIN。

        用 LEFT JOIN 而不是 INNER：纯本地渲染的系统消息不经模型，
        没有 packet，INNER 会把它们整行滤掉。
        """
        select = """
            SELECT m.*, p.chapter_id AS context_chapter_id
            FROM chat_messages AS m
            LEFT JOIN context_packets AS p ON p.packet_id = m.packet_id
        """
        if before_seq is None:
            rows = self._db.query_all(
                f"{select} WHERE m.session_id = ? ORDER BY m.seq ASC LIMIT ?",
                (session_id, limit),
            )
        else:
            rows = self._db.query_all(
                f"{select} WHERE m.session_id = ? AND m.seq < ? ORDER BY m.seq ASC LIMIT ?",
                (session_id, before_seq, limit),
            )
        return [dict(row) for row in rows]

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_messages WHERE message_id = ?", (message_id,)
        )
        return dict(row) if row else None

    def count_messages(self, project_id: str, *, mode: str) -> int:
        """某个模式下的消息总数。清空功能的测试靠它证明另一个模式没被动。"""
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM chat_messages
                WHERE session_id IN (
                    SELECT session_id FROM chat_sessions
                    WHERE project_id = ? AND mode = ?
                )
                """,
                (project_id, mode),
            )
            or 0
        )

    def list_recent_turns(self, session_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """取最近若干条消息，按 seq 升序返回。

        用途是给 Agent 拼对话历史。**历史不进 ContextPacket** ——
        规格 11.2 的 10 类来源是封闭集合，对话历史作为独立的 prompt 变量
        注入（见 `ContextBuilder.build_for_chat()` 的说明）。
        """
        rows = self._db.query_all(
            """
            SELECT * FROM (
                SELECT * FROM chat_messages WHERE session_id = ?
                ORDER BY seq DESC LIMIT ?
            ) ORDER BY seq ASC
            """,
            (session_id, limit),
        )
        return [dict(row) for row in rows]

    # ---------- 操作卡 ----------

    #: 卡片连带它的待确认单据一起读。
    #:
    #: `request_id` 与 `request_status` 不在 `chat_action_cards` 表上——单据是
    #: 独立的一张表，反向持有 `card_id` 外键（迁移 006）。前端要靠 `request_id`
    #: 决定审批钮能不能点，所以读卡片时必须把它带上，否则刷新页面后按钮就成了
    #: 死钮（发送那一刻的响应里有，重新拉历史就没了——这种「刷新后失效」比
    #: 一直失效更难查）。
    #:
    #: LEFT JOIN 而不是 INNER：只读卡（`CARD_TO_ACTION` 映射 `None` 的 3 张）
    #: 本来就没有单据，INNER 会把它们整行丢掉。
    #:
    #: 一张卡最多一条单据，所以不必去重。`chat_action_requests.card_id` 上没有
    #: UNIQUE 约束，真出现两条时按 `created_at` 取最新的那条——重放场景下旧单据
    #: 已经 executed，拿它给前端会让按钮显示成「已处理」。
    _CARD_SELECT = """
        SELECT c.*, r.request_id AS request_id, r.status AS request_status,
               r.result_note AS result_note, r.result_ref AS result_ref,
               r.reject_reason AS reject_reason, r.payload AS request_payload_raw,
               (SELECT result_json FROM chat_action_receipts WHERE request_id=r.request_id) AS action_result_raw
        FROM chat_action_cards c
        LEFT JOIN chat_action_requests r ON r.request_id = (
            SELECT request_id FROM chat_action_requests
            WHERE card_id = c.card_id
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
        )
    """

    @staticmethod
    def _card_row_to_contract(row: Any) -> dict[str, Any]:
        """把库里那一行还原成卡片契约的形状。

        ## 为什么要展开 payload

        存储把卡片参数塞进一个 `payload` TEXT 列，但契约里它们是**顶层字段**
        —— `ChapterWizardCard.chapter_id`、`ViewCharacterCard.target_id` 都是
        `_CardBase` 子类上的字段。发送响应那条路由由服务层直接返回内存里的
        dict，历史那条路由从库里读；两条路必须给出同一个形状，否则「刚发出来
        能点、刷新一下变死钮」——这种半失效比一直失效难查得多。

        展开而不是让前端自己解 JSON 字符串：前端拿到的应该是契约，
        `payload` 是哪一列存的属于存储细节。

        顶层同名键优先：`request_id` 来自 JOIN，真在表上，不该被 payload 里
        万一同名的键盖掉。
        """
        card = dict(row)
        request_payload = card.pop("request_payload_raw", None)
        result_raw = card.pop("action_result_raw", None)
        if request_payload:
            from database.workspace_assistant_store import digest
            card["payload_hash"] = digest(json.loads(request_payload))
        if result_raw:
            card["batch_results"] = json.loads(result_raw).get("item_results", [])
        raw = card.pop("payload", None)
        if isinstance(raw, str) and raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                # 存进去时是 json.dumps 的产物，解不开说明库被外部改过。
                # 这时给出没有参数的卡，让前端按「缺参数」置灰并说明，
                # 而不是让整条历史消息读取失败。
                parsed = {}
        elif isinstance(raw, dict):
            parsed = raw
        else:
            parsed = {}
        if isinstance(parsed, dict):
            for key, value in parsed.items():
                card.setdefault(key, value)
        return card

    def list_cards(self, message_id: str) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            f"{self._CARD_SELECT} WHERE c.message_id = ? ORDER BY c.position ASC",
            (message_id,),
        )
        return [self._card_row_to_contract(row) for row in rows]

    def get_card(self, card_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            f"{self._CARD_SELECT} WHERE c.card_id = ?", (card_id,)
        )
        return dict(row) if row else None

    # ---------- 确认闸门 ----------

    def get_action_request(self, request_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM chat_action_requests WHERE request_id = ?", (request_id,)
        )
        return dict(row) if row else None

    def list_action_requests(
        self, project_id: str, *, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """列出操作请求。不传 status 就是全部。

        UI 的「有几件事等着你批」用 `status='pending'`。
        """
        if status is None:
            rows = self._db.query_all(
                """
                SELECT * FROM chat_action_requests WHERE project_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (project_id, limit),
            )
        else:
            rows = self._db.query_all(
                """
                SELECT * FROM chat_action_requests
                WHERE project_id = ? AND status = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (project_id, status, limit),
            )
        return [dict(row) for row in rows]

    def count_pending_actions(self, project_id: str) -> int:
        return int(
            self._db.query_scalar(
                """
                SELECT COUNT(*) FROM chat_action_requests
                WHERE project_id = ? AND status = 'pending'
                """,
                (project_id,),
            )
            or 0
        )

    def list_allowed_operations(self) -> list[dict[str, Any]]:
        """规格 4.3 的 10 类可触发操作（迁移 006 的 `chat_action_operation`）。

        取值集合放在库里而不是代码常量：闸门的作用域是数据约束，
        应当可被查询、可被测试断言。
        """
        rows = self._db.query_all(
            "SELECT action_type, description FROM chat_action_operation ORDER BY action_type"
        )
        return [dict(row) for row in rows]

    def list_action_statuses(self) -> list[dict[str, Any]]:
        """确认闸门的状态集合（迁移 006 的 `chat_action_status`）。"""
        rows = self._db.query_all(
            "SELECT status, description, is_terminal FROM chat_action_status ORDER BY status"
        )
        return [dict(row) for row in rows]
