"""真实规划图的蓝图编辑必须能从原检查点回读。"""

from schemas.chapter_operations import GenerateBlueprintRequest, UpdateBlueprintRequest
from schemas.workspace_operations import WorkspaceOperation
from services.workspace_operation_verification import verify_operation
from tests.test_ui_workflow_repair import workflow, wait  # noqa: F401


def test_blueprint_edit_checks_persisted_production_graph_and_rejects_stale_result(workflow):
    db, project_id, chapter_id, _, executor, operations, jobs, *_ = workflow
    job_id = wait(executor, operations.generate_blueprint(chapter_id, GenerateBlueprintRequest(project_id=project_id)))
    blueprint = {**jobs.workflow_snapshot(job_id)["blueprint"], "chapter_goal": "作者确认的新目标"}
    body = UpdateBlueprintRequest(project_id=project_id, job_id=job_id, blueprint=blueprint)
    saved = operations.update_blueprint(chapter_id, body)
    operation = WorkspaceOperation(operation_key="chapters.update_blueprint", route="PUT /api/chapters/{chapter_id}/blueprint",
        name="修改章节蓝图", category="章节", effect="update", scope="project", confirmation="confirm", verification="record")
    arguments = dict(project_id=project_id, path={"chapter_id": chapter_id}, body=body.model_dump(mode="json"))
    result = {"status_code": 200, "data": saved.model_dump(mode="json")}
    checked = verify_operation(db, operation, result, **arguments)
    assert checked["business_complete"], checked
    executor.update_blueprint(job_id=job_id, chapter_id=chapter_id, project_id=project_id,
        blueprint={**blueprint, "chapter_goal": "作者后来改过的目标"})
    assert not verify_operation(db, operation, result, **arguments)["business_complete"]
