"""章节生成与选区操作的领域协调层。"""

from __future__ import annotations

import hashlib
from typing import Any, Protocol

from database.job_store import JobStore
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


REQUIRED_GENERATION_AGENT_IDS: tuple[str, ...] = (
    "outline_director",
    "plot_planner",
    "character_keeper",
    "worldbuilding_keeper",
    "pacing_controller",
    "foreshadow_tracker",
    "narrative_line_keeper",
    "prose_writer",
    "reviewer_reader",
    "reviewer_professional",
    "reviewer_editor",
    "continuity_checker",
    "redline_checker",
    "reviser",
)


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
        self._chapter(chapter_id, request.project_id)
        self._assert_generation_ready()
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_GENERATE,
            operation="chapter_generate",
            payload=request.model_dump(mode="json"),
        )

    def generate_blueprint(
        self, chapter_id: str, request: GenerateBlueprintRequest
    ) -> JobAcceptedResponse:
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_GENERATE,
            operation="blueprint_generate",
            payload=request.model_dump(mode="json"),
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
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_REVIEW,
            operation="chapter_review",
            payload=request.model_dump(mode="json"),
        )

    def revise_chapter(
        self, chapter_id: str, request: ReviseChapterRequest
    ) -> JobAcceptedResponse:
        return self._start(
            chapter_id=chapter_id,
            project_id=request.project_id,
            job_type=JobType.CHAPTER_REVISE,
            operation="chapter_revise",
            payload=request.model_dump(mode="json"),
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
        payload = request.model_dump(mode="json")
        payload.update(
            {
                "source_kind": source_kind,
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
        self._assert_generation_ready()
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
        self._assert_generation_ready()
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
        if self.generation_readiness_gate is None:
            return
        try:
            self.generation_readiness_gate.assert_ready_for(
                list(REQUIRED_GENERATION_AGENT_IDS)
            )
        except ModelResolutionError as exc:
            raise ChapterOperationUnavailableError(exc.message) from exc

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
        job = self.job_store.create(
            project_id=project_id,
            chapter_id=chapter_id,
            job_type=job_type,
            progress_note="任务正在初始化",
        )
        intent = ChapterOperationIntent(
            operation=operation,
            payload=payload,
        ).model_dump(mode="json")
        try:
            executor.start_operation(
                job_id=job["job_id"],
                project_id=project_id,
                chapter_id=chapter_id,
                thread_id=job["thread_id"],
                intent_request=intent,
            )
        except Exception:
            try:
                self.job_store.transition(
                    job["job_id"],
                    JobStatus.RUNNING,
                    progress_note="任务初始化失败",
                )
                self.job_store.finish(
                    job["job_id"],
                    status=JobStatus.FAILED,
                    error_type="operation_start_failed",
                    error_detail="任务初始化或调度失败",
                )
            except Exception:
                pass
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
