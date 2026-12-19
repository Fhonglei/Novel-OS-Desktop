"""章节生成与选区操作的领域协调层。"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Protocol

from database.job_store import JobStore
from database.finding_store import FindingStore
from database.repositories import ChapterRepository, JobRepository, ProjectRepository
from models.resolver import ModelResolutionError
from schemas.chapter_operations import (
    BlueprintUpdatedResponse,
    ChapterOperationIntent,
    ContinueProseRequest,
    GenerateBlueprintRequest,
    GenerateChapterRequest,
    ReviewChapterRequest,
    ReviseChapterRequest,
    SelectionOperation,
    SelectionOperationRequest,
    SummarizeChapterRequest,
    UpdateBlueprintRequest,
)
from schemas.jobs import JobAcceptedResponse, JobStatus, JobType, JobView
from schemas.workflow_policy import (
    REQUIRED_GENERATION_AGENT_IDS, required_agents_for_operation,
)
# 近纲跨度的唯一定义处。冷启动与滚动更新都用它，这里再抄一个 5 会让
# 「近纲覆盖几章」变成两处各说一遍、迟早分叉的数字。
from services.coldstart_service import NEAR_TERM_CHAPTER_COUNT
from services.workflow_artifacts import blueprint_fingerprint
from utils.creative_requirements import CREATIVE_PARAM_KEYS
from workflows.checkpointer import NovelOSCheckpointer

logger = logging.getLogger("novel_os.chapter_operations")


class ChapterOperationError(RuntimeError):
    """章节操作领域错误基类。"""


class ChapterOperationNotFoundError(ChapterOperationError):
    pass


class ChapterOperationConflictError(ChapterOperationError):
    pass


class ChapterOperationUnavailableError(ChapterOperationError):
    pass


class ChapterReadinessGate(Protocol):
    def assert_ready_for(self, agent_ids: list[str]) -> None:
        """验证章节正文生成所需 Agent 均已解析到模型。"""


class ChapterOperationExecutor(Protocol):
    def start_operation(
        self,
        *,
        job_id: str,
        project_id: str,
        chapter_id: str,
        thread_id: str,
        intent_request: dict[str, Any],
    ) -> None:
        """持久化初始状态并启动操作。"""

    def update_blueprint(
        self,
        *,
        job_id: str,
        chapter_id: str,
        project_id: str,
        blueprint: dict[str, Any],
    ) -> dict[str, Any]:
        """更新指定任务检查点中的 ChapterBlueprint。"""


class ChapterOperationsService:
    def __init__(
        self,
        *,
        chapter_repo: ChapterRepository,
        project_repo: ProjectRepository,
        job_repo: JobRepository,
        job_store: JobStore,
        executor: ChapterOperationExecutor | None,
        generation_readiness_gate: ChapterReadinessGate | None = None,
    ) -> None:
        self.chapter_repo = chapter_repo
        self.project_repo = project_repo
        self.job_repo = job_repo
        self.job_store = job_store
        self.executor = executor
        self.generation_readiness_gate = generation_readiness_gate

    def generate_chapter(
        self, chapter_id: str, request: GenerateChapterRequest
    ) -> JobAcceptedResponse:
        chapter = self._chapter(chapter_id, request.project_id)
        payload = request.model_dump(mode="json")
        payload.update(self._generation_constraints(chapter, request))
        if request.generation_params is not None:
            # null 预算表示本轮不限，不能被作品上一次的默认预算覆盖。
            payload.update(request.generation_params.model_dump(mode="json"))
        if request.blueprint_job_id:
            payload.update(self._confirmed_blueprint(chapter_id, request))
        self._assert_ready_for(required_agents_for_operation("chapter_generate", payload))
        self._assert_prose_fits_model(payload)
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_GENERATE,
            operation="chapter_generate",
            payload=payload,
        )

    def _confirmed_blueprint(
        self, chapter_id: str, request: GenerateChapterRequest
    ) -> dict[str, Any]:
        job = self.job_repo.get(request.blueprint_job_id)
        if job is None:
            raise ChapterOperationNotFoundError("已确认蓝图对应的任务不存在，请重新读取蓝图。")
        if job["project_id"] != request.project_id or job["chapter_id"] != chapter_id:
            raise ChapterOperationConflictError("蓝图任务不属于当前作品和章节。")
        if job["status"] not in {"completed", "paused", "awaiting_user"}:
            raise ChapterOperationConflictError("蓝图仍在生成或任务已失败，请等待规划完成后重新确认。")
        checkpoint = NovelOSCheckpointer(self.job_store._db, job_id=job["job_id"]).get_tuple(
            {"configurable": {"thread_id": job["thread_id"]}}
        )
        values = dict(checkpoint.checkpoint.get("channel_values", {})) if checkpoint else {}
        blueprint = values.get("chapter_blueprint")
        if not isinstance(blueprint, dict) or not blueprint:
            raise ChapterOperationConflictError("该任务尚未产出有效蓝图，请先生成并确认蓝图。")
        fingerprint = blueprint_fingerprint(blueprint)
        if request.blueprint_hash and fingerprint != request.blueprint_hash:
            raise ChapterOperationConflictError("蓝图已被修改，请重新读取并确认最新版本后再生成。")
        # 把已确认内容冻结在新任务输入里；节点不能回查另一个任务并换成新版本。
        return {
            "confirmed_blueprint": blueprint, "blueprint_hash": fingerprint,
            "confirmed_pacing_plan": values.get("pacing_plan"),
            "confirmed_foreshadow_plan": values.get("foreshadow_plan"),
            "confirmed_character_constraints": values.get("character_constraints"),
            "confirmed_worldbuilding_constraints": values.get("worldbuilding_constraints"),
        }

    def _generation_constraints(
        self, chapter: dict[str, Any], request: GenerateChapterRequest
    ) -> dict[str, Any]:
        """把确定性约束与项目创作参数算好塞进 payload。

        ## 为什么必须在这一层算

        规格 7.5：确定性任务用普通代码，不交给 Agent。`OutlineDirectorTask`
        为此把 `objective` 设为必填、并要求近纲任务必须带覆盖章节范围——
        它拒绝一个「你自己看着办」的输入。而工作流节点按设计不查库
        （最高原则 12 的同源约束），拿不到章号与项目参数。所以这些值
        只能由这里给出：服务层已经为了校验归属读过章节行。

        ## 这里补的每一项都对应一个此前被忽略的用户设置

        `candidate_count` / `revision_max_rounds` / `chapter_token_budget`
        是规格 29.2 的项目级创作参数，用户在新建项目时填、之后可改。
        节点读的是 `intent_request` 顶层的同名键，而在这条路径上那里
        原本什么都没有——于是候选数恒为 1、修订轮数恒为 3、token 预算
        恒为无限。UI 上那三个输入框看起来生效，实际一路被丢掉。
        """
        chapter_number = int(chapter["chapter_number"])
        goal = (chapter.get("chapter_goal") or "").strip()
        instruction = (request.instruction or "").strip()

        # objective 必填且不许为空串。三档回退都是真话，最后一档也说得出
        # 「这一章要干什么」——写「无」会让 Agent 拿着一句空指令去改近纲。
        if goal and instruction:
            objective = f"{goal}\n\n本次生成的额外要求：{instruction}"
        elif goal:
            objective = goal
        elif instruction:
            objective = instruction
        else:
            objective = (
                f"推进第 {chapter_number} 章。本章尚未设定章节目标，"
                "请依据近纲与已有正文判断本章应当承担的推进任务。"
            )

        project = self.project_repo.get(request.project_id) or {}
        constraints: dict[str, Any] = {
            "objective": objective,
            "required_level": "near_term",
            # 近纲窗口从本章开始，跨度沿用冷启动与滚动更新的同一个数
            # （`NEAR_TERM_CHAPTER_COUNT`），不在这里另立一个 5。
            "covers_from": chapter_number,
            "covers_to": chapter_number + NEAR_TERM_CHAPTER_COUNT - 1,
            "chapter_number": chapter_number,
        }
        # `chapter_target_words` / `chapter_word_tolerance` 也必须进 payload。
        #
        # 此前写手完全不知道要写多少字：它的 8 个入参里没有目标字数，提示词里
        # 的 `word_count` 只是**输出**字段（报告写了多少）。而章节详情接口会拿
        # `projects.chapter_target_words`（默认 3000）判定字数，低于一半直接报
        # 「不到目标的一半，这通常意味着正文没写完」（规格 29.3 判为 blocker）。
        #
        # 也就是说：写手按一个它没见过的数字被评判。用户在 UI 上把目标改成
        # 5000，写手依旧按自己的感觉写，然后被判超短——而那个判定说的是
        # 「写手没写完」，把配置未传达说成了执行失败，排查方向完全错。
        for key in (
            "candidate_count",
            "revision_max_rounds",
            "chapter_token_budget",
            "chapter_target_words",
            "chapter_word_tolerance",
        ):
            value = project.get(key)
            if value is not None:
                constraints[key] = value
        # 题材、视角、场景数、章末钩子（规格 29.2）。此前能存能改却不进生成链：
        # 用户关掉「强制章末钩子」，写手与规划拿到的输入完全一样。节点不查库，
        # 所以同样由这里放进 payload；渲染成中文要求见 utils.creative_requirements。
        for key in CREATIVE_PARAM_KEYS:
            value = project.get(key)
            if value is None:
                continue
            # SQLite 把布尔存成 0/1；原样传下去，渲染时 `is True` 判不出来。
            constraints[key] = bool(value) if key == "hook_required" else value
        # 本章单独设过目标字数就用本章的（迁移 027）。放在作品默认之后、
        # 调用方的 generation_params 之前：向导里「本次生成」的临时覆盖仍然最优先。
        target, source = self.chapter_repo.effective_target_words(
            chapter["chapter_id"], project
        )
        if source == "chapter":
            constraints["chapter_target_words"] = target
        return constraints

    def generate_blueprint(
        self, chapter_id: str, request: GenerateBlueprintRequest
    ) -> JobAcceptedResponse:
        chapter = self._chapter(chapter_id, request.project_id)
        self._assert_ready_for(("plot_planner",))
        payload = request.model_dump(mode="json")
        payload.update(self._generation_constraints(
            chapter, GenerateChapterRequest(project_id=request.project_id, instruction=request.instruction)
        ))
        if request.blueprint_job_id:
            payload.update(self._confirmed_blueprint(chapter_id, GenerateChapterRequest(
                project_id=request.project_id, blueprint_job_id=request.blueprint_job_id,
                blueprint_hash=request.blueprint_hash,
            )))
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_GENERATE,
            operation="blueprint_generate",
            payload=payload,
        )

    def update_blueprint(
        self, chapter_id: str, request: UpdateBlueprintRequest
    ) -> BlueprintUpdatedResponse:
        self._chapter(chapter_id, request.project_id)
        job = self.job_repo.get(request.job_id)
        if job is None:
            raise ChapterOperationNotFoundError(f"任务不存在：{request.job_id}")
        if job["project_id"] != request.project_id or job["chapter_id"] != chapter_id:
            raise ChapterOperationConflictError("任务与目标项目或章节不匹配")
        if job["status"] not in {
            JobStatus.PAUSED.value,
            JobStatus.AWAITING_USER.value,
            JobStatus.COMPLETED.value,
        }:
            raise ChapterOperationConflictError(
                f"任务状态「{job['status']}」不允许修改 Blueprint"
            )
        executor = self._executor()
        blueprint = executor.update_blueprint(
            job_id=request.job_id,
            chapter_id=chapter_id,
            project_id=request.project_id,
            blueprint=request.blueprint.model_dump(mode="json"),
        )
        return BlueprintUpdatedResponse(
            job_id=request.job_id,
            chapter_id=chapter_id,
            blueprint=blueprint,
            message="章节 Blueprint 已更新",
        )

    def review_chapter(
        self, chapter_id: str, request: ReviewChapterRequest
    ) -> JobAcceptedResponse:
        """审校**已有**正文：不规划、不重写，审完进人审，批准后可以提交。

        ## 补的是什么

        此前 `chapter_review` 不在选区操作集合里，于是走整章生成那条链——规划、
        写正文、审校。对一章手写稿点「审校」，得到的是一章新写的正文。

        而提交闸门要求「本章最近一次任务已通过人审」，手写或导入的章节从没跑过
        任务，于是**永远提交不了**：作者亲手写的章节进不了 Canon，下一章的上下文
        里也就没有它。直接放宽闸门会跳过连续性检查里的事实提取（truth events
        只在那里产生），下一章的连续性检查就看不见这一章发生过什么——那是静默的
        记忆断裂。所以走审校：闸门不放宽，事实照样提取。

        ## 为什么修订轮数固定为 0

        这是作者自己的字。自动修订会用补丁改写它，而作者要的是意见，不是代笔。
        审校意见照常给出；想让 AI 按意见改，在人审时选「修订」。
        """
        chapter = self._chapter(chapter_id, request.project_id)
        existing = chapter.get("draft_content") or ""
        if not existing and chapter.get("status") != "committed":
            existing = chapter.get("content") or ""
        if not existing.strip():
            if chapter.get("status") == "committed":
                raise ChapterOperationConflictError(
                    "这一章已经提交，而且没有未提交的修改，没有需要审校的新内容。"
                    "改动正文后会产生草稿，再审校那份草稿。"
                )
            raise ChapterOperationConflictError(
                "这一章还没有正文，没有可审校的内容。先写正文，或用「生成本章」。"
            )
        payload = request.model_dump(mode="json")
        self._assert_ready_for(required_agents_for_operation("chapter_review", payload))
        # 字数、题材、视角等约束也要带上：审校会按目标字数判篇幅、按视角判写法。
        payload.update(self._generation_constraints(
            chapter, GenerateChapterRequest(project_id=request.project_id)
        ))
        payload["existing_draft"] = existing
        payload["revision_max_rounds"] = 0
        payload["candidate_count"] = 1
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_REVIEW,
            operation="chapter_review",
            payload=payload,
        )

    def revise_chapter(
        self, chapter_id: str, request: ReviseChapterRequest
    ) -> JobAcceptedResponse:
        chapter = self._chapter(chapter_id, request.project_id)
        existing = chapter.get("draft_content") or ""
        if not existing and chapter.get("status") != "committed":
            existing = chapter.get("content") or ""
        if not existing.strip():
            raise ChapterOperationConflictError("当前章节没有待修订草稿，请先写正文并完成审稿。")
        findings = FindingStore(self.job_store._db).active_for_draft(
            project_id=request.project_id, chapter_id=chapter_id,
            draft_hash=hashlib.sha256(existing.encode("utf-8")).hexdigest(),
            finding_ids=request.finding_ids,
        )
        if {item["finding_id"] for item in findings} != set(request.finding_ids):
            raise ChapterOperationConflictError(
                "所选意见不属于当前版本的未处理审稿结果，请重新审稿或刷新后再修订。"
            )
        payload = request.model_dump(mode="json")
        payload.update(self._generation_constraints(chapter, GenerateChapterRequest(project_id=request.project_id)))
        payload.update({"existing_draft": existing, "revision_findings": findings,
                        "revision_max_rounds": 1, "candidate_count": 1})
        self._assert_ready_for(required_agents_for_operation("chapter_revise", payload))
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_REVISE,
            operation="chapter_revise",
            payload=payload,
        )

    def operate_selection(
        self,
        operation: SelectionOperation,
        request: SelectionOperationRequest,
    ) -> JobAcceptedResponse:
        chapter = self._chapter(request.chapter_id, request.project_id)
        source_kind = "draft" if chapter.get("draft_content") else "content"
        source = chapter.get("draft_content") or chapter.get("content") or ""
        if not source:
            raise ChapterOperationConflictError("章节没有可供选区操作的正文")
        if request.selection_end > len(source):
            raise ChapterOperationConflictError(
                f"选区结束位置超出正文长度（{len(source)}）"
            )
        self._assert_ready_for(("reviser", "reviewer_editor"))
        self._assert_cloud_consent("selection_polish", request.cloud_consented)
        payload = request.model_dump(mode="json")
        payload.update(
            {
                "source_kind": source_kind,
                "full_text": source,
                "source_hash": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                "selected_text": source[
                    request.selection_start : request.selection_end
                ],
            }
        )
        return self._start(
            chapter_id=request.chapter_id,
            project_id=request.project_id,
            job_type=JobType(f"selection_{operation.value}"),
            operation=f"selection_{operation.value}",
            payload=payload,
        )

    def continue_prose(self, request: ContinueProseRequest) -> JobAcceptedResponse:
        """从光标处续写。

        ## 为什么在这里就把前文切好放进 payload

        Agent 与工作流节点都不查库（规格 7.5、9.7 第 3、5 条）。前文是从库里
        那份正文切出来的，所以切片必须发生在服务层。

        与选区操作同一条理由：后端读的是**库里那份**正文，本地未保存的改动它
        看不见。前端在发起前会 flush 草稿。
        """
        self._assert_ready_for(("prose_writer", "reviewer_editor"))
        self._assert_cloud_consent("chapter_continue", request.cloud_consented)
        chapter = self._chapter(request.chapter_id, request.project_id)
        source = chapter.get("draft_content") or chapter.get("content") or ""
        if not source:
            raise ChapterOperationConflictError(
                "这一章还没有正文，续写没有可接的内容。先写下开头再用续写。"
            )
        if request.cursor_offset > len(source):
            raise ChapterOperationConflictError(
                f"光标位置超出正文长度（{len(source)}）"
            )

        payload = request.model_dump(mode="json")
        payload.update({
            "source_kind": "draft" if chapter.get("draft_content") else "content",
            "source_hash": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            # 续写在光标处插入，所以选区是零宽的——补丁层按这个坐标落插入补丁。
            "selection_start": request.cursor_offset,
            "selection_end": request.cursor_offset,
            "selected_text": "",
            # 前文。只给光标之前那一段，不给整章——续写要接的是这里。
            #
            # 上限 4000 字：足够给模型两三章的语感与最近剧情，又不至于让一次
            # 续写把整章塞进 prompt。光标之前不足 4000 字时给全部。
            "preceding_text": source[max(0, request.cursor_offset - 4000):request.cursor_offset],
        })
        return self._start(
            chapter_id=request.chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_CONTINUE,
            operation=JobType.CHAPTER_CONTINUE.value,
            payload=payload,
        )

    def summarize_chapter(self, request: SummarizeChapterRequest) -> JobAcceptedResponse:
        """总结整章或一段选区。

        结果只回给界面展示，不写 `chapters.summary`——那个字段是**已提交**正文的
        派生物（`StateManager.save_chapter_summary` 的注释），而这里跑的是草稿。
        草稿摘要写进去会被下游当成 Canon 派生事实读（最高原则 13）。
        """
        self._assert_ready_for(("summarizer",))
        self._assert_cloud_consent("summary", request.cloud_consented)
        chapter = self._chapter(request.chapter_id, request.project_id)
        source = chapter.get("draft_content") or chapter.get("content") or ""
        if not source:
            raise ChapterOperationConflictError("这一章还没有正文，没有可总结的内容。")

        payload = request.model_dump(mode="json")
        payload.update({
            "source_kind": "draft" if chapter.get("draft_content") else "content",
            "source_hash": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        })
        if request.selection_start is not None and request.selection_end is not None:
            if request.selection_end > len(source):
                raise ChapterOperationConflictError(
                    f"选区结束位置超出正文长度（{len(source)}）"
                )
            payload["selected_text"] = source[request.selection_start:request.selection_end]
        else:
            # 整章：节点读 full_text。同样在服务层切好，节点不查库。
            payload["selected_text"] = ""
            payload["selection_start"] = 0
            payload["selection_end"] = 0
            payload["full_text"] = source
        return self._start(
            chapter_id=request.chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_SUMMARIZE,
            operation=JobType.CHAPTER_SUMMARIZE.value,
            payload=payload,
        )

    def _assert_generation_ready(self) -> None:
        self._assert_ready_for(REQUIRED_GENERATION_AGENT_IDS)

    def _assert_ready_for(self, agent_ids: tuple[str, ...]) -> None:
        if self.generation_readiness_gate is None:
            return
        try:
            self.generation_readiness_gate.assert_ready_for(list(agent_ids))
        except ModelResolutionError as exc:
            raise ChapterOperationUnavailableError(exc.message) from exc

    def _assert_prose_fits_model(self, payload: dict[str, Any]) -> None:
        """写手模型的输出上限连正文都放不下时，在启动任务之前拒绝。

        写手内部还有同一道检查（最后一道），但那时规划已经跑完、钱已经花了。
        口径与写手共用 `utils.prose_budget`，两处不会判出不同结论。
        读的是合并完覆盖之后的 payload：向导里「本次生成」的目标字数优先。
        没有提供输出上限查询的就绪门（测试替身、旧实现）不拦，与云端告知同一处理。
        """
        gate = self.generation_readiness_gate
        if gate is None or not hasattr(gate, "output_limit_for"):
            return
        from utils.prose_budget import ceiling_shortfall_message, prose_token_budget

        target = payload.get("chapter_target_words")
        tolerance = payload.get("chapter_word_tolerance")
        budget = prose_token_budget(target, tolerance)
        if budget.upper_words is None:
            return
        try:
            ceiling = gate.output_limit_for("prose_writer")
        except ModelResolutionError as exc:
            raise ChapterOperationUnavailableError(exc.message) from exc
        message = ceiling_shortfall_message(budget, target, ceiling)
        if message is not None:
            raise ChapterOperationUnavailableError(message)

    def _assert_cloud_consent(self, operation: str, consented: bool | None) -> None:
        # 旧客户端未声明此字段时保留原契约；新界面始终显式发送本次告知状态。
        gate = self.generation_readiness_gate
        if consented is not False or gate is None or not hasattr(gate, "operation_readiness"):
            return
        ready = gate.operation_readiness(operation)
        if not ready.ready:
            raise ChapterOperationUnavailableError("；".join(ready.issues))
        if ready.requires_cloud_consent:
            raise ChapterOperationConflictError("本次操作使用云端模型，请先确认云端传输告知。")

    def _start(
        self,
        *,
        chapter_id: str,
        project_id: str,
        job_type: JobType,
        operation: str,
        payload: dict[str, Any],
    ) -> JobAcceptedResponse:
        self._chapter(chapter_id, project_id)
        executor = self._executor()
        intent = ChapterOperationIntent(operation=operation, payload=payload).model_dump(mode="json")
        from services.workspace_invocation import create_child_job
        job, reused = create_child_job(self.job_store, intent=intent,
            project_id=project_id,
            chapter_id=chapter_id,
            job_type=job_type,
            progress_note="任务正在初始化",
        )
        intent = ChapterOperationIntent(
            operation=operation,
            payload=payload,
        ).model_dump(mode="json")
        if reused:
            return JobAcceptedResponse(job=JobView.model_validate(job), stream_url=f"/api/jobs/{job['job_id']}/stream")
        try:
            executor.start_operation(
                job_id=job["job_id"],
                project_id=project_id,
                chapter_id=chapter_id,
                thread_id=job["thread_id"],
                intent_request=intent,
            )
        except Exception as start_error:
            try:
                self.job_store.transition(
                    job["job_id"],
                    JobStatus.RUNNING,
                    progress_note="任务初始化失败",
                )
                # 带上真实原因：原先写死一句「任务初始化或调度失败」，等于把
                # 唯一的线索丢在栈上。异常虽然会重新抛给 HTTP 层，但那只回给
                # 发起的那一次请求；刷新页面后控制台与首页待办读的是这条记录，
                # 到那时「为什么失败」已经无处可查。文案与 executor 的
                # `工作流异常：{exc}` 保持一致，便于按前缀区分两个失败阶段。
                self.job_store.finish(
                    job["job_id"],
                    status=JobStatus.FAILED,
                    error_type="operation_start_failed",
                    error_detail=f"任务初始化或调度失败：{start_error}",
                )
            except Exception:
                # 兜底的兜底：记账本身失败了。这里绝不能让二次异常盖住 start_error
                # ——那才是用户要看的原因。但也不能完全静默：如果 job_store 出了
                # 问题，这条任务在库里会停在一个说不通的状态（RUNNING 却没有执行
                # 者），而唯一能解释它的线索就只剩这条日志。
                logger.exception(
                    "[chapter_operations] job=%s 调度失败后写入失败原因也失败了",
                    job["job_id"],
                )
            raise
        current = self.job_store.get_required(job["job_id"])
        return JobAcceptedResponse(
            job=JobView.model_validate(current),
            stream_url=f"/api/jobs/{job['job_id']}/stream",
        )

    def _chapter(self, chapter_id: str, project_id: str) -> dict[str, Any]:
        if not self.project_repo.exists(project_id):
            raise ChapterOperationNotFoundError(f"项目不存在：{project_id}")
        chapter = self.chapter_repo.get(chapter_id)
        if chapter is None or chapter["project_id"] != project_id:
            raise ChapterOperationNotFoundError(f"章节不存在：{chapter_id}")
        return chapter

    def _executor(self) -> ChapterOperationExecutor:
        if self.executor is None:
            raise ChapterOperationUnavailableError("章节工作流执行器尚未就绪")
        return self.executor
