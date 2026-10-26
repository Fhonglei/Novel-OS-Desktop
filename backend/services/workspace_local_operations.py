"""只登记同步 SQLite 操作，供助手把业务结果与步骤凭据一起提交。"""

from schemas import project as dto
from services.project_service import ProjectService


LOCAL_OPERATIONS = {
    "POST /api/projects/{project_id}/volumes": ("create_volume", "project_id", dto.VolumeCreateRequest, 201),
    "POST /api/volumes/{volume_id}/chapters": ("create_chapter", "volume_id", dto.ChapterCreateRequest, 201),
    "PUT /api/chapters/{chapter_id}": ("update_chapter", "chapter_id", dto.ChapterUpdateRequest, 200),
    "PUT /api/projects/{project_id}": ("update_project", "project_id", dto.ProjectUpdateRequest, 200),
    "PUT /api/volumes/{volume_id}": ("update_volume", "volume_id", dto.VolumeUpdateRequest, 200),
    "POST /api/chapters/{chapter_id}/move": ("move_chapter", "chapter_id", dto.ChapterMoveRequest, 200),
    "POST /api/projects": ("create_project", None, dto.ProjectCreateRequest, 201),
}


def execute_local_operation(db, operation, path, body):
    method, key, schema, status = LOCAL_OPERATIONS[operation]
    payload = schema.model_validate(body or {})
    service = ProjectService(db)
    if method == "move_chapter":
        result = service.move_chapter(path[key], payload.volume_id, payload.expected_volume_id)
    elif key is None:
        result = getattr(service, method)(payload)
    else:
        result = getattr(service, method)(path[key], payload)
    return {"status_code": status, "data": result.model_dump(mode="json")}
