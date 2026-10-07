"""作者逐章重建缺失或过期摘要，不自动扩大为全书模型任务。"""
from database.connection import Database
from database.postcommit_store import PostcommitStore, PostcommitTaskStateError
from database.repositories.summary_evidence import SummaryEvidenceRepository
from database.repositories.projects import ProjectRepository
from schemas.summary_repair import SummaryHealthItem, SummaryHealthResponse, SummaryRebuildResponse
from services.commit_service import CommitNotFoundError
from services.postcommit_service import PostcommitService


class SummaryRepairService:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._evidence = SummaryEvidenceRepository(db)

    def list_health(self, project_id: str, *, before_chapter_id: str | None = None,
                    offset: int = 0, limit: int = 50) -> SummaryHealthResponse:
        if not ProjectRepository(self._db).exists(project_id):
            raise CommitNotFoundError("作品不存在。")
        before = None
        if before_chapter_id:
            row = self._db.query_one(
                "SELECT chapter_number FROM active_chapters WHERE chapter_id = ? AND project_id = ?",
                (before_chapter_id, project_id),
            )
            if row is None:
                raise CommitNotFoundError("当前章节不属于这个作品，无法检查前情摘要。")
            before = row["chapter_number"]
        # 分页只取有限章的正文做证据检查，避免打开报告就扫描整部长篇。
        rows = self._db.query_all(
            "SELECT chapter_id, chapter_number, title FROM active_chapters "
            "WHERE project_id = ? AND status = 'committed' AND (? IS NULL OR chapter_number < ?) "
            "ORDER BY chapter_number, chapter_id LIMIT ? OFFSET ?",
            (project_id, before, before, limit + 1, offset),
        )
        return SummaryHealthResponse(
            items=[SummaryHealthItem(**dict(row), reason=self._evidence.get(
                row["chapter_id"], project_id=project_id).reason) for row in rows[:limit]],
            next_offset=offset + limit if len(rows) > limit else None,
        )

    def rebuild(self, chapter_id: str, worker: PostcommitService) -> SummaryRebuildResponse:
        task = PostcommitStore(self._db).request_summary_rebuild(chapter_id)
        if task is None:
            return SummaryRebuildResponse(chapter_id=chapter_id, status="completed", idempotent=True,
                message="这章的摘要证据仍然有效，无需重新调用模型。")
        result = worker.run_task(task["task_id"])
        if result.status == "running":
            raise PostcommitTaskStateError("这章的摘要正在重建，请等待完成。")
        valid = self._evidence.get(chapter_id).reason is None
        return SummaryRebuildResponse(
            chapter_id=chapter_id, task_id=task["task_id"],
            status="completed" if result.status == "completed" and valid else "failed",
            message=("摘要原文证据已核对。下一次生成会使用新摘要；本次上下文报告保留原始记录。"
                     if result.status == "completed" and valid else
                     result.error or "摘要未能通过原文核验，保留原有内容，请检查任务记录后重试。"),
        )
