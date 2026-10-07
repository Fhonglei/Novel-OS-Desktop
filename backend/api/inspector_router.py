"""右栏审校面板与控制台用量的只读接口。

规格依据：第 18.1 节（右栏 AI 编辑部面板、底部控制台 token 用量）、
第 8.1 节第 10-12 步（三视角审校）、第 7.1 节（伏笔到期告警）、
第 11.2 节（上下文来源）、第 16 章第 8 项（故事健康报告）。

## 为什么单开一个 router

这批接口的共同点是「服务于某一块面板」，而不是「属于某个领域」：
它们跨 findings、bible_assets、agent_runs、chapters 好几张表做只读聚合。
硬塞进 bible_router 或 jobs_router 会让那两个文件的职责变模糊——
bible_router 是 16 类资产的 CRUD，jobs_router 是任务生命周期，
两者都不该开始承担「右栏第三个面板需要什么」。

## 全部只读

本文件没有任何写操作，也不 import StateManager。面板只呈现，
用户的每一次决定都仍然走各自领域已有的确认入口（规格最高原则 11、12）。

## 空结果必须说清原因

这批面板最容易出的错不是取不到数，而是取到 0 条却让用户以为功能坏了。
所以每个响应都带一句中文 `message`，并用独立字段区分
「跑过但没问题」与「还没跑过」。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from database.connection import Database
from database.repositories import (
    BibleRepository,
    ChapterContextRepository,
    ChapterRepository,
    InspectorRepository,
    JobRepository,
    ProjectRepository,
    StoryHealthRepository,
    UsageRepository,
)
from schemas.chapter_context import (
    ChapterContextResponse,
    ChapterContextUnavailable,
    ChapterEntityRef,
    ChapterForeshadowRef,
    ChapterIdentity,
    ChapterNeighbor,
    ChapterOutlineRef,
)
from schemas.inspector import (
    ActivityLogEntry,
    ActivityLogResponse,
    AiStyleFindingsResponse,
    ChapterFindingMatrixResponse,
    ChapterMetricView,
    ChapterReviewReportResponse,
    FindingCategoryStatus,
    FindingMatrixCell,
    FindingReviewRoundView,
    FindingsByChapterResponse,
    FindingView,
    ForeshadowReminder,
    ForeshadowRemindersResponse,
    JobNodeEventsResponse,
    NamingConsistencyReport,
    ReviewDimension,
    ReviewPerspective,
    StoryHealthReport,
    ThreePerspectiveReviewResponse,
    UsageByAgent,
    UsageByDay,
    UsageRunView,
    UsageSummaryResponse,
    as_bool,
)
from services.finding_review_scope import completed_sources_by_version, select_review_rounds, current_draft_reviewed
from services.naming_consistency_service import NamingConsistencyService

logger = logging.getLogger(__name__)

#: 三视角审校的 Agent 与中文标签（迁移 003 的种子行）。
#: 顺序即界面顺序：读者最先，因为它回答「读者会不会想看下一章」。
REVIEW_PERSPECTIVES: tuple[tuple[str, str], ...] = (
    ("reviewer_reader", "读者视角"),
    ("reviewer_professional", "专业视角"),
    ("reviewer_editor", "编辑视角"),
)

# 同一个模型绑定兼容旧编辑视角；只有完成轮的标记才能证明它执行了综合审稿。
COMPREHENSIVE_REVIEW_SOURCE = "comprehensive_review"

#: findings 的严重度档位。响应里恒定返回这三档（含 0），
#: 否则前端得判断「键在不在」而不是读数值。
SEVERITIES: tuple[str, ...] = ("blocker", "major", "minor")

# 与审核报告 DTO 公布的计数公式一致，分数不参与提交门禁。
_PENALTY = {"blocker": 25, "major": 8, "minor": 2}


def _score_of(items: list[FindingView]) -> float:
    return round(max(0, 100 - sum(_PENALTY.get(item.severity, 0) for item in items)) / 10, 1)

#: 类别 → 负责产出它的 Agent。矩阵靠它判断「这一列查过吗」。
#:
#: 取值与 `FindingCategory` 枚举、以及迁移 002 findings 表的 CHECK 约束
#: 逐项对齐（`test_inspector_api` 有守卫钉住三者一致）。
#:
#: ## naming 那一行是空的，这是实情不是遗漏
#:
#: 规格 7.3 有「命名归一化 Agent」，`FindingCategory` 与 CHECK 约束里也都有
#: `naming`，但 `workflows/graph.py` 里**没有对应节点**——没有任何节点能产出
#: 这个类别的 finding。所以它永远是「没查过」。
#:
#: 空元组把这件事如实表达出来，而不是让那一列显示成「没问题」。
#: 这是规格与实现的一处真实差距，补节点之前它就该这么显示。
#:
#: 设定库内部的命名冲突另有确定性检查（`GET /projects/{id}/naming-consistency`），
#: 但它查的是登记而不是本章正文、也不写 findings，不能拿来把这一列标成「查过」。
CATEGORY_SOURCES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("logic", ("reviewer_professional", COMPREHENSIVE_REVIEW_SOURCE)),
    ("character", ("reviewer_professional", "character_keeper", COMPREHENSIVE_REVIEW_SOURCE)),
    ("pacing", ("reviewer_editor", "pacing_controller", COMPREHENSIVE_REVIEW_SOURCE)),
    ("style", ("reviewer_editor", "reviewer_reader", COMPREHENSIVE_REVIEW_SOURCE)),
    ("fact", ("continuity_checker", "fact_validation", COMPREHENSIVE_REVIEW_SOURCE)),
    ("redline", ("redline_checker", COMPREHENSIVE_REVIEW_SOURCE)),
    ("ai_style", ("ai_style_detector",)),
    ("naming", ()),
)


def _source_markers(source_agent: str) -> set[str]:
    """筛选真实意见归属时，也读取同一执行者明确记录的职责标记。"""
    aliases = {"reviewer_editor": COMPREHENSIVE_REVIEW_SOURCE, "continuity_checker": "fact_validation"}
    return {source_agent, aliases[source_agent]} if source_agent in aliases else {source_agent}

#: 类别的中文列名。矩阵表头用它。
CATEGORY_LABELS: dict[str, str] = {
    "logic": "逻辑",
    "character": "人物",
    "pacing": "节奏",
    "style": "文风",
    "fact": "事实",
    "redline": "红线",
    "ai_style": "AI 味",
    "naming": "命名",
}

#: 严重度的中文行名。
SEVERITY_LABELS: dict[str, str] = {
    "blocker": "阻塞",
    "major": "较重",
    "minor": "轻微",
}

#: 伏笔提醒默认往后看多少章。10 章约等于一周的更新量，
#: 再远的提醒会变成噪音——用户此刻还改不到那里。
DEFAULT_LOOKAHEAD = 10

#: `agent_runs.status` 四态的中文说法（迁移 002 的 CHECK 约束）。
#:
#: 四态要说成四句不同的话。设计稿上创作日志那一列全是绿对勾，
#: 但实际记录里 schema_error 与 model_error 是两回事：前者是模型回了东西
#: 但不符合契约（该重试或换 prompt），后者是调用本身失败（该看网络与配置）。
#: 混成一个「失败」会让用户不知道下一步该做什么。
_RUN_STATUS_LABELS: dict[str, str] = {
    "ok": "成功",
    "schema_error": "输出不合契约",
    "model_error": "调用失败",
    "blocked": "被拦下",
}

#: agent_group 的中文标签。与 `services/editorial_service.py` 的 `_GROUPS`
#: 同一套文案——同一个分组在两个面板里叫不同的名字会让人以为是两回事。
_AGENT_GROUP_LABELS: dict[str, str] = {
    "planning": "规划与决策",
    "writing": "写作",
    "review": "审校",
    "memory": "记忆与后处理",
}


# ========================================================================
# 依赖
# ========================================================================


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail="数据库尚未就绪，请稍后重试。",
        )
    return database


def _require_project(request: Request, project_id: str) -> dict[str, Any]:
    project = ProjectRepository(_db(request)).get(project_id)
    if project is None:
        raise HTTPException(
            status_code=404,
            detail=f"项目 {project_id} 不存在。请在顶栏重新选择项目。",
        )
    return project


def _require_chapter(request: Request, chapter_id: str) -> dict[str, Any]:
    chapter = ChapterRepository(_db(request)).get(chapter_id)
    if chapter is None:
        raise HTTPException(
            status_code=404,
            detail=f"章节 {chapter_id} 不存在。请在左栏重新选择章节。",
        )
    return chapter


def _require_job(request: Request, job_id: str) -> dict[str, Any]:
    job = JobRepository(_db(request)).get(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail=f"任务 {job_id} 不存在。它可能属于已删除的项目。",
        )
    return job


def _to_finding(row: dict[str, Any]) -> FindingView:
    return FindingView(
        finding_id=row["finding_id"],
        job_id=row["job_id"],
        chapter_id=row.get("chapter_id"),
        source_agent=row["source_agent"],
        category=row["category"],
        severity=row["severity"],
        finding_kind=row.get("finding_kind") or "defect",
        span_start=row.get("span_start"),
        span_end=row.get("span_end"),
        description=row["description"],
        evidence=row.get("evidence"),
        suggestion=row.get("suggestion"),
        auto_fixable=as_bool(row.get("auto_fixable")),
        resolved=as_bool(row.get("resolved")),
        superseded_at=row.get("superseded_at"),
        superseded_reason=row.get("superseded_reason"),
        revision_round=int(row.get("revision_round") or 0),
        review_id=row.get("review_id"),
        review_batch_id=row.get("review_batch_id"),
        source_candidate_id=row.get("source_candidate_id"),
        source_draft_hash=row.get("source_draft_hash"),
        created_at=str(row["created_at"]),
    )


def _payload_of(record: Any) -> dict[str, Any]:
    """AssetRecord.payload 取成 dict。

    Repository 返回的 payload 可能已经是 dict，也可能仍是 JSON 文本
    （取决于走的是哪条查询路径）。两种都容忍，取不出来就给空 dict——
    伏笔面板宁可少显示一个字段，也不该因为一条脏数据整个 500。
    """
    payload = getattr(record, "payload", None)
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str) and payload.strip():
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            logger.warning("资产 payload 不是合法 JSON，已按空处理")
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def build_inspector_router() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["inspector"])

    # ====================================================================
    # 审校意见
    # ====================================================================

    @router.get("/projects/{project_id}/agent-center")
    def agent_center(project_id: str, request: Request,
                     limit: int = Query(default=30, ge=1, le=100),
                     offset: int = Query(default=0, ge=0)) -> dict:
        from services.agent_center import AgentCenterService
        _require_project(request, project_id)
        return AgentCenterService(_db(request)).list(
            project_id, limit, offset,
            can_resume=getattr(request.app.state, "job_executor", None) is not None,
        )

    @router.get(
        "/chapters/{chapter_id}/findings", response_model=FindingsByChapterResponse
    )
    def list_chapter_findings(
        request: Request,
        chapter_id: str,
        category: str | None = None,
        include_resolved: bool = False,
        source_agent: str | None = None,
        revision_round: int | None = Query(default=None, ge=0),
        source_candidate_id: str | None = None,
        source_draft_hash: str | None = None,
        unrecorded_version: bool = False,
    ) -> FindingsByChapterResponse:
        """某章的审校意见（右栏 Findings 面板）。

        跨 job 汇总：一章可能被生成、审校、修订多轮，只看最后一个 job
        会漏掉前几轮尚未解决的意见。
        """
        _require_chapter(request, chapter_id)
        db = _db(request)
        repo = JobRepository(db)
        rows = repo.list_findings_by_chapter(
            chapter_id, category=category, include_resolved=include_resolved,
            source_agent=source_agent, revision_round=revision_round,
            source_candidate_id=source_candidate_id, source_draft_hash=source_draft_hash,
            unrecorded_version=unrecorded_version,
        )
        items = [_to_finding(row) for row in rows]

        by_severity = {level: 0 for level in SEVERITIES}
        by_category: dict[str, int] = {}
        for item in items:
            by_severity[item.severity] = by_severity.get(item.severity, 0) + 1
            by_category[item.category] = by_category.get(item.category, 0) + 1

        rounds = repo.list_finding_review_rounds(chapter_id, include_history=include_resolved)
        selected_rounds = select_review_rounds(
            rounds, revision_round=revision_round, source_candidate_id=source_candidate_id,
            source_draft_hash=source_draft_hash, unrecorded_version=unrecorded_version,
        )
        has_any_run = bool(rows or any(
            source_agent is None or _source_markers(source_agent) & set(row["checked_sources"]) for row in selected_rounds
        ))
        if source_agent is None and revision_round is None and source_candidate_id is None and source_draft_hash is None and not unrecorded_version:
            has_any_run = InspectorRepository(db).chapter_has_review(chapter_id)
        if items:
            blockers = by_severity.get("blocker", 0)
            message = f"共 {len(items)} 条审校记录（含历史，只读回看）。" if include_resolved else (
                f"共 {len(items)} 条待处理意见"
                + (f"，其中 {blockers} 条是必须处理的阻塞项。" if blockers else "。")
            )
        elif has_any_run:
            message = "所选范围有审校记录，没有可显示的意见。" if include_resolved else "这一章审校过，当前没有待处理意见。"
        else:
            message = "这一章暂无完整审校记录，因此没有意见可显示。"

        return FindingsByChapterResponse(
            current_draft_reviewed=current_draft_reviewed(db, chapter_id),
            chapter_id=chapter_id,
            items=items,
            by_severity=by_severity,
            by_category=by_category,
            review_rounds=[FindingReviewRoundView.model_validate(row) for row in rounds],
            has_any_run=has_any_run,
            message=message,
        )

    @router.get(
        "/chapters/{chapter_id}/review-report",
        response_model=ChapterReviewReportResponse,
    )
    def get_review_report(
        request: Request, chapter_id: str
    ) -> ChapterReviewReportResponse:
        """章节审核报告（设计稿图 1 右下角）。

        综合分与各维度分**由代码按 findings 计数算**，不是模型打的——
        理由见 `ChapterReviewReportResponse` 的类文档。门禁仍然只看 blocker
        数量与用户确认（规格 17.2），分数不参与判定。
        """
        _require_chapter(request, chapter_id)
        db = _db(request)
        repo = JobRepository(db)
        rows = repo.list_findings_by_chapter(chapter_id)
        items = [_to_finding(row) for row in rows]
        version_sources = completed_sources_by_version(repo.list_finding_review_rounds(chapter_id), rows)
        has_any_run = InspectorRepository(db).chapter_has_review(chapter_id)

        by_severity: dict[str, list[FindingView]] = {level: [] for level in SEVERITIES}
        for item in items:
            by_severity.setdefault(item.severity, []).append(item)

        dimensions: list[ReviewDimension] = []
        for category, agent_ids in CATEGORY_SOURCES:
            same = [item for item in items if item.category == category]
            blockers = sum(1 for item in same if item.severity == "blocker")
            checked = bool(version_sources) and all(sources & set(agent_ids) for sources in version_sources)
            dimensions.append(ReviewDimension(
                category=category,
                label=CATEGORY_LABELS.get(category, category),
                score=_score_of(same),
                finding_count=len(same),
                blocker_count=blockers,
                checked=checked,
            ))

        overall = _score_of(items) if has_any_run else None
        return ChapterReviewReportResponse(
            chapter_id=chapter_id,
            overall=overall,
            stars=None if overall is None else round(overall / 2, 1),
            dimensions=dimensions,
            blocker_count=len(by_severity.get("blocker", [])),
            major_count=len(by_severity.get("major", [])),
            minor_count=len(by_severity.get("minor", [])),
            blockers=by_severity.get("blocker", []),
            majors=by_severity.get("major", []),
            minors=by_severity.get("minor", []),
            has_any_run=has_any_run,
            score_basis=(
                f"按待处理意见计数得出：100 分起，每条阻塞项 −{_PENALTY['blocker']}、"
                f"较重 −{_PENALTY['major']}、轻微 −{_PENALTY['minor']}，折算到 10 分制。"
                "它是计数公式，不是质量判断——门禁只看阻塞项数量与你的确认。"
            ),
            message=(
                "这一章暂无完整审校记录，所以还没有报告。" if not has_any_run
                else "这一章审校过，没有待处理意见。" if not items
                else f"共 {len(items)} 条待处理意见。"
            ),
        )

    @router.get(
        "/chapters/{chapter_id}/finding-matrix",
        response_model=ChapterFindingMatrixResponse,
    )
    def get_finding_matrix(
        request: Request, chapter_id: str,
        include_resolved: bool = False,
        source_agent: str | None = None,
        revision_round: int | None = Query(default=None, ge=0),
        source_candidate_id: str | None = None,
        source_draft_hash: str | None = None,
        unrecorded_version: bool = False,
    ) -> ChapterFindingMatrixResponse:
        """章节维度状态矩阵：严重度 × 类别。

        ## 为什么不做 0–100 评分

        规格 17.2：不使用无法校准的百分制总分作为唯一门禁。库层已经强制这条
        （findings 表没有 score 列）。这里保持一致：只给计数与查验状态。

        真实理由不止是「规格这么写」：同一章跑两次会得 84 和 91，那 7 分之差是
        采样噪声；换审校模型所有分数会整体漂移；而看到「节奏 84」的用户不会再去
        读那三条可动手改的意见——分数会把 findings 挤掉。

        ## 每格三态，不是两态

        计数 0 有两种含义：「查过没问题」与「根本没查」。后者显示成前者就是凭空
        捏造结论。所以 `category_status` 逐类给出 `checked`，只读所选稿件和轮次
        的成功来源。不能把其他候选或历史调用的成功沿用到当前稿件。
        """
        _require_chapter(request, chapter_id)
        db = _db(request)
        repo = JobRepository(db)
        rows = repo.list_findings_by_chapter(
            chapter_id, include_resolved=include_resolved, source_agent=source_agent,
            revision_round=revision_round, source_candidate_id=source_candidate_id,
            source_draft_hash=source_draft_hash, unrecorded_version=unrecorded_version,
        )
        rounds = select_review_rounds(
            repo.list_finding_review_rounds(chapter_id, include_history=include_resolved),
            revision_round=revision_round, source_candidate_id=source_candidate_id,
            source_draft_hash=source_draft_hash, unrecorded_version=unrecorded_version,
        )
        version_sources = completed_sources_by_version(rounds, rows)
        items = [_to_finding(row) for row in rows]

        # 按 (严重度, 类别) 归格。只收非空格子，空格子由前端补。
        buckets: dict[tuple[str, str], FindingMatrixCell] = {}
        for item in items:
            key = (item.severity, item.category)
            cell = buckets.get(key)
            if cell is None:
                cell = FindingMatrixCell(severity=item.severity, category=item.category)
                buckets[key] = cell
            cell.count += 1
            cell.finding_ids.append(item.finding_id)
            # finding_kind 是与 severity 正交的维度（增补文档 4.3）。
            # 旧数据没有这一列时按 defect 计，与 schema 的默认值一致。
            if getattr(item, "finding_kind", "defect") == "flat":
                cell.flat_count += 1
            else:
                cell.defect_count += 1

        status: list[FindingCategoryStatus] = []
        for category, agent_ids in CATEGORY_SOURCES:
            if not agent_ids:
                # naming：图里没有节点能产出它，见 CATEGORY_SOURCES 的说明。
                status.append(FindingCategoryStatus(
                    category=category,
                    checked=False,
                    # 设定库那一半有确定性检查，但它是项目级的、不产出 finding，
                    # 所以这一格仍是「没查过」，只把用户指向那个面板。
                    reason=(
                        "本章正文的命名问题没有自动检查（命名归一化 Agent 尚未实现）；"
                        "设定库内的重名与别名冲突见「命名一致性」面板。"
                    ),
                ))
                continue
            requested_agents = _source_markers(source_agent) & set(agent_ids) if source_agent else set(agent_ids)
            checked = bool(version_sources) and all(sources & requested_agents for sources in version_sources)
            if checked:
                scope_note = "仅完成规则与统计层，未执行模型层检测。" if category == "ai_style" else None
                if category == "fact":
                    completed = set.intersection(*version_sources) & requested_agents
                    if "fact_validation" in completed:
                        scope_note = (
                            "综合审稿与确定性事实规则校验均已完成。"
                            if COMPREHENSIVE_REVIEW_SOURCE in completed else "已完成确定性事实规则校验。"
                        )
                    elif COMPREHENSIVE_REVIEW_SOURCE in completed:
                        scope_note = "综合审稿已检查事实连续性。"
                status.append(FindingCategoryStatus(
                    category=category, checked=True,
                    scope_note=scope_note,
                ))
                continue
            # 没查过：可选槽位未绑定与「这一步没跑」是两种原因，要分开说。
            # 规格 3.1：可选槽位未绑定时降级运行并在 UI 明示，不得静默跳过。
            if not requested_agents:
                reason = "所选来源不负责这一类检查。"
            elif any(not row.get("source_draft_hash") for row in rounds) or any(not row.get("source_draft_hash") for row in rows):
                reason = "所选记录的版本来源未记录，无法确认这一类已检查。"
            elif category == "ai_style" and not InspectorRepository(db).slot_is_bound("ai_style_detection"):
                reason = "所选稿件尚未完成规则与统计检查；模型层检测的能力槽位也未绑定。"
            else:
                reason = "所选稿件中有尚未成功完成这一类检查的版本。"
            status.append(FindingCategoryStatus(
                category=category, checked=False, reason=reason,
            ))

        has_any_run = bool(rows or any(
            source_agent is None or _source_markers(source_agent) & set(row["checked_sources"]) for row in rounds
        ))
        if source_agent is None and revision_round is None and source_candidate_id is None and source_draft_hash is None and not unrecorded_version:
            has_any_run = InspectorRepository(db).chapter_has_review(chapter_id)
        checked_count = sum(1 for s in status if s.checked)
        if not has_any_run:
            message = (
                f"已完成 {checked_count} 类检查，本章暂无完整审校记录。" if checked_count
                else "这一章暂无完整审校记录，各项检查尚未完成。"
            )
        elif not items:
            message = (
                f"已查 {checked_count} 类，都没有待处理意见。"
                f"其余 {len(status) - checked_count} 类还没查过。"
            )
        else:
            blockers = sum(c.count for c in buckets.values() if c.severity == "blocker")
            message = (
                f"共 {len(items)} 条待处理意见，已查 {checked_count} 类"
                + (f"，其中 {blockers} 条是必须处理的阻塞项。" if blockers else "。")
            )
        if include_resolved:
            message = f"历史回看：所选范围共 {len(items)} 条记录，已确认 {checked_count} 类检查覆盖；仅供回看。"

        return ChapterFindingMatrixResponse(
            current_draft_reviewed=current_draft_reviewed(db, chapter_id),
            chapter_id=chapter_id,
            cells=list(buckets.values()),
            severities=list(SEVERITIES),
            categories=[category for category, _ in CATEGORY_SOURCES],
            category_status=status,
            has_any_run=has_any_run,
            message=message,
        )

    @router.get(
        "/chapters/{chapter_id}/review", response_model=ThreePerspectiveReviewResponse
    )
    def get_three_perspective_review(
        request: Request, chapter_id: str
    ) -> ThreePerspectiveReviewResponse:
        """按当前稿件真实完成的流程展示综合审稿或历史三视角。"""
        _require_chapter(request, chapter_id)
        db = _db(request)
        repo = JobRepository(db)
        current_rows = repo.list_findings_by_chapter(chapter_id)
        rounds = repo.list_finding_review_rounds(chapter_id)
        version_sources = completed_sources_by_version(rounds, current_rows)
        comprehensive_round_ids = {
            row["review_id"] for row in rounds
            if COMPREHENSIVE_REVIEW_SOURCE in row["checked_sources"]
        }
        has_comprehensive = bool(comprehensive_round_ids)
        # 综合审稿的 reviewer_editor 不是额外跑了一次旧编辑视角。
        legacy_rounds = [
            {**row, "checked_sources": [
                source for source in row["checked_sources"]
                if source != COMPREHENSIVE_REVIEW_SOURCE
                and not (source == "reviewer_editor" and row["review_id"] in comprehensive_round_ids)
            ]} for row in rounds
        ]
        legacy_sources = completed_sources_by_version(legacy_rounds, current_rows)
        legacy_rows = [
            row for row in current_rows
            if row["source_agent"] != "reviewer_editor" or row.get("review_id") not in comprehensive_round_ids
        ]
        legacy_agent_ids = {agent_id for agent_id, _ in REVIEW_PERSPECTIVES}
        show_legacy = not has_comprehensive or any(
            sources & legacy_agent_ids for sources in legacy_sources
        ) or any(row["source_agent"] in legacy_agent_ids for row in legacy_rows)

        perspectives: list[ReviewPerspective] = []
        ran_count = 0
        total_items = 0
        if has_comprehensive:
            rows = [row for row in current_rows if row["source_agent"] == "reviewer_editor"
                    and row.get("review_id") in comprehensive_round_ids]
            has_run = bool(version_sources) and all(COMPREHENSIVE_REVIEW_SOURCE in sources for sources in version_sources)
            items = [_to_finding(row) for row in rows]
            total_items += len(items)
            ran_count += int(has_run)
            perspectives.append(ReviewPerspective(
                agent_id=COMPREHENSIVE_REVIEW_SOURCE, label="综合审稿", has_run=has_run, items=items,
            ))
        for agent_id, label in (REVIEW_PERSPECTIVES if show_legacy else ()):
            rows = [row for row in legacy_rows if row["source_agent"] == agent_id]
            # Crew 的空意见也有成功来源；旧调用和其他候选都不能替当前稿盖章。
            has_run = bool(legacy_sources) and all(agent_id in sources for sources in legacy_sources)
            if has_run:
                ran_count += 1
            items = [_to_finding(row) for row in rows]
            total_items += len(items)
            perspectives.append(
                ReviewPerspective(
                    agent_id=agent_id, label=label, has_run=has_run, items=items
                )
            )

        if any(not row.get("source_draft_hash") for row in [*rounds, *current_rows]):
            message = "现有审校记录的版本来源未记录，暂不能确认各视角完成状态；已有意见仍可回看。"
        elif has_comprehensive:
            message = (
                "综合审稿已完成，当前没有待处理意见。" if perspectives[0].has_run and total_items == 0
                else f"综合审稿已完成，共 {total_items} 条待处理意见。" if perspectives[0].has_run
                else "已有综合审稿记录，部分稿件尚未完成；请按候选版本核对检查范围。"
            )
        elif ran_count == 0:
            message = "三个审校视角都还没完成。可以在章节生成向导里发起审校。"
        elif total_items == 0:
            message = f"已跑过 {ran_count} 个视角，都没有提出待处理意见。"
        else:
            message = f"已跑过 {ran_count} 个视角，共 {total_items} 条待处理意见。"

        return ThreePerspectiveReviewResponse(
            current_draft_reviewed=current_draft_reviewed(db, chapter_id),
            chapter_id=chapter_id, perspectives=perspectives, message=message
        )

    @router.get(
        "/chapters/{chapter_id}/ai-style", response_model=AiStyleFindingsResponse
    )
    def get_ai_style_findings(
        request: Request, chapter_id: str
    ) -> AiStyleFindingsResponse:
        """AI 味整改项（`category = 'ai_style'`）。

        `ai_style_detection` 未绑定时如实说明是降级状态（规格 3.1、18.5），
        不能显示成「没有 AI 味问题」——那是两件完全不同的事。
        """
        _require_chapter(request, chapter_id)
        db = _db(request)
        rows = JobRepository(db).list_findings_by_chapter(
            chapter_id, category="ai_style"
        )
        items = [_to_finding(row) for row in rows]
        auto_fixable = sum(1 for item in items if item.auto_fixable)
        slot_bound = InspectorRepository(db).slot_is_bound("ai_style_detection")

        # 自动规则与独立手动诊断共用历史 Agent 标识；不能用任意一次 Agent 成功
        # 或当前槽位绑定，推断当前稿已检查或没有问题。
        message = (
            "文风规则与统计检查无需绑定模型。"
            + (f"当前有 {len(items)} 条既有整改记录"
               + (f"，其中 {auto_fixable} 条可自动修复。" if auto_fixable else "。")
               if items else "当前没有可展示的整改记录，不代表当前稿已检查或没有问题。")
            + "记录可能来自较早稿件；当前稿检查范围请查看状态矩阵。"
            "手动模型诊断请在手稿区打开「可选文风诊断」，结果不进入本列表或自动修订。"
        )

        return AiStyleFindingsResponse(
            chapter_id=chapter_id,
            items=items,
            auto_fixable_count=auto_fixable,
            slot_bound=slot_bound,
            message=message,
        )

    # ====================================================================
    # 章节聚合上下文
    # ====================================================================

    @router.get(
        "/chapters/{chapter_id}/context",
        response_model=ChapterContextResponse,
    )
    def get_chapter_context(
        request: Request, chapter_id: str
    ) -> ChapterContextResponse:
        """本章周边的一次性聚合（规格 18.1 左栏资料区、7.1 伏笔到期告警）。

        ## 为什么落在这个 router 而不是 chapters_router

        chapters_router 里全是「派任务」——每个端点都走
        `app.state.chapter_operations_service` 并返回 202 JobAccepted。
        本端点是只读跨表聚合，和本文件已有的 findings / review / ai-style
        形状一致，`_db` / `_require_chapter` / `_payload_of` / `DEFAULT_LOOKAHEAD`
        也都在这里。放进 chapters_router 会让那个文件同时存在两种取库约定
        （service 层与 Database 直取），下一个人不知道该跟哪一种。

        ## 与 POST /api/chapters/{id}/context 不冲突

        context_router 的那个是组装 ContextPacket（喂给模型的上下文），
        语义完全不同，只是路径撞了。Starlette 按 (路径, 方法) 匹配，
        GET 与 POST 各自命中自己的处理函数。
        """
        db = _db(request)
        repo = ChapterContextRepository(db)

        identity_row = repo.fetch_identity(chapter_id)
        if identity_row is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"章节 {chapter_id} 不存在，可能已被删除，或它属于另一个项目。"
                    "请在左栏卷章树重新选择一章；若整棵树都是空的，"
                    "先在顶栏确认选对了项目。"
                ),
            )

        draft = identity_row["draft_content"]
        identity = ChapterIdentity(
            chapter_id=identity_row["chapter_id"],
            project_id=identity_row["project_id"],
            volume_id=identity_row["volume_id"],
            volume_number=int(identity_row["volume_number"]),
            volume_title=str(identity_row["volume_title"]),
            chapter_number=int(identity_row["chapter_number"]),
            title=str(identity_row["title"]),
            status=str(identity_row["status"]),
            word_count=int(identity_row["word_count"] or 0),
            # 本章自己设的与作品默认分开给（迁移 027），理由见 ChapterIdentity。
            target_words=identity_row["target_words"],
            default_target_words=identity_row["default_target_words"],
            has_draft=bool(draft and str(draft).strip()),
        )

        project_id = identity.project_id
        chapter_number = identity.chapter_number

        entities = [
            ChapterEntityRef(
                asset_id=row["asset_id"],
                asset_type=str(row["asset_type"]),
                name=str(row["name"]),
                # 本轮唯一来源是 truth_events 的已确认事实。如实回传，
                # 用户需要知道这份名单是反查来的而不是谁手工标注的。
                source="truth_event",
                mentions=int(row["mentions"] or 0),
            )
            for row in repo.fetch_entities(chapter_id)
        ]

        # 伏笔复用 BibleRepository：已回收（paid_off）与已放弃（abandoned）
        # 在 SQL 层就被排除，不会进这个响应。
        #
        # 基准章号用本章章号，**不是** `InspectorRepository.current_chapter_number()`。
        # 后者取已提交章节的最大章号，那是「故事推进到哪」的口径；
        # 回看第 3 章时用它会把后面几十章的伏笔全标成过期。
        foreshadows: list[ChapterForeshadowRef] = []
        for record in BibleRepository(db).list_due_foreshadows(
            project_id, chapter_number=chapter_number, lookahead=DEFAULT_LOOKAHEAD
        ):
            payload = _payload_of(record)
            expected = payload.get("expected_payoff_chapter")
            expected_int = int(expected) if isinstance(expected, (int, float)) else None
            foreshadows.append(
                ChapterForeshadowRef(
                    asset_id=record.asset_id,
                    name=record.name,
                    due_chapter=expected_int,
                    overdue=expected_int is not None and expected_int < chapter_number,
                    status=str(record.status),
                )
            )

        outlines = [
            ChapterOutlineRef(
                outline_id=row["outline_id"],
                level=str(row["level"]),
                content=str(row["content"] or ""),
                status=str(row["status"]),
            )
            for row in repo.fetch_outlines(chapter_id, chapter_number, project_id)
        ]

        previous_row, next_row = repo.fetch_neighbors(project_id, chapter_number)

        def _neighbor(row: Any) -> ChapterNeighbor | None:
            if row is None:
                return None
            return ChapterNeighbor(
                chapter_id=row["chapter_id"],
                chapter_number=int(row["chapter_number"]),
                title=str(row["title"]),
            )

        # 空数组与「这块功能还没接」是两件事，混成一句「暂无数据」
        # 是在陈述一个错误的事实。所以拿不到的区块各记一条。
        #
        # 目前没有拿不到的区块。`identity.target_words` 曾经是一条（数据库没有
        # 章节级目标字段），迁移 027 之后它有了真实数据源，再记就是说假话。
        unavailable: list[ChapterContextUnavailable] = []

        return ChapterContextResponse(
            identity=identity,
            entities=entities,
            foreshadows=foreshadows,
            outlines=outlines,
            redline_count=repo.count_redlines(project_id),
            previous=_neighbor(previous_row),
            next=_neighbor(next_row),
            unavailable=unavailable,
        )

    # ====================================================================
    # 伏笔到期
    # ====================================================================

    @router.get(
        "/projects/{project_id}/foreshadow-reminders",
        response_model=ForeshadowRemindersResponse,
    )
    def get_foreshadow_reminders(
        request: Request,
        project_id: str,
        lookahead: int = Query(default=DEFAULT_LOOKAHEAD, ge=0, le=200),
    ) -> ForeshadowRemindersResponse:
        """伏笔到期提醒（规格 7.1 到期告警、11.2 第 7 项）。

        复用 `BibleRepository.list_due_foreshadows`：已回收与已放弃的伏笔
        不会出现（规格 24.3 验收清单第一条）。
        """
        _require_project(request, project_id)
        db = _db(request)
        current = InspectorRepository(db).current_chapter_number(project_id)
        records = BibleRepository(db).list_due_foreshadows(
            project_id, chapter_number=current, lookahead=lookahead
        )

        items: list[ForeshadowReminder] = []
        overdue = 0
        for record in records:
            payload = _payload_of(record)
            expected = payload.get("expected_payoff_chapter")
            expected_int = int(expected) if isinstance(expected, (int, float)) else None
            until = expected_int - current if expected_int is not None else None
            is_overdue = until is not None and until < 0
            if is_overdue:
                overdue += 1
            items.append(
                ForeshadowReminder(
                    asset_id=record.asset_id,
                    name=record.name,
                    summary=record.summary,
                    state=str(payload.get("state") or "planned"),
                    hint_description=payload.get("hint_description"),
                    payoff_description=payload.get("payoff_description"),
                    planted_in_chapter=payload.get("planted_in_chapter"),
                    expected_payoff_chapter=expected_int,
                    is_visible_to_reader=bool(
                        payload.get("is_visible_to_reader", True)
                    ),
                    status=str(record.status),
                    chapters_until_due=until,
                    is_overdue=is_overdue,
                )
            )

        if not items:
            message = (
                f"以第 {current} 章为基准，未来 {lookahead} 章内没有需要回收的伏笔。"
            )
        elif overdue:
            message = (
                f"共 {len(items)} 条伏笔待回收，其中 {overdue} 条已经过了"
                f"预期回收章节（当前进度第 {current} 章）。"
            )
        else:
            message = f"共 {len(items)} 条伏笔临近回收（当前进度第 {current} 章）。"

        return ForeshadowRemindersResponse(
            project_id=project_id,
            current_chapter=current,
            lookahead=lookahead,
            items=items,
            overdue_count=overdue,
            message=message,
        )

    # ====================================================================
    # 故事健康
    # ====================================================================

    @router.get("/projects/{project_id}/story-health", response_model=StoryHealthReport)
    def get_story_health(request: Request, project_id: str) -> StoryHealthReport:
        """故事健康报告：确定性计数快照（规格第 16 章第 8 项）。

        **不给健康分。** 与 `postcommit_service._handle_health_report` 同一
        口径：现有 schema 没有健康报告载体，这里产出的是数出来的计数，
        `is_model_generated=False` 写在响应里，不是模型评估。

        规格 17.2 已经为 findings 拒绝过百分制总分——无法校准的分数会被
        用户当成可信结论。同理，这里也只给能追溯到具体表的数字。
        """
        _require_project(request, project_id)
        db = _db(request)
        health_repo = StoryHealthRepository(db)

        snapshot = health_repo.summarize(project_id)
        findings = health_repo.count_unresolved_findings(project_id)
        pending = health_repo.count_pending_proposals(project_id)

        current = InspectorRepository(db).current_chapter_number(project_id)
        overdue = sum(
            1
            for record in BibleRepository(db).list_due_foreshadows(
                project_id, chapter_number=current, lookahead=0
            )
            if _is_overdue(_payload_of(record), current)
        )

        # 停滞叙事线走既有服务，不在这里复制一份判定规则（规格 12.3）。
        stalled = _count_stalled_lines(request, project_id)

        metrics = [
            ChapterMetricView(
                chapter_number=int(row["chapter_number"]),
                title=str(row["title"]),
                word_count=int(row.get("word_count") or 0),
                scene_count=row.get("scene_count"),
                has_hook=None if row.get("has_hook") is None else as_bool(row["has_hook"]),
                sentence_len_variance=row.get("sentence_len_variance"),
                paragraph_len_variance=row.get("paragraph_len_variance"),
                idiom_density=row.get("idiom_density"),
                repeated_pattern_count=row.get("repeated_pattern_count"),
                vocabulary_richness=row.get("vocabulary_richness"),
                style_deviation=row.get("style_deviation"),
                computed_at=row.get("computed_at"),
            )
            for row in health_repo.latest_chapter_metrics(project_id)
        ]

        blockers = int(snapshot.get("open_blocker_conflicts") or 0)
        conflicts = int(snapshot.get("open_conflicts") or 0)
        committed = int(snapshot.get("committed_chapters") or 0)

        # 待办按紧急程度排：阻塞项在最前，它会挡住提交。
        attention: list[str] = []
        if blockers:
            attention.append(f"{blockers} 个阻塞级事实冲突需要先处理")
        if conflicts - blockers > 0:
            attention.append(f"{conflicts - blockers} 个待处理事实冲突")
        if findings.get("blocker"):
            attention.append(f"{findings['blocker']} 条阻塞级审校意见未处理")
        if overdue:
            attention.append(f"{overdue} 条伏笔已过预期回收章节")
        if stalled:
            attention.append(f"{stalled} 条叙事线停滞")
        if pending:
            attention.append(f"{pending} 条设定提案待你确认")

        if committed == 0:
            message = "还没有已提交的章节，健康统计暂时只能反映设定与提案。"
        elif attention:
            message = f"已提交 {committed} 章。有 {len(attention)} 类事项需要你处理。"
        else:
            message = f"已提交 {committed} 章。当前没有待处理事项。"

        return StoryHealthReport(
            project_id=project_id,
            open_conflicts=conflicts,
            open_blocker_conflicts=blockers,
            committed_chapters=committed,
            total_chapters=int(snapshot.get("total_chapters") or 0),
            committed_words=int(snapshot.get("committed_words") or 0),
            active_assertions=int(snapshot.get("active_assertions") or 0),
            pending_proposals=pending,
            unresolved_findings={
                level: findings.get(level, 0) for level in SEVERITIES
            },
            stalled_line_count=stalled,
            overdue_foreshadow_count=overdue,
            recent_metrics=metrics,
            attention_items=attention,
            message=message,
        )

    # ====================================================================
    # 设定库命名一致性
    # ====================================================================

    @router.get(
        "/projects/{project_id}/naming-consistency",
        response_model=NamingConsistencyReport,
    )
    def get_naming_consistency(request: Request, project_id: str) -> NamingConsistencyReport:
        """设定库内部的命名冲突：重名、同人异名、别名冲突（规格 24.3 第 9 项）。

        放在这里而不是 bible_router：它和故事健康一样是跨资产的只读诊断，
        服务于右栏面板；bible_router 管的是资产 CRUD。

        判据全在 `NamingConsistencyService`，本路由只做项目存在性校验。
        不读正文、不调模型——规格 7.3 的命名归一化 Agent 还不存在，
        响应里的 `scope_note` 与 `is_model_generated=False` 如实说明这一点。
        """
        _require_project(request, project_id)
        return NamingConsistencyService(BibleRepository(_db(request))).inspect_project(project_id)

    # ====================================================================
    # 创作日志
    # ====================================================================

    @router.get(
        "/chapters/{chapter_id}/activity-log", response_model=ActivityLogResponse
    )
    def get_activity_log(
        request: Request,
        chapter_id: str,
        status: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> ActivityLogResponse:
        """某一章的创作日志，倒序（规格 18.1 底部控制台运行日志）。

        与 `/usage/summary` 的 `recent_runs` 分工：那个按项目聚合、服务于
        用量账单、显示原始 agent_id；这个按章节、带 Agent 中文名，
        回答的是「刚才这一章都发生了什么」。

        `status` 传值时按四态之一过滤（ok / schema_error / model_error /
        blocked）。传了不认识的值直接 400，不静默返回全部——
        「筛选没生效」比「参数错了」难查得多。
        """
        _require_chapter(request, chapter_id)
        if status is not None and status not in _RUN_STATUS_LABELS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"不认识的状态 {status}。可选值："
                    f"{'、'.join(_RUN_STATUS_LABELS)}。"
                ),
            )

        repo = UsageRepository(_db(request))
        rows = repo.list_runs_by_chapter(chapter_id, limit=limit, status=status)
        counts = repo.count_runs_by_chapter_status(chapter_id)
        total = sum(counts.values())

        entries = [
            ActivityLogEntry(
                run_id=row["run_id"],
                job_id=row["job_id"],
                job_type=row.get("job_type"),
                agent_id=row["agent_id"],
                # agents 表被清过时 JOIN 不到名字。回落到 agent_id 而不是留空：
                # 一条没有主体的日志读不出任何意义。
                agent_name=row.get("agent_name") or row["agent_id"],
                agent_group=row.get("agent_group"),
                agent_group_label=_AGENT_GROUP_LABELS.get(row.get("agent_group") or ""),
                prompt_version=row.get("prompt_version"),
                node_name=row.get("node_name"),
                capability_slot=row["capability_slot"],
                model_name=row["model_name"],
                provider=row["provider"],
                status=row["status"],
                status_label=_RUN_STATUS_LABELS.get(row["status"], row["status"]),
                succeeded=row["status"] == "ok",
                latency_ms=row.get("latency_ms"),
                input_tokens=int(row.get("input_tokens") or 0),
                output_tokens=int(row.get("output_tokens") or 0),
                cost=float(row.get("cost") or 0.0),
                retry_count=int(row.get("retry_count") or 0),
                error_type=row.get("error_type"),
                error_detail=row.get("error_detail"),
                created_at=row["created_at"],
            )
            for row in rows
        ]

        # 空结果必须说清是哪一种空（见本文件头）。
        if total == 0:
            message = (
                "这一章还没有 AI 调用记录。在章节生成向导里发起生成后，"
                "每一次调用都会记在这里。"
            )
        elif status is not None and not entries:
            message = f"这一章有 {total} 条调用记录，但没有状态为「{_RUN_STATUS_LABELS[status]}」的。"
        else:
            failed = total - counts.get("ok", 0)
            message = f"共 {total} 条调用记录" + (
                f"，其中 {failed} 条未成功。" if failed else "，全部成功。"
            )

        return ActivityLogResponse(
            chapter_id=chapter_id,
            entries=entries,
            counts_by_status=counts,
            total_count=total,
            # 按过滤后的条数判断截断：不带 status 时 total 就是全量，
            # 带 status 时要拿该状态的条数比，否则会误报截断。
            truncated=len(entries) >= limit
            and (counts.get(status, 0) if status else total) > len(entries),
            message=message,
        )

    @router.get("/jobs/{job_id}/node-events", response_model=JobNodeEventsResponse)
    def get_job_node_events(
        job_id: str,
        request: Request,
        limit: int = Query(default=200, ge=1, le=500),
    ) -> JobNodeEventsResponse:
        """一次任务的节点执行时间线（Agent 中心「当前工作流」）。

        与 `/chapters/{id}/activity-log` 同源（同一张 `agent_runs`），分工不同：
        那个按章节倒序，回答「这一章最近发生了什么」；这个按任务**正序**，
        回答「这一次任务是怎么一步步执行的」。

        放在 inspector 而不是 jobs_router：它是跨 `agent_runs` / `jobs` /
        `agents` 的只读聚合，与本文件其余端点同族，且复用这里的
        状态与分组中文映射。`/api/jobs/{id}` 其余子资源仍在 jobs_router。

        SSE（`/api/jobs/{id}/stream`）断开就没有回放；这个端点就是回放——
        `agent_runs` 在每次调用结束时落库，跨重启仍在。
        """
        job = _require_job(request, job_id)

        repo = UsageRepository(_db(request))
        rows = repo.list_runs_by_job(job_id, limit=limit)
        total = repo.count_runs_by_job(job_id)

        entries = [
            ActivityLogEntry(
                run_id=row["run_id"],
                job_id=row["job_id"],
                job_type=row.get("job_type"),
                agent_id=row["agent_id"],
                # agents 表被清过时 JOIN 不到名字，回落到 agent_id（同 activity-log）。
                agent_name=row.get("agent_name") or row["agent_id"],
                agent_group=row.get("agent_group"),
                agent_group_label=_AGENT_GROUP_LABELS.get(row.get("agent_group") or ""),
                prompt_version=row.get("prompt_version"),
                node_name=row.get("node_name"),
                capability_slot=row["capability_slot"],
                model_name=row["model_name"],
                provider=row["provider"],
                status=row["status"],
                status_label=_RUN_STATUS_LABELS.get(row["status"], row["status"]),
                succeeded=row["status"] == "ok",
                latency_ms=row.get("latency_ms"),
                input_tokens=int(row.get("input_tokens") or 0),
                output_tokens=int(row.get("output_tokens") or 0),
                cost=float(row.get("cost") or 0.0),
                retry_count=int(row.get("retry_count") or 0),
                error_type=row.get("error_type"),
                error_detail=row.get("error_detail"),
                created_at=row["created_at"],
            )
            for row in rows
        ]

        # 空时间线要说清是哪一种空：任务还没跑到第一次模型调用，
        # 和任务不存在（上面已 404），是两件事。
        if total == 0:
            message = {
                "pending": "已接收，等待执行。尚无已记录的模型调用。",
                "running": "执行中，尚无已完成的模型调用记录。",
                "paused": "任务已暂停，尚无关联的模型调用记录。",
                "awaiting_user": "等待作者处理，尚无关联的模型调用记录。",
                "completed": "任务已结束，但本次模型调用记录缺失。请查看对应成果。",
                "failed": "任务执行失败，尚无关联的模型调用记录。请查看失败说明。",
                "cancelled": "任务已停止，尚无关联的模型调用记录。已产生的成果不会因此撤回。",
            }.get(str(job["status"]), "尚无关联的模型调用记录。")
        else:
            failed = sum(1 for entry in entries if not entry.succeeded)
            message = f"共 {total} 次调用" + (
                f"，其中 {failed} 次未成功。" if failed else "，全部成功。"
            )

        return JobNodeEventsResponse(
            job_id=job_id,
            job_type=str(job["job_type"]),
            job_status=str(job["status"]),
            current_node=job.get("current_node"),
            entries=entries,
            total_count=total,
            truncated=total > len(entries),
            message=message,
        )

    # ====================================================================
    # token 用量
    # ====================================================================

    @router.get("/usage/summary", response_model=UsageSummaryResponse)
    def get_usage_summary(
        request: Request,
        project_id: str | None = None,
        since: str | None = None,
        days: int = Query(default=30, ge=1, le=365),
        recent_limit: int = Query(default=20, ge=0, le=200),
    ) -> UsageSummaryResponse:
        """token 与费用统计（规格 18.1 底部控制台 token 用量）。

        数字来自 `agent_runs` 里 Provider 返回的真实 usage，不是本地估算。

        `cost_is_partial` 必须被前端显示出来：用户没给模型配价格时
        Provider 算不出金额，`cost` 会偏低。把偏低的数字当账单展示，
        比不显示金额更糟。
        """
        if project_id is not None:
            _require_project(request, project_id)
        repo = UsageRepository(_db(request))

        totals = repo.summarize_totals(project_id=project_id, since=since)
        input_tokens = int(totals.get("input_tokens") or 0)
        output_tokens = int(totals.get("output_tokens") or 0)
        without_cost = int(totals.get("runs_without_cost") or 0)
        run_count = int(totals.get("run_count") or 0)
        cost = float(totals.get("cost") or 0.0)

        by_agent = [
            UsageByAgent(
                agent_id=row["agent_id"],
                capability_slot=row["capability_slot"],
                model_name=row.get("model_name"),
                run_count=int(row.get("run_count") or 0),
                input_tokens=int(row.get("input_tokens") or 0),
                output_tokens=int(row.get("output_tokens") or 0),
                cached_tokens=int(row.get("cached_tokens") or 0),
                cost=float(row.get("cost") or 0.0),
                failed_runs=int(row.get("failed_runs") or 0),
                avg_latency_ms=float(row.get("avg_latency_ms") or 0.0),
                last_run_at=row.get("last_run_at"),
            )
            for row in repo.summarize_by_agent(project_id=project_id, since=since)
        ]
        by_day = [
            UsageByDay(
                day=str(row["day"]),
                run_count=int(row.get("run_count") or 0),
                input_tokens=int(row.get("input_tokens") or 0),
                output_tokens=int(row.get("output_tokens") or 0),
                cost=float(row.get("cost") or 0.0),
            )
            for row in repo.summarize_by_day(
                project_id=project_id, since=since, limit=days
            )
        ]
        recent = [
            UsageRunView(
                run_id=row["run_id"],
                job_id=row.get("job_id"),
                project_id=row.get("project_id"),
                agent_id=row["agent_id"],
                node_name=row.get("node_name"),
                capability_slot=row["capability_slot"],
                provider=row["provider"],
                model_name=row["model_name"],
                input_tokens=int(row.get("input_tokens") or 0),
                output_tokens=int(row.get("output_tokens") or 0),
                cached_tokens=int(row.get("cached_tokens") or 0),
                cost=float(row.get("cost") or 0.0),
                latency_ms=row.get("latency_ms"),
                status=row["status"],
                error_type=row.get("error_type"),
                error_detail=row.get("error_detail"),
                retry_count=int(row.get("retry_count") or 0),
                created_at=str(row["created_at"]),
            )
            for row in (
                repo.list_recent_runs(project_id=project_id, limit=recent_limit)
                if recent_limit
                else []
            )
        ]

        if run_count == 0:
            message = (
                "还没有模型调用记录。"
                "统计只覆盖真实发生过的调用，因此当前没有可显示的用量。"
            )
        elif without_cost:
            message = (
                f"共 {run_count} 次调用。其中 {without_cost} 次没有价格配置，"
                "金额被低估；在设置里为对应模型填写价格后金额才完整。"
            )
        else:
            message = f"共 {run_count} 次调用。"

        return UsageSummaryResponse(
            project_id=project_id,
            run_count=run_count,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=int(totals.get("cached_tokens") or 0),
            total_tokens=input_tokens + output_tokens,
            cost=cost,
            retry_count=int(totals.get("retry_count") or 0),
            failed_runs=int(totals.get("failed_runs") or 0),
            runs_without_cost=without_cost,
            cost_is_partial=without_cost > 0,
            first_run_at=totals.get("first_run_at"),
            last_run_at=totals.get("last_run_at"),
            by_agent=by_agent,
            by_day=by_day,
            recent_runs=recent,
            message=message,
        )

    return router


def _is_overdue(payload: dict[str, Any], current_chapter: int) -> bool:
    """预期回收章早于当前进度即算过期。没设预期章的不算。"""
    expected = payload.get("expected_payoff_chapter")
    if not isinstance(expected, (int, float)):
        return False
    return int(expected) < current_chapter


def _count_stalled_lines(request: Request, project_id: str) -> int:
    """停滞叙事线数量，走既有的叙事线服务。

    停滞判定规则在 `NarrativeLineService`（规格 12.3：按每条线自己的
    `stall_threshold` 判定）。这里不复制一份阈值判断：复制出来的第二份
    规则迟早与第一份不一致，而不一致的那天面板会显示一个和大纲视图
    对不上的数字。

    **不传 state_manager**：停滞计算是纯读路径，拿不到写入口就不可能
    顺手静默修复（该服务的构造函数注释写明了这条分工）。

    服务不可用时返回 0 并记日志，不让健康报告整个 500——
    面板少一项计数仍然有用。
    """
    try:
        from services.narrative_line_service import NarrativeLineService

        db = _db(request)
        service = NarrativeLineService(BibleRepository(db), ChapterRepository(db))
        return len(service.stalled_lines(project_id).alerts)
    except Exception:  # noqa: BLE001
        logger.exception("读取停滞叙事线失败，健康报告按 0 处理")
        return 0
