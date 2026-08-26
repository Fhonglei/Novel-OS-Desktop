"""对话模式主控服务（规格第 4 章、第 18 章）。

职责：
1. 处理用户输入的完整流程（意图分发 → 路由 → 卡片装配）
2. 管理对话会话的生命周期（创建、追加消息、清空）
3. 两种模式（chat/create）的隔离与切换
4. 确认闸门的协调（创建请求 → 等待用户 → 执行）

规格依据：
- 4.1：两种模式，历史独立、状态独立、权限独立、可切换、可分别清空
- 4.5：16 个意图，unknown 必须反问
- 4.6：15 张操作卡，输出不能只是文本
- 18.2：对话消息流（user → intent → cards → assistant）
"""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from agents.intent_dispatcher import IntentDispatcherAgent
from agents.setting_structurer import SettingStructurerAgent
from database.connection import Database
from database.state_manager import StateManager
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    ChatRepository,
    FactRepository,
    LorebookRepository,
    ProjectRepository,
)
from schemas.bible import AssetType
from schemas.chat import (
    ActionType,
    CardType,
    IntentType,
    MessageRole,
)
from services.chat_agent_factory import ChatAgentFactory, DeferredAgent
from services.chat_action_service import ChatActionService
from services.chat_query_service import ChatQueryService
from services.context_builder import ContextBuilder

logger = logging.getLogger(__name__)


class AgentNotConfiguredError(RuntimeError):
    """对话 Agent 工厂尚未注入，不能静默回退。"""


