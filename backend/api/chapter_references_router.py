"""知识库与本章参考的显式关联，可由工作台助手发现和调用。"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from services.chapter_references import ChapterReferenceService


class ReferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(min_length=1)
    excerpt: str = Field(min_length=1, max_length=16000)


def build_chapter_references_router():
    router = APIRouter(prefix="/api/projects/{project_id}/chapters/{chapter_id}/references", tags=["chapter-references"])

    def call(request, method, *args):
        try:
            return getattr(ChapterReferenceService(request.app.state.db), method)(*args)
        except ValueError as exc:
            raise HTTPException(400, detail={"message": str(exc)}) from exc

    @router.get("")
    def list_references(request: Request, project_id: str, chapter_id: str):
        return call(request, "list", project_id, chapter_id)

    @router.post("")
    def add_reference(request: Request, project_id: str, chapter_id: str, payload: ReferenceRequest):
        return call(request, "add", project_id, chapter_id, payload.document_id, payload.excerpt)

    @router.delete("/{reference_id}")
    def remove_reference(request: Request, project_id: str, chapter_id: str, reference_id: str):
        call(request, "remove", project_id, chapter_id, reference_id)
        return {"message": "已移除本章参考，历史任务快照保留。"}

    return router
