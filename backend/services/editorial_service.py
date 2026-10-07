"""AI 编辑部面板的状态聚合。

规格依据：第 7 章、第 27 章、18.1、3.6。

## 只读

只有 SELECT。观察面不产生副作用。

## 节点到 Agent 的映射为什么写死在这里

`agent_runs` 只在 Agent 跑**完**之后落行，所以「谁正在跑」查不到——
表里根本还没有那一行。唯一能知道当前状态的是 `jobs.current_node`。

要把节点名翻成 Agent，需要一份映射。这份映射的真相在
`workflows/graph.py` 的 `add_node` 调用与 `main.py` 的 `WorkflowDependencies`
装配里，但那两处是运行时的函数绑定，无法在 SQL 里查。所以这里维护一份
静态表，并有一条测试断言：表里的每个 agent_id 都存在于 `agents` 表，
且表里的每个节点名都出现在 graph.py 里。新增节点忘了更新这里，测试会失败。

## 耗时怎么算

`jobs.updated_at` 在每次节点切换时更新（`JobStore.mark_node`）。所以
「当前节点已耗时」= now - jobs.updated_at。这是真实经过的时间。

不用 `jobs.created_at`：那是整个任务开始的时间，一个任务跑二十个节点，
拿它当「当前节点耗时」会显示成累计值，越到后面越离谱。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from database.connection import Database
from schemas.agent_catalog import ROLE_GROUPS, UNIMPLEMENTED_NOTE, is_implemented, role_group
from schemas.editorial import AgentCard, AgentGroupView, EditorialStatus
from schemas.workflow_policy import SPECIALIST_AGENT_IDS
from workflows.checkpointer import NovelOSCheckpointer

logger = logging.getLogger("novel_os.editorial")

#: 当前产品职责；数据库里的历史分组保持不变。
_GROUPS = ROLE_GROUPS

#: 工作流节点名 → 该节点会用到的 agent_id。
#:
#: 见模块文档「节点到 Agent 的映射为什么写死在这里」。
#: 一个节点可能用多个 Agent（例如 review_editorial 是三视角审校的 Crew）。
_NODE_AGENTS: dict[str, tuple[str, ...]] = {
    "confirm_intent": ("intent_dispatcher",),
    "update_outline": ("outline_director",),
    "plan_chapter": ("plot_planner",),
    "plan_pacing": ("pacing_controller",),
    "plan_foreshadow": ("foreshadow_tracker",),
    "collect_constraints": ("character_keeper", "worldbuilding_keeper"),
    "write_prose": ("prose_writer",),
    "review_editorial": ("reviewer_editor",),
    "review_specialists": (),
    "validate_facts": (),
    "review_selection": ("reviewer_editor",),
    "check_continuity": ("continuity_checker",),
    "check_redline": ("redline_checker",),
    "detect_ai_style": ("ai_style_detector",),
    "revise_draft": ("reviser",),
    # 以下节点是确定性代码，不调用 Agent（规格 7.5）。
    # 显式列成空元组而不是不写：不写会让「这个节点忘了配 Agent」与
    # 「这个节点本来就没有 Agent」无法区分。
    "build_context": (),
    "quality_gate_blueprint": (),
    "aggregate_findings": (),
    "quality_gate_revision": (),
    "apply_revision": (),
    "reset_review_cycle": (),
    "human_review_gate": (),
    "prepare_canon_proposals": (),
    # ------------------------------------------------------------------
    # 选区 / 光标分支（规格 6：选区扩写、润色、重写是创作模式的入口之一）。
    # ------------------------------------------------------------------
    #: 改写 / 扩写 / 润色三合一，用修订 Agent 产出定点改写。
    "rewrite_selection": ("reviser",),
    #: 续写用正文写手，走 v1_continue 那份 prompt（见 agents/prose_continuer.py）。
    "continue_prose": ("prose_writer",),
    "summarize_selection": ("summarizer",),
    #: 选区分支自己的检查节点。名字与整章那两个不同是有意的——同名节点在一张图里
    #: 只能有一个实例，复用会让选区改写跑完流向 aggregate_findings 进而进入整章的
    #: 审校循环（`test_selection_branch_is_isolated_from_chapter_chain` 锁住这条）。
    "check_selection_redline": ("redline_checker",),
    "check_selection_continuity": ("continuity_checker",),
    #: 确定性节点，不调 Agent。
    "confirm_selection_intent": (),
    "build_selection_context": (),
    "persist_selection_patch": (),
}

#: 规格第 7 章的职责列。UI 上每个 Agent 名下的一句话。
#:
#: 这些文案来自规格，不是我编的。改动前先看规格 7.1 到 7.4 的表格。
_DUTIES: dict[str, str] = {
    "chief_editor": "全局质量判断、决定是否进入下一阶段",
    "outline_director": "维护三级大纲，滚动更新近纲",
    "plot_planner": "综合大纲、人物动机、节奏与伏笔，形成章节蓝图",
    "character_keeper": "维护人物动机、关系、成长曲线、知识状态",
    "worldbuilding_keeper": "维护世界规则一致性、力量体系、地理与势力",
    "pacing_controller": "控制爽点密度、章末钩子、情绪曲线",
    "foreshadow_tracker": "埋设、追踪、到期提醒、回收校验",
    "narrative_line_keeper": "维护明线暗线主线支线人物线感情线势力线",
    "skeleton_writer": "按 Blueprint 生成场景骨架",
    "prose_writer": "根据已确认蓝图完整执笔，保持叙述与文风连贯",
    "dialogue_writer": "精写模式下负责对白",
    "action_writer": "精写模式下负责战斗与动作",
    "psychology_writer": "精写模式下负责内心与情绪",
    "ambience_writer": "精写模式下负责场景与氛围",
    "scene_integrator": "合并多写手输出，统一视角与时序",
    "style_enforcer": "按 StyleProfile 统一语感与句式节奏",
    "reviewer_reader": "旧流程的读者视角审稿；默认综合审稿已包含阅读体验",
    "reviewer_professional": "旧流程的专业视角审稿；默认综合审稿已包含结构与逻辑",
    "reviewer_editor": "综合检查设定、人物行为、推进、红线与表达，给出明确修改意见",
    "continuity_checker": "检查与 Canon 的事实冲突",
    "redline_checker": "检查是否违反用户设定的禁止项",
    "ai_style_detector": "检测 AI 腔、模板化、重复句式",
    "naming_normalizer": "检测人名地名术语不一致",
    "memory_extractor": "定稿后提取新增事实与状态变化；可独立绑定本地小模型或 API 模型",
    "reviser": "按 Findings 生成定点修订",
    "summarizer": "整理章节与卷摘要；可独立绑定本地小模型或 API 模型",
    "roundtable_host": "组织多 Agent 讨论并收敛结论",
    "setting_structurer": "输入或讨论设定时整理结构化提案，待作者确认；可独立绑定本地小模型或 API 模型",
    "intent_dispatcher": "判断用户输入意图",
    "conversation_responder": "把查到的数据与你的话组织成回复",
    "agent_router": "根据章节难度决定启用哪些 Agent",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _elapsed_ms(since: str | None) -> int | None:
    """从 ISO 时间戳到现在的毫秒数。解析不出来时返回 None，不猜 0。"""
    if not since:
        return None
    try:
        started = datetime.fromisoformat(since)
    except ValueError:
        logger.debug("时间戳解析失败：%s", since)
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    delta = (_now() - started).total_seconds() * 1000
    # 负数说明时钟回拨或时间戳来自未来，返回 None 而不是一个负耗时。
    return int(delta) if delta >= 0 else None


class EditorialService:
    """编辑部面板聚合。只读。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def status(self, *, project_id: str | None = None) -> EditorialStatus:
        active = self._active_job(project_id)
        running_ids = self._running_agent_ids(active)
        history = self._history()
        bindings = self._bindings()
        job_tokens = self._job_tokens(active["job_id"]) if active else {}

        groups: list[AgentGroupView] = []
        planned: list[AgentCard] = []
        total = 0
        bound = 0
        running_total = 0

        for group_key, group_label in _GROUPS:
            cards: list[AgentCard] = []
            for row in self._agents_in_group(group_key):
                agent_id = row["agent_id"]
                if not is_implemented(agent_id):
                    # 只有种子行的 Agent 不进分组、不进分母：它们永远不会跑，
                    # 算进「已绑定 / 总数」只会让用户以为有一批没配好
                    # （见 schemas/agent_catalog.py）。单独列出，不藏起来——
                    # 规格里有它们，用户要能知道「这一块还没做」。
                    planned.append(self._planned_card(row))
                    continue
                total += 1

                model_name = bindings.get(agent_id)
                if model_name is not None:
                    bound += 1

                stats = history.get(agent_id, {})
                card = self._build_card(
                    row=row,
                    model_name=model_name,
                    stats=stats,
                    is_running=agent_id in running_ids,
                    active=active,
                    tokens=job_tokens.get(agent_id, 0),
                )
                if card.activity == "running":
                    running_total += 1
                cards.append(card)

            groups.append(
                AgentGroupView(
                    group=group_key,
                    label=group_label,
                    agents=cards,
                    running_count=sum(1 for c in cards if c.activity == "running"),
                )
            )

        return EditorialStatus(
            total_agents=total,
            bound_agents=bound,
            running_count=running_total,
            groups=groups,
            planned_agents=planned,
            active_job_id=active["job_id"] if active else None,
            active_job_node=active["current_node"] if active else None,
            active_job_status=active["status"] if active else None,
            active_job_elapsed_ms=(
                _elapsed_ms(active["updated_at"]) if active else None
            ),
            message=self._message(active, running_total, total, bound),
        )

    # ------------------------------------------------------------------
    # 单行
    # ------------------------------------------------------------------

    def _planned_card(self, row: Any) -> AgentCard:
        """未实现的 Agent。不查绑定与运行记录：那些对它没有意义。"""
        agent_id = row["agent_id"]
        return AgentCard(
            agent_id=agent_id,
            agent_name=row["agent_name"],
            agent_group=row["agent_group"],
            capability_slot=row["capability_slot"],
            duty=_DUTIES.get(agent_id, ""),
            activity="unimplemented",
            implemented=False,
            note=UNIMPLEMENTED_NOTE,
        )

    def _build_card(
        self,
        *,
        row: Any,
        model_name: str | None,
        stats: dict[str, Any],
        is_running: bool,
        active: dict[str, Any] | None,
        tokens: int,
    ) -> AgentCard:
        agent_id = row["agent_id"]
        base = {
            "agent_id": agent_id,
            "agent_name": row["agent_name"],
            "agent_group": row["agent_group"],
            "capability_slot": row["capability_slot"],
            "duty": _DUTIES.get(agent_id, ""),
            "last_latency_ms": stats.get("last_latency_ms"),
            "last_run_at": stats.get("last_run_at"),
            "run_count": stats.get("run_count", 0),
            "failed_count": stats.get("failed_count", 0),
            "tokens": tokens,
            "model_name": model_name,
        }

        if model_name is None:
            # 未绑定要明说，不能显示成 idle——那会让用户以为「这次没轮到它」，
            # 而实际是它根本不能运行（规格 3.2、18.5）。
            return AgentCard(
                **base,
                activity="unbound",
                note="所属能力槽位未绑定模型，这个 Agent 现在不能运行。",
            )

        if is_running and active is not None:
            return AgentCard(
                **base,
                activity="running",
                current_node=active["current_node"],
                # 真实经过的时间，不是进度估算。
                elapsed_ms=_elapsed_ms(active["updated_at"]),
            )

        if stats.get("run_count", 0) == 0:
            return AgentCard(
                **base,
                activity="never_run",
                note="还没有运行记录。",
            )

        # 本次任务里跑过且失败过的，优先报失败——失败要显眼。
        if active is not None and stats.get("failed_in_job", {}).get(active["job_id"]):
            return AgentCard(
                **base,
                activity="failed",
                note=stats.get("last_error"),
            )

        if active is not None and tokens > 0:
            return AgentCard(**base, activity="done")

        return AgentCard(**base, activity="idle")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def _agents_in_group(self, group: str) -> list[Any]:
        rows = self._db.query_all(
            """
            SELECT agent_id, agent_name, agent_group, capability_slot
              FROM agents
             ORDER BY rowid
            """,
        )
        return [row for row in rows if role_group(row["agent_id"]) == group]

    def _active_job(self, project_id: str | None) -> dict[str, Any] | None:
        """当前正在跑的任务。

        取 running 优先，其次 awaiting_user / paused——后两者不在跑，
        但用户需要知道卡在哪个节点。
        """
        sql = """
            SELECT job_id, project_id, chapter_id, thread_id, status, current_node,
                   created_at, updated_at
              FROM jobs
             WHERE status IN ('running','awaiting_user','paused')
        """
        params: list[Any] = []
        if project_id:
            sql += " AND project_id = ?"
            params.append(project_id)
        sql += """
             ORDER BY CASE status
                        WHEN 'running' THEN 0
                        WHEN 'awaiting_user' THEN 1
                        ELSE 2
                      END,
                      updated_at DESC
             LIMIT 1
        """
        row = self._db.query_one(sql, params)
        return dict(row) if row is not None else None

    def _running_agent_ids(self, active: dict[str, Any] | None) -> set[str]:
        """当前节点会用到哪些 Agent。

        只有 `status='running'` 才算在跑：awaiting_user 与 paused 时
        节点名还在，但没有任何 Agent 在动，把它们标成 running 会让
        呼吸点一直呼吸而实际什么都没发生。
        """
        if active is None or active["status"] != "running":
            return set()
        node = active["current_node"]
        if not node:
            return set()
        if node in {"review_editorial", "review_specialists"}:
            checkpoint = NovelOSCheckpointer(self._db, job_id=active["job_id"]).get_tuple(
                {"configurable": {"thread_id": active["thread_id"]}}
            )
            values = dict(checkpoint.checkpoint.get("channel_values", {})) if checkpoint else {}
            if node == "review_editorial" and values.get("workflow_profile", "legacy") != "compact":
                return {"reviewer_reader", "reviewer_professional", "reviewer_editor"}
            if node == "review_specialists":
                intent = values.get("intent_request") or {}
                payload = intent.get("payload") if isinstance(intent.get("payload"), dict) else intent
                return {SPECIALIST_AGENT_IDS[check] for check in payload.get("specialist_checks", [])
                        if check in SPECIALIST_AGENT_IDS}
        mapped = _NODE_AGENTS.get(node)
        if mapped is None:
            # 未知节点名：不猜。记一条日志，界面上就没有 Agent 显示为 running。
            logger.debug("节点 %s 没有 Agent 映射，编辑部面板不标记运行中", node)
            return set()
        return set(mapped)

    def _history(self) -> dict[str, dict[str, Any]]:
        """每个 Agent 的历史统计。"""
        rows = self._db.query_all(
            """
            SELECT agent_id,
                   COUNT(*) AS run_count,
                   SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END) AS failed_count,
                   MAX(created_at) AS last_run_at
              FROM agent_runs
             GROUP BY agent_id
            """
        )
        stats: dict[str, dict[str, Any]] = {}
        for row in rows:
            stats[row["agent_id"]] = {
                "run_count": int(row["run_count"] or 0),
                "failed_count": int(row["failed_count"] or 0),
                "last_run_at": row["last_run_at"],
            }

        # 最近一次成功运行的耗时。作为「大概还要多久」的参照，
        # 所以只取成功的：失败往往是超时或立刻报错，两者都不代表正常耗时。
        latency_rows = self._db.query_all(
            """
            SELECT agent_id, latency_ms
              FROM agent_runs AS outer_run
             WHERE status = 'ok'
               AND latency_ms IS NOT NULL
               AND created_at = (
                     SELECT MAX(created_at) FROM agent_runs
                      WHERE agent_id = outer_run.agent_id
                        AND status = 'ok'
                        AND latency_ms IS NOT NULL
                   )
             GROUP BY agent_id
            """
        )
        for row in latency_rows:
            stats.setdefault(row["agent_id"], {})["last_latency_ms"] = int(
                row["latency_ms"]
            )

        error_rows = self._db.query_all(
            """
            SELECT agent_id, error_detail, job_id
              FROM agent_runs AS outer_run
             WHERE status != 'ok'
               AND created_at = (
                     SELECT MAX(created_at) FROM agent_runs
                      WHERE agent_id = outer_run.agent_id AND status != 'ok'
                   )
             GROUP BY agent_id
            """
        )
        for row in error_rows:
            bucket = stats.setdefault(row["agent_id"], {})
            bucket["last_error"] = row["error_detail"]
            bucket.setdefault("failed_in_job", {})[row["job_id"]] = True

        return stats

    def _bindings(self) -> dict[str, str]:
        """每个 Agent 当前解析到的 wire model ID。

        与 `ModelResolver` 同一套优先级，但这里只查前三级里**已存在**的绑定，
        不做兼容性校验——面板只要知道「有没有可用模型」。

        只算启用的模型与启用的 Provider：绑了一个被禁用的模型等于没绑，
        显示成已绑定会让用户以为能跑。
        """
        rows = self._db.query_all(
            """
            SELECT a.agent_id,
                   COALESCE(mci_agent.wire_model_id, mc_agent.model_name,
                            mci_slot.wire_model_id, mc_slot.model_name) AS wire_model_id
              FROM agents a
              -- 第 2 级：Agent 独立绑定
              LEFT JOIN agent_model_bindings amb ON amb.agent_id = a.agent_id
              LEFT JOIN model_configs mc_agent
                     ON mc_agent.model_config_id = amb.model_config_id
                    AND mc_agent.enabled = 1
              LEFT JOIN model_providers p_agent
                     ON p_agent.provider_id = mc_agent.provider_id
                    AND p_agent.enabled = 1
              LEFT JOIN model_config_identity mci_agent
                     ON mci_agent.model_config_id = mc_agent.model_config_id
              -- 第 3 级：能力槽位绑定
              LEFT JOIN capability_bindings cb
                     ON cb.capability_slot = a.capability_slot
              LEFT JOIN model_configs mc_slot
                     ON mc_slot.model_config_id = cb.model_config_id
                    AND mc_slot.enabled = 1
              LEFT JOIN model_providers p_slot
                     ON p_slot.provider_id = mc_slot.provider_id
                    AND p_slot.enabled = 1
              LEFT JOIN model_config_identity mci_slot
                     ON mci_slot.model_config_id = mc_slot.model_config_id
             WHERE (p_agent.provider_id IS NOT NULL OR p_slot.provider_id IS NOT NULL)
            """
        )
        return {
            row["agent_id"]: row["wire_model_id"]
            for row in rows
            if row["wire_model_id"]
        }

    def _job_tokens(self, job_id: str) -> dict[str, int]:
        """本次任务里每个 Agent 消耗的 token。"""
        rows = self._db.query_all(
            """
            SELECT agent_id,
                   SUM(COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)) AS total
              FROM agent_runs
             WHERE job_id = ?
             GROUP BY agent_id
            """,
            (job_id,),
        )
        return {row["agent_id"]: int(row["total"] or 0) for row in rows}

    def _message(
        self,
        active: dict[str, Any] | None,
        running: int,
        total: int,
        bound: int,
    ) -> str:
        if bound == 0:
            return "还没有 Agent 绑定到可用模型。先到「模型与设置」里配置。"
        if active is None:
            return f"{bound}/{total} 个 Agent 已就绪，当前没有运行中的任务。"
        if active["status"] == "awaiting_user":
            return "任务停在等你处理的节点上。"
        if active["status"] == "paused":
            return "任务已暂停。"
        if running == 0:
            # running 状态但节点没映射到 Agent：那是确定性节点（规格 7.5）。
            node = active["current_node"] or "未知节点"
            return f"正在执行 {node}，这一步由确定性代码完成，不调用 Agent。"
        return f"{running} 个 Agent 正在工作。"
