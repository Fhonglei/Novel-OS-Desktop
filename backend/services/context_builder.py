"""Context Builder。

规格依据：
- 第 11.2 节：固定检索规则，10 类来源的注入顺序与优先级。
- 第 11.3 节：ContextPacket 契约。
- 第 11.4 节：预算规则，超预算时从后往前裁剪，第 1、2 项不可裁剪。
- 第 10.1 节：canon 最高优先级；plan 需标注可被推翻；candidate 不注入。
- 第 3.4 节：模型上下文长度不足时必须压缩或阻止任务。
- 第 7.5 节：Agent 只能读 ContextPacket，不得自行查库。
- 第 19.3 节：日志不得出现完整 prompt 与完整正文。

## 这个模块为什么不写一行 SQL

取数全部经 Repository。`BibleRepository` 查的是 `active_bible_assets` 视图
且限定 `status IN ('canon','plan')`，两层过滤保证 candidate 与已拒绝 /
已删除的资产都进不来（规格最高原则 17）。

自己写 SQL 就会绕过这两层过滤，而后果是「一次随口的头脑风暴影响后续所有
生成」——这种错误几十章后才显现，届时极难追查。有一条架构守卫断言本文件
不含任何 SQL 字符串常量。

## 日志纪律

`ContextPacket.render()` 是唯一产出完整 prompt 文本的地方，它的返回值
**绝不进日志**。本模块只用 `packet.describe_for_log()`（计数与哈希）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from database.connection import Database
from database.repositories import (
    AssetRecord,
    BibleRepository,
    ChapterRepository,
    ContextPacketRepository,
    LorebookRepository,
    ProjectRepository,
)
from database.state_manager import StateManager, utcnow_iso
from models.resolver import ModelResolutionError, ModelResolver
from schemas.context import (
    BUILDER_CONTRACT_VERSION,
    FALLBACK_BUDGET_TOKENS,
    MODEL_WINDOW_RESERVE_RATIO,
    PARTIALLY_TRUNCATABLE,
    PLAN_ANNOTATION,
    SOURCE_LABELS,
    UNTRIMMABLE,
    BudgetPlan,
    BudgetSource,
    ContextPacket,
    ContextSection,
    ContextSourceType,
    SourceManifestEntry,
    TruncatedSource,
    UnavailableReason,
    compute_content_hash,
)
from utils.tokens import DEFAULT_ESTIMATOR, HeuristicTokenEstimator, TokenEstimator

logger = logging.getLogger("novel_os.services.context_builder")


class ContextBuildError(RuntimeError):
    """上下文组装失败。面向用户的信息必须是中文（规格 23.1）。"""


class UntrimmableBudgetError(ContextBuildError):
    """不可裁剪的内容本身就超预算（规格 11.4、3.4）。

    红线与章节目标不能裁剪，所以这种情况无法通过丢内容解决，
    必须阻断任务并让用户处理——提高预算、换更大窗口的模型，
    或精简红线（规格 3.4：「Context Builder 必须压缩上下文或阻止任务」）。
    """


@dataclass
class _Candidate:
    """待注入的候选段落。

    比 `ContextSection` 多带一个 `label`（记录标题）：manifest 与
    truncated_sources 要显示「丢掉的是哪一条」，光有 id 用户看不懂。
    """

    section: ContextSection
    label: str | None = None


@dataclass
class _Gathered:
    """一次取数的结果。"""

    candidates: list[_Candidate] = field(default_factory=list)
    #: 某类来源整体不可用的原因（规格 23.1：不允许静默失败）。
    unavailable: dict[ContextSourceType, tuple[UnavailableReason, str]] = field(
        default_factory=dict
    )
    #: 条目自身 max_tokens 导致的截断，与预算裁剪分开记录。
    pre_truncated: list[TruncatedSource] = field(default_factory=list)


def _new_id() -> str:
    return uuid.uuid4().hex


class ContextBuilder:
    """按规格 11.2 的固定顺序组装 ContextPacket。

    流程：解析预算 → 查缓存 → 取数 → 排序 → 裁剪 → 建 manifest → 落库。
    """

    def __init__(self, db: Database, *, estimator: TokenEstimator | None = None) -> None:
        self._db = db
        self._estimator: TokenEstimator = estimator or DEFAULT_ESTIMATOR
        self._state = StateManager(db)
        self._bible = BibleRepository(db)
        self._lorebook = LorebookRepository(db)
        self._chapters = ChapterRepository(db)
        self._projects = ProjectRepository(db)
        self._packets = ContextPacketRepository(db)
        self._resolver = ModelResolver(db)

    @property
    def builder_version(self) -> str:
        """契约版本 + 估算器版本。

        两者都要记：改注入顺序与改 token 估算都会让同一份数据产出不同的
        packet，而排查时需要知道是哪一个变了。
        """
        return f"{BUILDER_CONTRACT_VERSION}/{self._estimator.version}"

    # ========================================================================
    # 预算解析（规格 11.4）
    # ========================================================================

    def resolve_budget(
        self,
        *,
        agent_id: str | None = None,
        explicit_limit: int | None = None,
    ) -> BudgetPlan:
        """决定本次的预算上限。

        优先级：

        1. 调用方显式指定（预览不同预算下的裁剪结果）
        2. Agent 所属能力槽位的 `context_budget`（规格 11.4：
           「每个能力槽位可单独配置上下文预算上限」）
        3. 从该槽位绑定模型的 `context_window` 推算
        4. 保守兜底值

        第 3 级要留出输出与 prompt 骨架的空间：上下文窗口是输入加输出的
        总量，把全部窗口都用来装上下文会让模型没地方写正文。

        **未绑定模型不阻断这里。** 规格 3.2 要求未绑定必需槽位时阻断
        *任务*，但预览上下文本身不调模型——用户正是要靠预览判断
        「我的设定够不够、预算要设多少」。阻断发生在 Phase 7 真正调模型时，
        由 `ModelResolver.assert_ready_for()` 负责。
        """
        if explicit_limit is not None:
            return BudgetPlan(
                budget_limit=explicit_limit,
                source=BudgetSource.EXPLICIT,
                note=f"本次调用显式指定预算 {explicit_limit} token。",
            )

        if agent_id is None:
            return BudgetPlan(
                budget_limit=FALLBACK_BUDGET_TOKENS,
                source=BudgetSource.FALLBACK,
                note=(
                    f"未指定 Agent，使用保守兜底预算 {FALLBACK_BUDGET_TOKENS} token。"
                    "指定 Agent 后会按其能力槽位的配置或模型窗口计算。"
                ),
            )

        agent = self._bible_agent_row(agent_id)
        slot = agent["capability_slot"]

        slot_budget = self._slot_budget(slot)
        if slot_budget is not None:
            return BudgetPlan(
                budget_limit=slot_budget,
                source=BudgetSource.CAPABILITY_SLOT,
                capability_slot=slot,
                note=f"按能力槽位「{slot}」配置的上下文预算 {slot_budget} token。",
            )

        try:
            resolution = self._resolver.resolve(agent_id)
        except ModelResolutionError as exc:
            return BudgetPlan(
                budget_limit=FALLBACK_BUDGET_TOKENS,
                source=BudgetSource.FALLBACK,
                capability_slot=slot,
                note=(
                    f"能力槽位「{slot}」既没有配置上下文预算，也无法解析模型"
                    f"（{exc.message}），因此使用保守兜底预算 "
                    f"{FALLBACK_BUDGET_TOKENS} token。绑定模型或配置槽位预算后会自动调整。"
                ),
            )

        window = resolution.resolved_model.context_window
        limit = max(1, int(window * (1 - MODEL_WINDOW_RESERVE_RATIO)))
        return BudgetPlan(
            budget_limit=limit,
            source=BudgetSource.MODEL_WINDOW,
            capability_slot=slot,
            model_context_window=window,
            note=(
                f"能力槽位「{slot}」未单独配置预算，按绑定模型的上下文窗口 "
                f"{window} token 推算：预留 {MODEL_WINDOW_RESERVE_RATIO:.0%} "
                f"给输出与 prompt 骨架，可用 {limit} token。"
            ),
        )

    def _bible_agent_row(self, agent_id: str) -> dict:
        """取 Agent 注册信息。

        经 `AgentRepository` 而不是自己查库——本模块不写 SQL。
        """
        from database.repositories import AgentRepository

        agent = AgentRepository(self._db).get(agent_id)
        if agent is None:
            raise ContextBuildError(
                f"Agent {agent_id} 不在注册表中。可用的 agent_id 见规格第 27 章。"
            )
        return agent

    def _slot_budget(self, slot: str) -> int | None:
        from database.repositories import AgentRepository

        for binding in AgentRepository(self._db).list_capability_bindings():
            if binding["capability_slot"] == slot:
                budget = binding["context_budget"]
                return int(budget) if budget else None
        return None

    # ========================================================================
    # 渲染
    #
    # 每个来源类型一个渲染函数，产出进 prompt 的文本。
    #
    # plan 层内容必须带 PLAN_ANNOTATION 前缀（规格 10.1：plan「是，但可被
    # 推翻」）。不标注的后果是模型把「打算让他在第 30 章叛变」当成既定事实。
    # ========================================================================

    @staticmethod
    def _annotate(record: AssetRecord, body: str) -> str:
        """plan 层加标注，canon 层原样返回。"""
        if record.status == "plan":
            return f"{PLAN_ANNOTATION} {body}"
        return body

    def _render_redline(self, record: AssetRecord, *, chapter_number: int) -> str:
        payload = record.payload
        lines = [f"- {payload.get('statement') or record.name}"]

        until = payload.get("applies_until_chapter")
        if until:
            lines.append(f"  适用范围：第 {until} 章之前（当前第 {chapter_number} 章）")

        scope = payload.get("scope")
        if scope and scope != "global":
            lines.append(f"  限定范围：{scope}")
        if payload.get("rationale"):
            lines.append(f"  设立原因：{payload['rationale']}")

        examples = payload.get("violation_examples") or []
        if examples:
            # 注入具体反例比抽象要求有效得多。
            lines.append("  违反的典型写法：" + "；".join(examples))

        return self._annotate(record, "\n".join(lines))

    def _render_outline(self, record: AssetRecord) -> str:
        payload = record.payload
        level_labels = {"chapter": "单章纲", "near_term": "近纲", "volume": "卷纲"}
        level = level_labels.get(payload.get("level", ""), "大纲")

        lines = [f"[{level}] {record.name}", payload.get("content", "")]
        beats = payload.get("beats") or []
        if beats:
            lines.append("事件节拍：")
            lines.extend(f"  {index}. {beat}" for index, beat in enumerate(beats, start=1))
        return self._annotate(record, "\n".join(part for part in lines if part))

    def _render_lorebook(self, entry: dict) -> str:
        return f"[{entry['title']}] {entry['content']}"

    def _render_character(
        self, record: AssetRecord, knowledge: list[AssetRecord]
    ) -> str:
        payload = record.payload
        lines = [f"### {record.name}"]

        aliases = payload.get("aliases") or []
        if aliases:
            lines.append(f"别名：{'、'.join(aliases)}")

        for key, label in (
            ("identity", "身份"),
            ("appearance", "外貌"),
            ("personality", "性格"),
            ("motivation", "核心动机"),
            ("speech_style", "说话风格"),
            ("power_level", "当前修为"),
            ("vital_status", "存活状态"),
        ):
            value = payload.get(key)
            if value:
                lines.append(f"{label}：{value}")

        abilities = payload.get("abilities") or []
        if abilities:
            lines.append(f"能力：{'、'.join(abilities)}")
        goals = payload.get("goals") or []
        if goals:
            lines.append(f"目标：{'；'.join(goals)}")

        # 知识状态与角色合成一段：规格 11.2 第 5 项写的是
        # 「本章出场角色 Canon（含知识状态）」——两者必须一起注入或一起裁掉，
        # 否则会出现「有角色卡但不知道他知道什么」的越权知情风险。
        if knowledge:
            lines.append("知晓状态（不得让角色使用他不该知道的信息）：")
            for item in knowledge:
                lines.append(f"  {self._render_knowledge_line(item)}")

        return self._annotate(record, "\n".join(lines))

    @staticmethod
    def _render_knowledge_line(record: AssetRecord) -> str:
        payload = record.payload
        levels = {
            "unknown": "完全不知道",
            "suspects": "有所怀疑",
            "partial": "知道一部分",
            "knows": "完全知道",
            "misbelieves": "以为知道但信息有误",
        }
        level = levels.get(payload.get("knowledge_level", "unknown"), "未知")
        parts = [f"「{payload.get('subject', record.name)}」：{level}"]

        if payload.get("learned_in_chapter"):
            parts.append(f"第 {payload['learned_in_chapter']} 章获知")
        if payload.get("believed_value"):
            parts.append(f"其错误认知是「{payload['believed_value']}」")
        forbidden = payload.get("forbidden_before_chapter")
        if forbidden:
            parts.append(f"第 {forbidden} 章前不得知晓")
        return "，".join(parts)

    def _render_world_rule(self, record: AssetRecord) -> str:
        payload = record.payload
        lines = [f"### {record.name}", payload.get("description", "")]

        constraints = payload.get("constraints") or []
        if constraints:
            lines.append("硬性约束：")
            lines.extend(f"  - {item}" for item in constraints)

        levels = payload.get("power_levels") or []
        if levels:
            # 有序清单是判断「能力等级倒退」的前提（规格 14.3 第 5 项）。
            lines.append("等级序列（由低到高）：" + " < ".join(levels))

        exceptions = payload.get("exceptions") or []
        if exceptions:
            # 有例外要写清，否则审校 Agent 会把合理的破例判为矛盾。
            lines.append("例外情况：" + "；".join(exceptions))

        return self._annotate(record, "\n".join(part for part in lines if part))

    def _render_foreshadow(self, record: AssetRecord, *, chapter_number: int) -> str:
        payload = record.payload
        states = {
            "planned": "计划埋设",
            "planted": "已埋设",
            "hinted": "已提示",
            "reinforced": "已多次强化",
        }
        state = states.get(payload.get("state", "planned"), payload.get("state", ""))

        lines = [f"- {record.name}（{state}）：{payload.get('hint_description', '')}"]

        if payload.get("payoff_description"):
            lines.append(f"  计划的回收方式：{payload['payoff_description']}")
        if payload.get("planted_in_chapter"):
            lines.append(f"  埋设于第 {payload['planted_in_chapter']} 章")

        expected = payload.get("expected_payoff_chapter")
        if expected:
            if expected < chapter_number:
                overdue = chapter_number - expected
                lines.append(
                    f"  预计第 {expected} 章回收，**已逾期 {overdue} 章**，需尽快处理"
                )
            else:
                lines.append(f"  预计第 {expected} 章回收（还有 {expected - chapter_number} 章）")

        return self._annotate(record, "\n".join(lines))

    def _render_narrative_line(self, record: AssetRecord) -> str:
        payload = record.payload
        types = {
            "main": "主线", "sub": "支线", "open": "明线", "hidden": "暗线",
            "character": "人物线", "romance": "感情线", "faction": "势力线",
            "foreshadow": "伏笔线", "payoff": "爽点线",
        }
        states = {"active": "进行中", "paused": "暂停"}
        line_type = types.get(payload.get("line_type", ""), "叙事线")
        state = states.get(payload.get("state", ""), payload.get("state", ""))

        lines = [f"- [{line_type}] {record.name}（{state}）"]
        if payload.get("description"):
            lines.append(f"  {payload['description']}")

        current, target = payload.get("current_stage"), payload.get("target_stage")
        if current or target:
            lines.append(f"  进展：{current or '未记录'} → {target or '未设定'}")
        if payload.get("last_active_chapter"):
            lines.append(f"  最近推进于第 {payload['last_active_chapter']} 章")

        return self._annotate(record, "\n".join(lines))

    @staticmethod
    def _render_recent_chapter(chapter: dict) -> str:
        """最近章节的正文。

        整段给出，由裁剪阶段按预算做尾部截断——规格 11.2 第 9 项要的是
        「最近 N 章原文尾部」，所以截断保留结尾。
        """
        header = f"### 第 {chapter['chapter_number']} 章 {chapter['title']}"
        summary = chapter.get("summary")
        body = chapter.get("content") or ""
        parts = [header]
        if summary:
            parts.append(f"本章摘要：{summary}")
        if body:
            parts.append(body)
        return "\n".join(parts)

    # ========================================================================
    # 取数（规格 11.2 的 10 类来源）
    # ========================================================================

    def _gather(
        self,
        *,
        project_id: str,
        chapter: dict,
        tags: list[str],
        recent_chapter_count: int,
        foreshadow_lookahead: int,
    ) -> _Gathered:
        """按规格 11.2 的 10 类来源取数。

        这里按 1 到 10 的顺序写，便于与规格逐条对照；
        实际注入顺序由 `ContextSection.sort_key` 排序决定，不依赖这里的
        追加顺序——那样才经得起后续插入新来源。
        """
        gathered = _Gathered()
        chapter_number = chapter["chapter_number"]
        add = gathered.candidates.append

        cast = self._resolve_cast(project_id, tags)
        cast_ids = [record.asset_id for record in cast]
        effective_tags = self._effective_tags(tags, cast)

        # --- 1 红线与禁止项：永远注入，不可裁剪 ---
        redlines = self._bible.list_applicable_redlines(
            project_id,
            chapter_number=chapter_number,
            volume_id=chapter.get("volume_id"),
            cast_asset_ids=cast_ids,
        )
        for record in redlines:
            add(self._make(
                ContextSourceType.REDLINE, record,
                self._render_redline(record, chapter_number=chapter_number),
            ))
        if not redlines:
            gathered.unavailable[ContextSourceType.REDLINE] = (
                "no_data",
                "本项目还没有录入红线与禁止项。红线是唯一永不被裁剪的约束，"
                "建议至少录入几条明确的禁止项。",
            )

        # --- 2 当前章节目标与单章纲：永远注入 ---
        goal = chapter.get("chapter_goal")
        if goal:
            add(_Candidate(
                section=ContextSection(
                    source_type=ContextSourceType.CHAPTER_GOAL,
                    source_id=chapter["chapter_id"],
                    content=f"第 {chapter_number} 章 {chapter['title']}\n本章目标：{goal}",
                    token_count=self._estimator.estimate(goal) + 16,
                ),
                label=f"第 {chapter_number} 章目标",
            ))
        outlines = self._bible.list_chapter_outlines(
            project_id, chapter_number=chapter_number
        )
        for index, record in enumerate(outlines):
            add(self._make(
                ContextSourceType.CHAPTER_GOAL, record,
                self._render_outline(record), group_priority=index + 1,
            ))
        if not goal and not outlines:
            gathered.unavailable[ContextSourceType.CHAPTER_GOAL] = (
                "no_data",
                f"第 {chapter_number} 章既没有填写章节目标，也没有覆盖本章的大纲。"
                "模型将不知道这一章要写什么。",
            )

        # --- 3 标签命中的 Lorebook：按 weight 降序 ---
        tagged = self._lorebook.find_by_tags(project_id, effective_tags)
        for entry in tagged:
            gathered.candidates.append(
                self._make_lorebook(
                    ContextSourceType.LOREBOOK_TAGGED, entry, gathered
                )
            )

        # --- 4 always_on 的 Lorebook：按 weight 降序 ---
        # 排除已在第 3 项注入的，避免同一条重复占预算。
        tagged_ids = {entry["entry_id"] for entry in tagged}
        for entry in self._lorebook.list_always_on(project_id):
            if entry["entry_id"] in tagged_ids:
                continue
            gathered.candidates.append(
                self._make_lorebook(
                    ContextSourceType.LOREBOOK_ALWAYS_ON, entry, gathered
                )
            )

        # --- 5 本章出场角色 Canon，含知识状态 ---
        knowledge = self._bible.list_knowledge_for_characters(project_id, cast_ids)
        by_character: dict[str, list[AssetRecord]] = {}
        for item in knowledge:
            key = item.payload.get("character_asset_id")
            if key:
                by_character.setdefault(key, []).append(item)

        for index, record in enumerate(cast):
            add(self._make(
                ContextSourceType.CHARACTER_CANON, record,
                self._render_character(record, by_character.get(record.asset_id, [])),
                # 主角优先：裁剪时先丢龙套的角色卡。
                group_priority=self._character_priority(record, index),
            ))

        # --- 6 相关世界规则约束 ---
        for index, record in enumerate(self._world_rules(project_id, effective_tags)):
            add(self._make(
                ContextSourceType.WORLD_RULE, record,
                self._render_world_rule(record), group_priority=index,
            ))

        # --- 7 到期或临近到期的伏笔 ---
        for index, record in enumerate(self._bible.list_due_foreshadows(
            project_id, chapter_number=chapter_number, lookahead=foreshadow_lookahead
        )):
            add(self._make(
                ContextSourceType.FORESHADOW_DUE, record,
                self._render_foreshadow(record, chapter_number=chapter_number),
                group_priority=index,
            ))

        # --- 8 相关叙事线状态 ---
        for index, record in enumerate(
            self._bible.list_active_narrative_lines(project_id)
        ):
            add(self._make(
                ContextSourceType.NARRATIVE_LINE, record,
                self._render_narrative_line(record), group_priority=index,
            ))

        # --- 9 滚动摘要 + 最近 N 章原文尾部 ---
        if recent_chapter_count > 0:
            recent = self._chapters.get_recent_committed(
                project_id, before_chapter=chapter_number, limit=recent_chapter_count
            )
            for entry in recent:
                content = self._render_recent_chapter(entry)
                add(_Candidate(
                    section=ContextSection(
                        source_type=ContextSourceType.ROLLING_SUMMARY,
                        source_id=str(entry["chapter_number"]),
                        content=content,
                        token_count=self._estimator.estimate(content),
                        # 负章节号：越近的章节排在前，裁剪时先丢最早的。
                        group_priority=-int(entry["chapter_number"]),
                    ),
                    label=f"第 {entry['chapter_number']} 章 {entry['title']}",
                ))
            if not recent:
                gathered.unavailable[ContextSourceType.ROLLING_SUMMARY] = (
                    "no_data",
                    f"第 {chapter_number} 章之前没有已提交的章节，"
                    "因此没有前情可注入。草稿不计入（草稿不是事实）。",
                )
        else:
            gathered.unavailable[ContextSourceType.ROLLING_SUMMARY] = (
                "disabled_by_user",
                "本次请求把最近章节数设为 0，未注入前情正文。",
            )

        # --- 10 语义检索补充：MVP 暂缓（规格 21.2） ---
        gathered.unavailable[ContextSourceType.SEMANTIC_SEARCH] = (
            "deferred_phase",
            "语义检索属 MVP 暂缓项（规格 21.2），当前未启用。"
            "标签命中与 Canon 已覆盖主要检索需求，语义检索只是补充"
            "（规格 11.2 末句）。",
        )

        return gathered

    # ---------- 取数辅助 ----------

    def _make(
        self,
        source_type: ContextSourceType,
        record: AssetRecord,
        content: str,
        *,
        group_priority: int = 0,
    ) -> _Candidate:
        """把资产记录包成候选段落。

        `status` 直接取自记录。Repository 已经保证只返回 canon / plan，
        所以这里不需要再过滤——但也不做兜底转换：万一将来有人改坏了
        Repository，让它在 `ContextSection` 的类型校验上炸掉，
        比静默把 candidate 当 canon 注入要好得多。
        """
        return _Candidate(
            section=ContextSection(
                source_type=source_type,
                source_id=record.asset_id,
                content=content,
                token_count=self._estimator.estimate(content),
                status=record.status,  # type: ignore[arg-type]
                group_priority=group_priority,
            ),
            label=record.name,
        )

    def _make_lorebook(
        self,
        source_type: ContextSourceType,
        entry: dict,
        gathered: _Gathered,
    ) -> _Candidate:
        """把 Lorebook 条目包成候选段落，并应用条目自身的 max_tokens。

        规格 11.1 的 `max_tokens` 是「单条注入上限」，与整体预算是两回事：
        它防的是一条超长设定挤掉其他所有条目。超限时截断并记入
        truncated_sources，`reason='max_tokens_per_entry'` 与预算裁剪区分开。
        """
        content = self._render_lorebook(entry)
        tokens = self._estimator.estimate(content)
        max_tokens = entry.get("max_tokens")

        if max_tokens and tokens > max_tokens:
            truncated, tokens = self._truncate(content, max_tokens)
            gathered.pre_truncated.append(TruncatedSource(
                source_type=source_type,
                source_id=entry["entry_id"],
                label=entry["title"],
                reason="max_tokens_per_entry",
                dropped_tokens=self._estimator.estimate(content) - tokens,
                dropped_entirely=not truncated,
            ))
            content = truncated

        return _Candidate(
            section=ContextSection(
                source_type=source_type,
                source_id=entry["entry_id"],
                content=content,
                token_count=tokens,
                # 负权重：weight 越高排越前，裁剪时先丢低权重
                # （规格 11.2 第 3、4 项「按 weight 降序」）。
                group_priority=-int(entry["weight"]),
                truncated=bool(max_tokens and tokens >= max_tokens),
            ),
            label=entry["title"],
        )

    def _truncate(self, content: str, max_tokens: int) -> tuple[str, int]:
        """尾部截断。估算器不一定有 truncate_to_budget，做个兼容。"""
        if isinstance(self._estimator, HeuristicTokenEstimator):
            return self._estimator.truncate_to_budget(content, max_tokens)
        # 退化实现：按字符比例粗切，再校准一次。
        ratio = max_tokens / max(1, self._estimator.estimate(content))
        kept = content[-max(1, int(len(content) * ratio)) :]
        while kept and self._estimator.estimate(kept) > max_tokens:
            kept = kept[len(kept) // 10 or 1 :]
        return kept, self._estimator.estimate(kept)

    def _resolve_cast(self, project_id: str, tags: list[str]) -> list[AssetRecord]:
        """本章出场角色。

        给了标签就按标签命中，否则取全部 canon/plan 角色。

        没有标签时取全部是刻意的：宁可多注入也不要漏掉本该出场的角色——
        漏掉角色卡会让模型凭空编造他的性格与能力，而那是长篇崩坏的
        主要来源之一。预算不够时裁剪阶段会按优先级丢掉龙套。
        """
        if tags:
            matched = self._bible.find_by_tags(
                project_id, tags, status=None, asset_type="character"
            )
            # find_by_tags(status=None) 不限分层，这里必须自己过滤掉
            # candidate——它绝不能进上下文（规格最高原则 17）。
            visible = [r for r in matched if r.status in ("canon", "plan")]
            if visible:
                return visible
        return self._bible.list_generation_visible(project_id, "character")

    @staticmethod
    def _character_priority(record: AssetRecord, fallback: int) -> int:
        """角色的组内优先级。主角在前，龙套在后。"""
        order = {
            "protagonist": 0, "deuteragonist": 1, "antagonist": 2,
            "supporting": 3, "minor": 4,
        }
        role = record.payload.get("role_type", "supporting")
        return order.get(role, 3) * 1000 + fallback

    @staticmethod
    def _effective_tags(tags: list[str], cast: list[AssetRecord]) -> list[str]:
        """实际用于 Lorebook 匹配的标签。

        请求标签 + 出场角色自身的标签。后者让「本章有林烬出场」自动带出
        标了「林烬」的 Lorebook 条目，用户不必每次手填。
        """
        merged = {tag.strip() for tag in tags if tag and tag.strip()}
        for record in cast:
            merged.update(record.tags)
        return sorted(merged)

    def _world_rules(self, project_id: str, tags: list[str]) -> list[AssetRecord]:
        """相关世界规则。

        有标签时按标签命中；一条都没命中就退回全部——世界规则是硬性约束，
        漏掉会让模型写出违反力量体系的情节，而那属于事实错误而非风格问题。
        """
        if tags:
            matched = [
                record
                for record in self._bible.find_by_tags(
                    project_id, tags, status=None, asset_type="world_rule"
                )
                if record.status in ("canon", "plan")
            ]
            if matched:
                return matched
        return self._bible.list_generation_visible(project_id, "world_rule")

    # ========================================================================
    # 裁剪（规格 11.4）
    # ========================================================================

    def _trim(
        self, ordered: list[_Candidate], budget: int
    ) -> tuple[list[_Candidate], list[TruncatedSource]]:
        """按预算裁剪。规格 11.4：从后往前裁，第 1、2 项不可裁剪。

        候选已按 `(来源顺序, 组内优先级)` 排好，所以「从末尾弹出」同时实现了
        两条规则：先丢语义检索再丢摘要（跨组），组内先丢低权重（组内）。
        不需要两套逻辑。

        可尾部截断的类型（滚动摘要、语义检索）优先截断而不是整条丢弃：
        预算只差 500 token 时丢掉整个 3000 token 的前情，模型就完全失去了
        最近发生了什么——而规格 11.2 第 9 项要的本来就是「原文尾部」。
        """
        working = list(ordered)
        truncated: list[TruncatedSource] = []
        total = sum(c.section.token_count for c in working)

        if total <= budget:
            return working, truncated

        # 不可裁剪项自己就超预算时无法通过丢内容解决（规格 3.4）。
        untrimmable_total = sum(
            c.section.token_count for c in working if c.section.is_untrimmable
        )
        if untrimmable_total > budget:
            names = "、".join(
                SOURCE_LABELS[kind] for kind in UNTRIMMABLE
            )
            raise UntrimmableBudgetError(
                f"不可裁剪的内容（{names}）合计约 {untrimmable_total} token，"
                f"已超过预算上限 {budget} token。这部分不能裁剪，因此无法自动压缩。\n"
                "可以这样处理：提高该能力槽位的上下文预算；"
                "换一个上下文窗口更大的模型；"
                "或精简红线条目——把冗长的说明移到「设立原因」之外的备注里，"
                "红线正文只保留可直接判定的一句话。"
            )

        index = len(working) - 1
        while total > budget and index >= 0:
            candidate = working[index]
            section = candidate.section

            if section.is_untrimmable:
                index -= 1
                continue

            overflow = total - budget

            # 能截断且截断就够 -> 只截尾部，保留其余内容。
            if section.source_type in PARTIALLY_TRUNCATABLE and section.token_count > overflow:
                target = section.token_count - overflow
                kept_text, kept_tokens = self._truncate(section.content, target)
                if kept_tokens > 0:
                    dropped = section.token_count - kept_tokens
                    working[index] = _Candidate(
                        section=section.model_copy(update={
                            "content": kept_text,
                            "token_count": kept_tokens,
                            "truncated": True,
                        }),
                        label=candidate.label,
                    )
                    truncated.append(TruncatedSource(
                        source_type=section.source_type,
                        source_id=section.source_id,
                        label=candidate.label,
                        reason="budget_exceeded",
                        dropped_tokens=dropped,
                        dropped_entirely=False,
                    ))
                    total -= dropped
                    index -= 1
                    continue
                # 截到 0 说明目标太小，落到下面整条丢弃。

            truncated.append(TruncatedSource(
                source_type=section.source_type,
                source_id=section.source_id,
                label=candidate.label,
                reason="budget_exceeded",
                dropped_tokens=section.token_count,
                dropped_entirely=True,
            ))
            total -= section.token_count
            working.pop(index)
            index -= 1

        return working, truncated

    # ========================================================================
    # manifest（规格 11.3）
    # ========================================================================

    def _build_manifest(
        self,
        *,
        considered: list[_Candidate],
        kept: list[_Candidate],
        truncated: list[TruncatedSource],
        unavailable: dict[ContextSourceType, tuple[UnavailableReason, str]],
    ) -> list[SourceManifestEntry]:
        """建完整来源清单。

        规格 11.3 要求这是**完整**清单，用于溯源。因此被裁掉的来源也必须
        在里面——「为什么这次生成没用上那条设定」只能靠它回答。

        整类来源不可用（比如语义检索未启用）也记一条，
        规格 23.1 不允许静默失败。
        """
        kept_index = {
            (c.section.source_type, c.section.source_id): position
            for position, c in enumerate(kept)
        }
        dropped_reason = {
            (t.source_type, t.source_id): t
            for t in truncated
            if t.dropped_entirely
        }

        manifest: list[SourceManifestEntry] = []
        for candidate in considered:
            section = candidate.section
            key = (section.source_type, section.source_id)
            position = kept_index.get(key)

            if position is None:
                record = dropped_reason.get(key)
                manifest.append(SourceManifestEntry(
                    source_type=section.source_type,
                    source_id=section.source_id,
                    label=candidate.label,
                    status=section.status,
                    original_tokens=section.token_count,
                    injected=False,
                    excluded_reason=record.reason if record else "budget_exceeded",
                ))
            else:
                manifest.append(SourceManifestEntry(
                    source_type=section.source_type,
                    source_id=section.source_id,
                    label=candidate.label,
                    status=section.status,
                    original_tokens=section.token_count,
                    injected=True,
                    section_index=position,
                ))

        for kind, (reason, _note) in sorted(
            unavailable.items(), key=lambda item: item[0].value
        ):
            manifest.append(SourceManifestEntry(
                source_type=kind,
                source_id=None,
                label=SOURCE_LABELS[kind],
                original_tokens=0,
                injected=False,
                excluded_reason=reason,
            ))

        return manifest

    # ========================================================================
    # 缓存（规格 11.3：content_hash 用于缓存与复现）
    # ========================================================================

    def _request_key(
        self,
        *,
        project_id: str,
        chapter_id: str,
        job_id: str | None,
        budget_limit: int,
        agent_id: str | None,
        tags: list[str],
        recent_chapter_count: int,
        foreshadow_lookahead: int,
    ) -> str:
        """本次请求的参数指纹。

        含 `job_id` 是刻意的：规格 26.5 的
        `GET /api/jobs/{job_id}/context-packet` 要按 job 查回 packet，
        跨 job 复用同一行 packet 会让这个溯源接口失效。
        缓存的主要收益（同一个 job 内重跑节点、抽卡多候选）不受影响——
        那些场景 job_id 不变。
        """
        parts = [
            "v1", project_id, chapter_id, job_id or "-", str(budget_limit),
            agent_id or "-", ",".join(sorted(tags)),
            str(recent_chapter_count), str(foreshadow_lookahead),
            self.builder_version,
        ]
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
        return f"req:{digest[:40]}"

    def _load_cached(self, cache_key: str, fingerprint: str) -> ContextPacket | None:
        """尝试从缓存恢复。

        **两个键都必须匹配。** fingerprint 不同说明设定或正文改过了，
        必须重新组装——拿陈旧上下文继续生成是这个缓存最危险的失败形态：
        用户以为自己的修改已经生效，实际上模型看到的还是旧设定。
        """
        entry = self._packets.get_cache_entry(cache_key)
        if entry is None or entry["source_fingerprint"] != fingerprint:
            return None

        packet = self._load_packet(entry["packet_id"], project_id=entry["project_id"])
        if packet is None:
            # 缓存指向的 packet 已被删（例如章节删除时 CASCADE）。
            return None

        self._state.record_context_cache_hit(cache_key)
        return packet

    def _load_packet(
        self, packet_id: str, *, project_id: str | None = None
    ) -> ContextPacket | None:
        """从库里还原一份 ContextPacket。"""
        row = self._packets.get(packet_id)
        if row is None:
            return None

        manifest_raw = json.loads(row["source_manifest"])
        manifest = [SourceManifestEntry.model_validate(item) for item in manifest_raw]
        truncated = [
            TruncatedSource.model_validate(item)
            for item in json.loads(row["truncated_sources"])
        ]

        # section 的 status 不在表里（`context_packet_sections` 只有 6 列），
        # 从 manifest 反查。查不到时按 canon —— 落库时只可能是 canon 或 plan。
        status_by_source = {
            (entry.source_type, entry.source_id): entry.status
            for entry in manifest
            if entry.injected and entry.status
        }

        sections: list[ContextSection] = []
        for item in self._packets.list_sections(packet_id):
            kind = ContextSourceType(item["source_type"])
            sections.append(ContextSection(
                source_type=kind,
                source_id=item["source_id"],
                content=item["content"],
                token_count=item["token_count"],
                status=status_by_source.get((kind, item["source_id"]), "canon"),
                # 排序信息不落库，用下标兜住：sections 按 section_idx 取出，
                # 已经是正确顺序，给递增的 group_priority 就能通过顺序校验。
                group_priority=item["section_idx"],
            ))

        resolved_project = project_id or self._project_of(row)
        if resolved_project is None:
            return None

        return ContextPacket(
            packet_id=row["packet_id"],
            project_id=resolved_project,
            chapter_id=row["chapter_id"],
            job_id=row["job_id"],
            sections=sections,
            total_tokens=row["total_tokens"],
            budget_limit=row["budget_limit"],
            truncated_sources=truncated,
            source_manifest=manifest,
            content_hash=row["content_hash"],
            built_at=datetime.fromisoformat(row["built_at"]),
            builder_version=row["builder_version"],
        )

    def _project_of(self, packet_row: dict) -> str | None:
        """回推 packet 所属项目。

        `context_packets` 没有 project_id（迁移 002 的遗留），
        先查缓存索引（迁移 005 有这一列），再退回按章节查。
        """
        for entry in [self._packets.get_cache_entry_by_packet(packet_row["packet_id"])]:
            if entry:
                return entry["project_id"]
        if packet_row["chapter_id"]:
            chapter = self._chapters.get(packet_row["chapter_id"])
            if chapter:
                return chapter["project_id"]
        return None

    # ========================================================================
    # 入口
    # ========================================================================

    def build(
        self,
        *,
        chapter_id: str,
        agent_id: str | None = None,
        job_id: str | None = None,
        budget_limit: int | None = None,
        tags: list[str] | None = None,
        recent_chapter_count: int = 2,
        foreshadow_lookahead: int = 10,
        persist: bool = True,
        use_cache: bool = True,
    ) -> ContextPacket:
        """组装一份 ContextPacket。

        流程：解析预算 → 查缓存 → 取数 → 排序 → 裁剪 → 建 manifest → 落库。

        Raises:
            ContextBuildError: 章节或项目不存在。
            UntrimmableBudgetError: 红线与章节目标本身就超预算（规格 3.4）。
        """
        tags = list(tags or [])
        chapter = self._chapters.get(chapter_id)
        if chapter is None:
            raise ContextBuildError(f"章节 {chapter_id} 不存在，无法组装上下文。")

        project_id = chapter["project_id"]
        if not self._projects.exists(project_id):
            raise ContextBuildError(f"项目 {project_id} 不存在。")

        plan = self.resolve_budget(agent_id=agent_id, explicit_limit=budget_limit)

        cache_key = self._request_key(
            project_id=project_id, chapter_id=chapter_id, job_id=job_id,
            budget_limit=plan.budget_limit, agent_id=agent_id, tags=tags,
            recent_chapter_count=recent_chapter_count,
            foreshadow_lookahead=foreshadow_lookahead,
        )
        fingerprint = self._packets.compute_source_fingerprint(project_id)

        if use_cache:
            cached = self._load_cached(cache_key, fingerprint)
            if cached is not None:
                logger.info("上下文缓存命中：%s", cached.describe_for_log())
                return cached.model_copy(update={"budget_plan": plan})

        gathered = self._gather(
            project_id=project_id, chapter=chapter, tags=tags,
            recent_chapter_count=recent_chapter_count,
            foreshadow_lookahead=foreshadow_lookahead,
        )

        # 空段落不占预算也不进 sections：一条只有标题没有内容的记录
        # 对模型没有价值，却会让 total_tokens 与实际注入量脱节。
        considered = [c for c in gathered.candidates if c.section.token_count > 0]
        considered.sort(key=lambda c: c.section.sort_key)

        kept, budget_truncated = self._trim(considered, plan.budget_limit)
        all_truncated = gathered.pre_truncated + budget_truncated

        sections = [c.section for c in kept]
        manifest = self._build_manifest(
            considered=considered, kept=kept,
            truncated=all_truncated, unavailable=gathered.unavailable,
        )

        packet = ContextPacket(
            packet_id=_new_id(),
            project_id=project_id,
            chapter_id=chapter_id,
            job_id=job_id,
            sections=sections,
            total_tokens=sum(section.token_count for section in sections),
            budget_limit=plan.budget_limit,
            truncated_sources=all_truncated,
            source_manifest=manifest,
            content_hash=compute_content_hash(sections),
            built_at=datetime.now(timezone.utc),
            builder_version=self.builder_version,
            budget_plan=plan,
        )

        if persist:
            self._persist(packet, cache_key=cache_key, fingerprint=fingerprint)

        # 只记摘要，不记内容（规格 19.3）。
        logger.info("上下文已组装：%s", packet.describe_for_log())
        if packet.has_truncation:
            logger.info(
                "本次裁剪 %s 项，共省下约 %s token",
                len(packet.truncated_sources),
                sum(t.dropped_tokens for t in packet.truncated_sources),
            )

        return packet

    def _persist(
        self, packet: ContextPacket, *, cache_key: str, fingerprint: str
    ) -> None:
        """落库。写入经 State Manager，本模块不碰 SQL。"""
        self._state.save_context_packet(
            packet_id=packet.packet_id,
            project_id=packet.project_id,
            chapter_id=packet.chapter_id,
            job_id=packet.job_id,
            total_tokens=packet.total_tokens,
            budget_limit=packet.budget_limit,
            truncated_sources_json=json.dumps(
                [t.model_dump(mode="json") for t in packet.truncated_sources],
                ensure_ascii=False,
            ),
            source_manifest_json=json.dumps(
                [m.model_dump(mode="json") for m in packet.source_manifest],
                ensure_ascii=False,
            ),
            content_hash=packet.content_hash,
            builder_version=packet.builder_version,
            built_at=utcnow_iso(),
            sections=[
                (index, section.source_type.value, section.source_id,
                 section.content, section.token_count)
                for index, section in enumerate(packet.sections)
            ],
            cache_key=cache_key,
            source_fingerprint=fingerprint,
        )

    def load(self, packet_id: str) -> ContextPacket:
        """按 id 取回一份已存的 packet（规格 11.3：用于溯源）。"""
        packet = self._load_packet(packet_id)
        if packet is None:
            raise ContextBuildError(f"上下文 {packet_id} 不存在。")
        return packet
