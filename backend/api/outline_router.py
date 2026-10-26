"""Phase 6 大纲 API。

规格依据：第 26.3 节（`GET /api/projects/{id}/outline`）、第 13 章三级大纲、
12.3 节停滞告警、29.1 节第 5、6 步。

本轮落地：

    GET  /api/projects/{id}/outline                        三级大纲（运行态投影）
    GET  /api/projects/{id}/narrative-lines/stalled        停滞告警（规格 12.3）
    GET  /api/projects/{id}/outline/consistency            投影一致性只读校验
    POST /api/projects/{id}/narrative-lines/rebuild        显式重建叙事线投影
    POST /api/projects/{id}/outline/coldstart/volume       第 5 步：第一卷卷纲提案
    POST /api/projects/{id}/outline/coldstart/near-term    第 6 步：前 5 章近纲提案
    POST /api/projects/{id}/outline/volume/revise          卷纲修订提案（Agent 驱动）
    PUT  /api/outline/{id}                                 手工编辑 → 待确认单据
    POST /api/outline/proposals/{request_id}/apply         应用已确认的大纲 Patch

## 生成接口与 PUT 都只创建 pending 提案

它们不写 Canon，也不写运行态事实（规格 29.1 第 5、6 步「用户确认」、
第 13 章「卷纲变更需用户确认」）。用户确认走既有 Confirmation Gate
（`POST /api/chat/actions/{id}/confirm`），确认之后再调 apply 接口，
由 State Manager 在单一事务里落库。

**没有「生成并直接应用」的快捷路径。** 那条路径等于绕过用户确认
（规格最高原则 1、6 章）。

`PUT /api/outline/{id}` 尤其要说明：**它不是「保存」，是「提交变更单据」。**
规格 26.3 只给了路径，没给语义；本项目把它定义成「用户手工编辑 → 生成一条
待确认提案」，与 Agent 提案走完全同一条通路。让 PUT 立即生效就等于给大纲
开了第二条写入路径，而大纲是后续每一章生成的输入，一次静默改写会在几十章
之后表现为「剧情走向和当初定的不一样了」，届时无从追查。

## 分层约束

router 只做参数校验、调 service、拼响应，不直接执行 SQL。
Provider 由 `_director_service` 在请求时通过现有模型工厂解析，沿用作者的绑定、
密钥存储与预算；测试可显式注入替身，不自行选择模型（规格最高原则 15、16）。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from database.connection import Database
from database.repositories import (
    BibleRepository,
    ChapterRepository,
    ChatRepository,
    ProjectRepository,
)
from database.state_manager import CanonWriteError, StateManager
from schemas.outline import (
    ManualOutlinePatchRequest,
    OutlineQueryResponse,
    VolumeOutlineRevisionRequest,
)
from services.narrative_line_service import (
    NarrativeLineProjectionError,
    NarrativeLineService,
)
from services.outline_director_service import (
    OutlineDirectorError,
    OutlineGenerationBlocked,
)
from services.outline_service import (
    OutlineEditInvalid,
    OutlineEditRejected,
    OutlineNotFoundError,
    OutlineProjectionError,
    OutlineService,
)

logger = logging.getLogger(__name__)


# ========================================================================
# 依赖注入
# ========================================================================


def _db(request: Request) -> Database:
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(status_code=503, detail="数据库未就绪")
    return database


def _outline_service(request: Request) -> OutlineService:
    db = _db(request)
    return OutlineService(BibleRepository(db), StateManager(db), ChapterRepository(db))


def _line_service(request: Request) -> NarrativeLineService:
    db = _db(request)
    return NarrativeLineService(BibleRepository(db), ChapterRepository(db), StateManager(db))


def _director_service(request: Request):
    """请求时解析当前绑定；避免设置已保存却仍沿用启动时的空 Provider。"""
    from agents.outline_director import OutlineDirectorAgent
    from database.agent_run_audit import AgentRunAuditStore
    from services.context_builder import ContextBuilder
    from services.outline_director_service import OutlineDirectorService

    db = _db(request)
    provider = getattr(request.app.state, "outline_director_provider", None)
    if provider is None:
        from workflows.agent_factory import WorkflowAgentFactory
        secret_store = getattr(request.app.state, "secret_store", None)
        if secret_store is None:
            raise HTTPException(503, "密钥存储尚未就绪，请重新打开工作台。")
        try:
            agent = WorkflowAgentFactory(db, secret_store).outline_director(_invoking_task(request))
        except RuntimeError as exc:
            raise HTTPException(503, "大纲模型不可用：" + str(exc)
                + " 请在设置里为 planning_reasoning 槽位或大纲导演独立绑定模型后重试。") from exc
    else:
        model_id = getattr(request.app.state, "outline_director_model_id", None)
        if not model_id:
            raise HTTPException(503, "大纲导演缺少已解析模型标识，无法创建可审计的 Agent。")
        agent = OutlineDirectorAgent(provider, model_id=model_id)

    return OutlineDirectorService(
        agent=agent,
        outline_service=_outline_service(request),
        narrative_line_service=_line_service(request),
        project_repo=ProjectRepository(db),
        bible_repo=BibleRepository(db),
        chapter_repo=ChapterRepository(db),
        context_builder=ContextBuilder(db),
        # 这个服务自己调 Agent，不经 workflows 那层适配器；不传审计入口的话
        # 它的 token 与成本不会进 `agent_runs`，首页统计里就少了这一块。
        audit_store=AgentRunAuditStore(db),
    )


def _invoking_task(request: Request) -> str | None:
    # 来源由内部网关注入，普通请求不能伪造任务归属。
    from services.workspace_invocation import require_invocation
    invocation = require_invocation(_db(request))
    return invocation["task_id"] if invocation else None


# ========================================================================
# 路由
# ========================================================================


def build_outline_router() -> APIRouter:
    router = APIRouter(tags=["outline"])

    # ------------------------------------------------------------------
    # 只读
    # ------------------------------------------------------------------

    @router.get("/api/projects/{project_id}/outline", response_model=OutlineQueryResponse)
    def list_outline(
        project_id: str,
        request: Request,
        level: str | None = Query(default=None),
        status: str | None = Query(default=None),
        chapter_from: int | None = Query(default=None, ge=1),
        chapter_to: int | None = Query(default=None, ge=1),
    ) -> OutlineQueryResponse:
        """按层级、分层与章节范围查询三级大纲（规格 26.3）。

        默认仅返回 canon / plan。candidate 是待确认内容，只有显式传
        ``status=candidate`` 才会返回，且不会混入生成可见集合。
        """
        if level not in (None, "volume", "near_term", "chapter"):
            raise HTTPException(
                status_code=400,
                detail="大纲层级非法。可用取值：volume、near_term、chapter。请修正参数后重试。",
            )
        if status not in (None, "canon", "plan", "candidate"):
            raise HTTPException(
                status_code=400,
                detail="大纲分层非法。可用取值：canon、plan、candidate。请修正参数后重试。",
            )
        if chapter_from is not None and chapter_to is not None and chapter_from > chapter_to:
            raise HTTPException(
                status_code=400,
                detail="章节范围非法：起始章节不能大于结束章节。请修正参数后重试。",
            )
        _require_project(request, project_id, action="查询大纲")
        projections = _outline_service(request).list_projections(
            project_id,
            level=level,
            status=status,
            chapter_from=chapter_from,
            chapter_to=chapter_to,
        )
        by_level: dict[str, list[dict[str, Any]]] = {"volume": [], "near_term": [], "chapter": []}
        for row in projections:
            by_level.setdefault(row["level"], []).append(row)

        return OutlineQueryResponse(
            project_id=project_id,
            outlines=projections,
            by_level=by_level,
            message=(
                f"共 {len(projections)} 条大纲。"
                if projections else
                "没有符合当前筛选条件的已确认大纲。可以调整筛选条件，或先生成并确认相应大纲。"
            ),
        )

    @router.get("/api/projects/{project_id}/narrative-lines/stalled")
    def list_stalled_lines(project_id: str, request: Request) -> dict[str, Any]:
        """停滞叙事线告警（规格 12.3）。"""
        _require_project(request, project_id, action="查询停滞叙事线")
        report = _line_service(request).stalled_lines(project_id)
        return report.model_dump(mode="json")

    @router.get("/api/projects/{project_id}/outline/consistency")
    def check_consistency(project_id: str, request: Request) -> dict[str, Any]:
        """只读校验大纲投影与叙事线投影。**不修复任何东西。**"""
        _require_project(request, project_id, action="校验投影一致性")
        outline_report = _outline_service(request).validate_projection_consistency(project_id)
        line_report = _line_service(request).validate_projection_consistency(project_id)
        consistent = outline_report.consistent and line_report.consistent
        return {
            "project_id": project_id,
            "consistent": consistent,
            "outline": outline_report.model_dump(mode="json"),
            "narrative_lines": line_report.model_dump(mode="json"),
            "message": (
                "大纲与叙事线的运行态投影都与权威设定一致。"
                if consistent else
                "运行态投影与权威设定不一致。请先核对权威设定，"
                "再决定是否显式重建投影——系统不会自动修改你的数据。"
            ),
        }

    # ------------------------------------------------------------------
    # 显式重建
    # ------------------------------------------------------------------

    @router.post("/api/projects/{project_id}/narrative-lines/rebuild")
    def rebuild_line_projections(project_id: str, request: Request) -> dict[str, Any]:
        """按权威资产重建叙事线投影。**只有显式调用才会重建。**

        只动运行态投影表，`bible_assets` 一个字节都不改，因此不需要
        Canon 变更确认。
        """
        try:
            rebuilt = _line_service(request).rebuild_projection(project_id)
        except CanonWriteError as exc:
            detail = str(exc)
            status_code = 404 if "不存在" in detail else 409
            raise HTTPException(status_code=status_code, detail=detail) from exc
        return {
            "project_id": project_id,
            "rebuilt": rebuilt,
            "message": f"已按权威设定重建 {len(rebuilt)} 条叙事线投影。",
        }

    # ------------------------------------------------------------------
    # 冷启动第 5、6 步（规格 29.1）
    # ------------------------------------------------------------------

    @router.post("/api/projects/{project_id}/outline/coldstart/volume", status_code=201)
    def propose_first_volume(project_id: str, request: Request) -> dict[str, Any]:
        """第 5 步：生成第一卷卷纲提案，等用户确认（规格 29.1 第 5 步）。"""
        return _propose(request, project_id, step="volume")

    @router.post("/api/projects/{project_id}/outline/coldstart/near-term", status_code=201)
    def propose_first_near_term(project_id: str, request: Request) -> dict[str, Any]:
        """第 6 步：生成前 5 章近纲提案，等用户确认（规格 29.1 第 6 步）。"""
        return _propose(request, project_id, step="near_term")

    # ------------------------------------------------------------------
    # 滚动近纲更新（规格 13 章：每章提交后滚动更新）
    # ------------------------------------------------------------------

    @router.post("/api/projects/{project_id}/outline/near-term/roll", status_code=201)
    def propose_rolling_near_term(project_id: str, request: Request) -> dict[str, Any]:
        """按已提交章节滚动更新未写近纲，仍只创建 pending 提案。"""
        return _propose(request, project_id, step="roll")

    # ------------------------------------------------------------------
    # 卷纲修订（规格第 13 章「卷纲变更需用户确认」）
    # ------------------------------------------------------------------

    @router.post("/api/projects/{project_id}/outline/volume/revise", status_code=201)
    def propose_volume_revision(
        project_id: str,
        payload: VolumeOutlineRevisionRequest,
        request: Request,
    ) -> dict[str, Any]:
        """由大纲导演对既有 Plan 卷纲提出修订建议，产出待确认提案。

        与 `PUT /api/outline/{id}` 的区别只在驱动方：那条是用户手工编辑，
        这条是 Agent 提建议。两者的落库路径完全相同。

        响应额外带「受影响的下游大纲清单」作为告警：本轮不做自动级联修改。
        """
        service = _director_service(request)
        try:
            result = service.propose_volume_outline_revision(project_id, payload, job_id=_invoking_task(request))
        except OutlineGenerationBlocked as exc:
            detail = str(exc)
            raise HTTPException(
                status_code=404 if "项目" in detail and "不存在" in detail else 409,
                detail=detail,
            ) from exc
        except (NarrativeLineProjectionError, OutlineProjectionError) as exc:
            raise HTTPException(
                status_code=409,
                detail={"message": str(exc), "report": exc.report.model_dump(mode="json")},
            ) from exc
        except OutlineDirectorError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        affected = [item.model_dump(mode="json") for item in result.affected_downstream_outlines]
        return {
            "project_id": project_id,
            "request_id": result.proposal.patch.request_id,
            "status": "pending",
            "volume_asset_id": result.volume_asset_id,
            "volume_outline_id": result.volume_outline_id,
            "volume_number": result.volume_number,
            "expected_revision": result.expected_revision,
            "patch": result.proposal.patch.model_dump(mode="json"),
            "summary": result.proposal.summary,
            "affected_downstream_outlines": affected,
            "downstream_notice": result.downstream_notice,
            "message": (
                "已生成待确认变更单据，需用户确认后生效。"
                f"本次修订可能影响 {len(affected)} 条下游大纲，"
                "系统不会自动级联修改，请逐条核对后另行处理。"
            ),
        }

    # ------------------------------------------------------------------
    # 手工编辑：生成待确认 Patch（规格 26.3 `PUT /api/outline/{id}`）
    # ------------------------------------------------------------------

    @router.put("/api/outline/{outline_reference}")
    def propose_manual_outline_edit(
        outline_reference: str,
        payload: ManualOutlinePatchRequest,
        request: Request,
    ) -> dict[str, Any]:
        """把用户手工编辑转成 pending 变更单据，**不会立即生效**。

        路径参数优先按权威 `bible_assets.asset_id` 解析，兼容旧的运行态
        `outline_id` 链接；真正写入始终只认解析出的 asset_id。确认后由
        `POST /api/outline/proposals/{request_id}/apply` 统一落库。
        """
        try:
            proposal = _outline_service(request).create_manual_patch_proposal(
                outline_reference, payload
            )
        except OutlineNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OutlineEditInvalid as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OutlineEditRejected as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return {
            "request_id": proposal.patch.request_id,
            "status": "pending",
            "patch": proposal.patch.model_dump(mode="json"),
            "summary": proposal.summary,
            "message": "已生成待确认变更单据，需用户确认后生效。"
                       "请在确认界面检查变更内容，确认后再应用大纲 Patch。",
        }

    # ------------------------------------------------------------------
    # 应用已确认的 Patch
    # ------------------------------------------------------------------

    @router.post("/api/outline/proposals/{request_id}/apply")
    def apply_proposal(request_id: str, request: Request) -> dict[str, Any]:
        """应用已确认的大纲 Patch。

        未经确认的单据会被 State Manager 拒绝（409）——确认是
        `POST /api/chat/actions/{request_id}/confirm` 的事，本接口不代劳。

        单据本身不存在是 404：那是「你找的东西没有」，与「状态不允许」
        是两件事，用户的下一步动作不同（规格 23.1）。
        """
        if ChatRepository(_db(request)).get_action_request(request_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"大纲变更确认请求 {request_id} 不存在。请确认请求 ID 是否正确。",
            )
        try:
            asset_ids = _outline_service(request).apply_confirmed_proposal(request_id)
        except CanonWriteError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "request_id": request_id,
            "asset_ids": asset_ids,
            "message": f"大纲 Patch 已应用，写入 {len(asset_ids)} 条大纲。",
        }

    return router


def _require_project(request: Request, project_id: str, *, action: str) -> None:
    """项目不存在是 404，不是空结果。

    对只读接口尤其重要：返回空数组会让用户以为项目里还没有数据，
    而实际上项目 ID 就是错的（规格 23.1 不静默失败）。
    """
    if ProjectRepository(_db(request)).get(project_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"项目 {project_id} 不存在，无法{action}。请确认项目 ID 是否正确。",
        )


def _propose(request: Request, project_id: str, *, step: str) -> dict[str, Any]:
    """两个生成接口的公共实现。

    错误映射：前置条件不满足 → 409（用户可以修好再来）；
    投影不一致 → 409 并带上结构化报告；Agent 失败 → 502
    （失败源在模型侧，不是用户请求的错）。
    """
    service = _director_service(request)
    job_id = _invoking_task(request)
    try:
        if step == "volume":
            proposal = service.propose_first_volume_outline(project_id, job_id=job_id)
        elif step == "roll":
            proposal = service.propose_rolling_near_term_update(project_id, job_id=job_id)
        else:
            proposal = service.propose_first_near_term_outline(project_id, job_id=job_id)
    except OutlineGenerationBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (NarrativeLineProjectionError, OutlineProjectionError) as exc:
        raise HTTPException(
            status_code=409,
            detail={"message": str(exc), "report": exc.report.model_dump(mode="json")},
        ) from exc
    except OutlineDirectorError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "project_id": project_id,
        "request_id": proposal.patch.request_id,
        "status": "pending",
        "patch": proposal.patch.model_dump(mode="json"),
        "summary": proposal.summary,
        "message": (
            f"{proposal.summary}。提案尚未生效，请在确认界面逐项检查后确认——"
            "确认之后才会写入大纲。"
        ),
    }