class ChatService:
    """对话模式主控服务。"""

    def __init__(
        self,
        db: Database,
        state_mgr: StateManager,
        context_builder: ContextBuilder | None = None,
        query_service: ChatQueryService | None = None,
        action_service: ChatActionService | None = None,
        agent_factory: ChatAgentFactory | None = None,
    ) -> None:
        self._db = db
        self._state = state_mgr
        self._context_builder = context_builder or ContextBuilder(db)

        # ChatQueryService 需要 4 个 Repository
        self._query_service = query_service or ChatQueryService(
            project_repo=ProjectRepository(db),
            bible_repo=BibleRepository(db),
            chapter_repo=ChapterRepository(db),
            fact_repo=FactRepository(db),
            lorebook_repo=LorebookRepository(db),
        )
        self._action_service = action_service or ChatActionService(db, state_mgr)

        # 只读访问对话历史。取最近几轮拼成 prompt 变量 —— 历史刻意不进
        # ContextPacket：规格 11.2 的 10 类来源是封闭集合
        # （`ChatRepository.list_recent_turns` 的文档写明了这条分工）。
        self._chat_repo = ChatRepository(db)

        # Agent 只在 run() 时惰性解析 Provider；未接线时保留可被测试替换的 run 边界。
        if agent_factory is None:
            self._intent_agent = DeferredAgent(self._agent_not_configured)
            self._structurer_agent = DeferredAgent(self._agent_not_configured)
        else:
            self._intent_agent = DeferredAgent(agent_factory.run_intent)
            self._structurer_agent = DeferredAgent(agent_factory.run_structurer)

    # ========================================================================
    # 会话管理
    # ========================================================================

    @staticmethod
    def _agent_not_configured(**_: Any) -> Any:
        raise AgentNotConfiguredError("对话 Agent 工厂未配置，无法执行模型调用。")

    def create_session(
        self,
        *,
        project_id: str,
        mode: Literal["chat", "create"],
        title: str | None = None,
    ) -> str:
        """创建对话会话。返回 session_id。

        规格 4.1：两种模式历史独立，切换模式是新建会话。
        """
        return self._state.create_chat_session(
            project_id=project_id, mode=mode, title=title
        )

    def clear_history(
        self, *, project_id: str, mode: Literal["chat", "create"]
    ) -> int:
        """清空某一模式的对话历史。返回删除的消息条数。

        规格 4.1：两种模式可分别清空。
        """
        return self._state.clear_chat_history(project_id=project_id, mode=mode)

    def delete_session(self, session_id: str) -> None:
        """删除单个会话（规格 26.4 接口 3）。

        消息与操作卡级联删除，操作请求保留为审计记录。
        """
        self._state.delete_chat_session(session_id)

    # ========================================================================
    # 主控流程
    # ========================================================================

    def handle_user_message(
        self,
        *,
        session_id: str,
        project_id: str,
        user_input: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """处理用户输入的完整流程。

        流程（规格 18.2）：
        1. 保存用户消息
        2. 构建 ContextPacket
        3. 意图分发
        4. 路由（只读查询 / 写操作 / unknown）
        5. 装配卡片
        6. 保存 assistant 消息 + 卡片
        7. 返回响应

        返回：
        {
            "message_id": str,
            "intent": str,
            "confidence": float,
            "content": str,  # assistant 回复文本
            "cards": list[dict],  # 操作卡
            "needs_clarification": bool,
            "clarifying_question": str | None,
        }
        """
        # 1. 保存用户消息
        user_msg_id = self._state.append_chat_message(
            session_id=session_id,
            role="user",
            content=user_input,
        )
        logger.info(
            "用户消息 %s（会话 %s）：%s", user_msg_id, session_id, user_input[:50]
        )

        # 2. 构建上下文
        #
        # persist=True：消息行的 packet_id 外键指向 context_packets，
        # 不落库的 packet 会让 append_chat_message 违反外键。落库同时也是
        # 溯源要求 —— 事后要能回答「这条回复是基于哪份上下文生成的」。
        packet = self._context_builder.build_for_chat(
            project_id=project_id,
            tags=tags or [],
            persist=True,
        )
        context_text = packet.render()

        # 3. 意图分发
        #
        # recent_turns 从 chat_messages 取，因此必须在保存本轮用户消息**之后**
        # 调用 —— 当前这句话是判定意图最重要的一条上下文，把它排除在外
        # 会让「刚才说的那个」这类指代永远解析不出来。
        intent_envelope = self._intent_agent.run(
            user_message=user_input,
            recent_turns=self._render_recent_turns(session_id),
            context_packet=context_text,
        )
        intent_result = intent_envelope.output
        if intent_result is None:
            raise ValueError("Intent Agent 返回了空结果")

        logger.info(
            "意图判定：%s（置信度 %.2f）",
            intent_result.intent.value,
            intent_result.confidence,
        )

        # 4. 路由
        if intent_result.needs_clarification:
            # unknown 意图 → 反问
            response = self._handle_unknown(intent_result)
        elif intent_result.intent in self._READONLY_INTENTS:
            # 只读查询
            response = self._handle_query(project_id, intent_result, user_input)
        else:
            # 写操作
            response = self._handle_write_action(
                project_id, intent_result, user_input, context_text
            )

        # 5. 保存 assistant 消息 + 卡片
        assistant_msg_id = self._state.append_chat_message(
            session_id=session_id,
            role="assistant",
            content=response["content"],
            intent=intent_result.intent.value,
            intent_confidence=intent_result.confidence,
            clarifying_question=intent_result.clarifying_question,
            packet_id=packet.packet_id if packet else None,
            cards=response.get("cards"),
        )

        logger.info("Assistant 消息 %s 已保存", assistant_msg_id)

        return {
            "message_id": assistant_msg_id,
            "intent": intent_result.intent.value,
            "confidence": intent_result.confidence,
            "content": response["content"],
            "cards": response.get("cards", []),
            "needs_clarification": intent_result.needs_clarification,
            "clarifying_question": intent_result.clarifying_question,
        }

    # ========================================================================
    # 路由处理
    # ========================================================================

    def _handle_unknown(self, intent_result: Any) -> dict[str, Any]:
        """处理 unknown 意图 → 反问用户。

        规格 4.5：unknown 必须反问，不得猜测执行。
        """
        return {
            "content": intent_result.clarifying_question or "请问您具体想要做什么？",
            "cards": [],
        }

    def _handle_query(
        self, project_id: str, intent_result: Any, user_input: str
    ) -> dict[str, Any]:
        """处理只读查询意图。

        返回 InfoCard（展示查询结果）。
        """
        intent = intent_result.intent

        # 路由到 ChatQueryService
        if intent == IntentType.QUERY_CHARACTER:
            result = self._query_service.query_characters(project_id)
        elif intent == IntentType.QUERY_CHAPTER:
            # chapter_number 提取属 Phase 6 章节向导，Phase 5 传 None
            result = self._query_service.query_chapter_content(project_id, None)
        elif intent == IntentType.QUERY_FORESHADOW:
            result = self._query_service.query_foreshadows(project_id)
        elif intent == IntentType.QUERY_TIMELINE:
            result = self._query_service.query_timeline(project_id)
        elif intent == IntentType.ASK_SETTING:
            result = self._query_service.query_lorebook(project_id, keyword=user_input)
        elif intent == IntentType.CASUAL_CHAT:
            # 闲聊
            result = {"summary": "收到，我在听。"}
        else:
            result = {"summary": f"查询意图 {intent.value} 暂未实现。"}

        return {
            "content": self._describe_query_result(intent, result),
            "cards": self._cards_for_query_result(result),
        }

    # ---------- 查询结果 → 文案与卡片 ----------

    @staticmethod
    def _describe_query_result(intent: IntentType, result: dict[str, Any]) -> str:
        """把结构化查询结果转成一句中文回复。

        四类空查询（规格裁决）返回 `available=False` 与 `reason`，那句 reason
        本身就是给用户看的说明，直接用，不再包一层「查询完成」——
        「查询完成」对用户没有信息量，而 reason 说清了为什么没有数据。
        """
        if result.get("available") is False:
            return str(result.get("reason") or "当前没有这类数据。")
        if "error" in result:
            return str(result["error"])
        if "summary" in result and result["summary"]:
            return str(result["summary"])

        characters = result.get("characters")
        if characters is not None:
            if not characters:
                return "本项目还没有录入角色。"
            names = "、".join(str(item.get("name")) for item in characters)
            return f"当前共有 {len(characters)} 个角色：{names}。"

        threads = result.get("narrative_threads")
        if threads is not None:
            names = "、".join(str(item.get("name")) for item in threads)
            return f"当前共有 {len(threads)} 条叙事线：{names}。"

        if "chapter_number" in result:
            return f"第 {result['chapter_number']} 章「{result.get('title') or '未命名'}」"

        return "查询完成。"

    @staticmethod
    def _cards_for_query_result(result: dict[str, Any]) -> list[dict[str, Any]]:
        """为查询结果装配只读卡片（规格 4.6）。

        用的是 15 张卡里的 `view_character` —— 它在 `CARD_TO_ACTION` 里映射
        `None`，即纯跳转、不触发需确认操作。**不新造一张 `info` 卡**：
        卡片集合是 15 张的封闭集合（规格 4.6），多造一张会让前端的
        `card_type` 分派多一个契约外的分支。

        只有拿到真实 `target_id` 时才发卡。章节查询目前返回的是
        `chapter_number` 而不是 `chapter_id`，构造不出合法的
        `open_related_chapter`（它的 `target_id` 要求 min_length=1），
        因此章节查询暂时只回文本 —— 发一张点不开的卡比不发更糟。
        """
        characters = result.get("characters")
        if not characters:
            return []

        # 只发前 5 张：卡片是给用户点的，一次几十张按钮反而找不到要点的那个。
        return [
            {
                "card_type": CardType.VIEW_CHARACTER.value,
                "title": f"查看 {item.get('name')}",
                "payload": {"target_id": item["character_id"]},
                "requires_confirmation": False,
            }
            for item in characters[:5]
            if item.get("character_id")
        ]

    def _render_recent_turns(self, session_id: str, *, limit: int = 10) -> str:
        """取最近若干轮对话，拼成 prompt 变量。

        历史刻意**不进** ContextPacket：规格 11.2 的十类来源是封闭集合，
        对话历史作为独立 prompt 变量注入（`build_for_chat` 与
        `ChatRepository.list_recent_turns` 的文档都写明了这条分工）。
        """
        turns = self._chat_repo.list_recent_turns(session_id, limit=limit)
        if not turns:
            return ""

        labels = {"user": "用户", "assistant": "助手", "system": "系统"}
        return "\n".join(
            f"{labels.get(turn['role'], turn['role'])}：{turn['content']}"
            for turn in turns
        )

    #: 16 类资产里只有 4 类有专属整理卡入口（规格 4.6）。其余 12 类
    #: 没有专属卡，落 STRUCTURE_AS_CHARACTER —— 这四张卡本就只是入口，
    #: `target_asset_type` 不受入口限制（`StructureSettingCard` 的字段
    #: 说明：「这四张卡在规格 4.6 里只是四个不同的入口」）。
    _ENTRY_CARD_BY_ASSET_TYPE: dict[AssetType, CardType] = {
        AssetType.CHARACTER: CardType.STRUCTURE_AS_CHARACTER,
        AssetType.WORLD_RULE: CardType.STRUCTURE_AS_WORLD_RULE,
        AssetType.FORESHADOW: CardType.STRUCTURE_AS_FORESHADOW,
        AssetType.REDLINE: CardType.STRUCTURE_AS_REDLINE,
    }

    @classmethod
    def _entry_card_for_asset_type(cls, asset_type: AssetType) -> CardType:
        """挑一张整理卡承载这条提案。落不到专属入口时默认走角色入口。"""
        return cls._ENTRY_CARD_BY_ASSET_TYPE.get(
            asset_type, CardType.STRUCTURE_AS_CHARACTER
        )

    def _handle_write_action(
        self,
        project_id: str,
        intent_result: Any,
        user_input: str,
        context: str,
    ) -> dict[str, Any]:
        """处理写操作意图。

        生成 ActionCard + 创建 ActionRequest（pending 状态）。
        """
        intent = intent_result.intent

        # 设定录入：调用 Setting Structurer
        if intent == IntentType.INPUT_SETTING:
            structurer_envelope = self._structurer_agent.run(
                source_text=user_input,
                target_asset_type="",
                context_packet=context,
            )
            proposal = structurer_envelope.output
            if proposal is None:
                raise ValueError("Setting Structurer 返回了空结果")

            # SettingProposal.items 是一组，不是单条——一段自然语言可能
            # 同时产出角色、外貌、红线三条（规格 5.2）。每条一张整理卡，
            # 卡片入口按 asset_type 选，选不到入口的类型落 STRUCTURE_AS_CHARACTER
            # （四张整理卡本就只是入口，target_asset_type 不受入口限制，
            # 见 StructureSettingCard 的字段说明）。
            names = "、".join(item.name for item in proposal.items)
            content = f"已从这段话里整理出 {len(proposal.items)} 条设定：{names}，等待确认。"
            cards = [
                {
                    "card_type": self._entry_card_for_asset_type(item.asset_type).value,
                    "title": f"整理为{item.asset_type.value}：{item.name}",
                    "payload": {
                        "source_text": proposal.source_text,
                        "target_asset_type": item.asset_type.value,
                        "suggested_name": item.name,
                    },
                    "requires_confirmation": True,
                }
                for item in proposal.items
            ]

        # 创建 Plan 提案
        elif intent == IntentType.CREATE_PLAN_PROPOSAL:
            content = "将此讨论结论保存为 Plan 吗？"
            cards = [
                {
                    "card_type": CardType.SAVE_AS_PLAN.value,
                    "title": "保存为 Plan",
                    "payload": {"content": user_input, "suggested_name": None},
                    "requires_confirmation": True,
                }
            ]

        # 创建 Candidate 提案
        elif intent == IntentType.CREATE_CANDIDATE_PROPOSAL:
            content = "将此内容整理为设定提案吗？"
            cards = [
                {
                    "card_type": CardType.SAVE_AS_CANDIDATE.value,
                    "title": "保存为 Candidate",
                    "payload": {"content": user_input, "suggested_name": None},
                    "requires_confirmation": True,
                }
            ]

        # 生成剧情方案
        elif intent == IntentType.BRAINSTORM_PLOT:
            content = "以下是三个剧情方向建议（骨架实现）："
            cards = [
                {
                    "card_type": CardType.GENERATE_PLOT_OPTIONS.value,
                    "title": "生成剧情方案",
                    "payload": {"count": 3},
                    "requires_confirmation": True,
                }
            ]

        # 开始章节创作
        elif intent == IntentType.START_CHAPTER_CREATION:
            content = "准备进入章节生成流程。"
            cards = [
                {
                    "card_type": CardType.OPEN_CHAPTER_WIZARD.value,
                    "title": "进入章节生成向导",
                    "payload": {},
                    "requires_confirmation": False,  # 不触发操作，纯跳转
                }
            ]

        # 审校章节
        elif intent == IntentType.REVIEW_CHAPTER:
            content = "准备审校当前章节。"
            cards = [
                {
                    "card_type": CardType.REVIEW_CHAPTER.value,
                    "title": "审校章节",
                    "payload": {},
                    "requires_confirmation": True,
                }
            ]

        # 润色 / 重写
        elif intent in (IntentType.POLISH_SELECTION, IntentType.REWRITE_SELECTION):
            card_type = (
                CardType.POLISH_SELECTION
                if intent == IntentType.POLISH_SELECTION
                else CardType.REWRITE_SELECTION
            )
            action_name = "润色" if intent == IntentType.POLISH_SELECTION else "重写"
            content = f"准备{action_name}选中段落。"
            cards = [
                {
                    "card_type": card_type.value,
                    "title": f"{action_name}选中段落",
                    "payload": {"selection": user_input},  # 占位符
                    "requires_confirmation": True,
                }
            ]

        # Canon 变更
        elif intent == IntentType.COMMIT_CANON_REQUEST:
            content = "准备打开 Canon 变更确认界面。"
            cards = [
                {
                    "card_type": CardType.OPEN_CANON_CONFIRM_UI.value,
                    "title": "打开 Canon 确认界面",
                    "payload": {},
                    "requires_confirmation": True,
                }
            ]

        else:
            content = f"写操作意图 {intent.value} 暂未实现。"
            cards = []

        return {"content": content, "cards": cards}

    # ========================================================================
    # 意图分类
    # ========================================================================

    _READONLY_INTENTS = frozenset(
        {
            IntentType.CASUAL_CHAT,
            IntentType.ASK_SETTING,
            IntentType.QUERY_CHARACTER,
            IntentType.QUERY_CHAPTER,
            IntentType.QUERY_FORESHADOW,
            IntentType.QUERY_TIMELINE,
        }
    )
