"""正文的首段缩进与结尾换行必须原样存、原样读。

此前章节 DTO 设了 `str_strip_whitespace=True`，作用在请求模型上：中文小说首段的
全角缩进「　　」是字符串开头，存进库之前就被剥掉，每次自动保存都删一次。
差异片段与修订补丁同理，剥过的片段拼不回原文、剥过的补丁定位不到。
"""

from __future__ import annotations

import typing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

import schemas.project as project_schemas
import schemas.revision_patch as patch_schemas
from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

TEXT = "　　第一段。\n\n　　第二段。\n"


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def chapter_id(client: TestClient) -> str:
    project_id = client.post("/api/projects", json={"title": "t"}).json()["project_id"]
    volume_id = client.post(f"/api/projects/{project_id}/volumes", json={"title": "v"}).json()["volume_id"]
    return client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "c"}).json()["chapter_id"]


def test_draft_keeps_indent_and_trailing_newline(client: TestClient, chapter_id: str) -> None:
    client.put(f"/api/chapters/{chapter_id}", json={"draft_content": TEXT})

    assert client.app.state.db.query_scalar(
        "SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapter_id,)
    ) == TEXT, "存进库之前就被剥了"
    assert client.get(f"/api/chapters/{chapter_id}").json()["draft_content"] == TEXT


def test_content_and_its_version_keep_indent(client: TestClient, chapter_id: str) -> None:
    client.put(f"/api/chapters/{chapter_id}", json={"content": TEXT})

    assert client.get(f"/api/chapters/{chapter_id}").json()["content"] == TEXT
    versions = client.get(f"/api/chapters/{chapter_id}/versions").json()
    items = versions if isinstance(versions, list) else versions["items"]
    detail = client.get(f"/api/chapters/{chapter_id}/versions/{items[0]['version_id']}").json()
    assert detail["content"] == TEXT


def test_titles_are_still_trimmed(client: TestClient, chapter_id: str) -> None:
    """只有正文不剥：标题这类短文本粘贴时常带空白，照旧剥。"""
    client.put(f"/api/chapters/{chapter_id}", json={"title": "  第一章  "})
    assert client.get(f"/api/chapters/{chapter_id}").json()["title"] == "第一章"


def _opts_out(annotation: object) -> bool:
    """注解里有没有 `strip_whitespace=False`。

    要递归：`ProseText | None` 的约束在联合类型的参数里，不在字段顶层 metadata 上。
    """
    if getattr(annotation, "strip_whitespace", None) is False:
        return True
    return any(_opts_out(arg) for arg in (
        *getattr(annotation, "__metadata__", ()), *typing.get_args(annotation),
    ))


def _strips(model: type[BaseModel], field: str) -> bool:
    if not model.model_config.get("str_strip_whitespace"):
        return False
    info = model.model_fields[field]
    return not (_opts_out(info.annotation) or any(_opts_out(meta) for meta in info.metadata))


@pytest.mark.parametrize(("model", "field"), [
    (patch_schemas.RevisionPatchCreateRequest, "original_text"),
    (patch_schemas.RevisionPatchCreateRequest, "replacement_text"),
    (project_schemas.DiffSegmentView, "text"),
])
def test_patch_and_diff_text_is_not_stripped(model: type[BaseModel], field: str) -> None:
    assert not _strips(model, field)


def test_no_chapter_prose_field_in_project_schemas_is_stripped() -> None:
    """守卫：以后在 schemas/project.py 新增正文字段忘了用 ProseText，这里会红。"""
    offenders = [
        f"{name}.{field}"
        for name, model in vars(project_schemas).items()
        if isinstance(model, type) and issubclass(model, BaseModel)
        and model.__module__ == project_schemas.__name__
        for field in ("content", "draft_content")
        if field in model.model_fields and _strips(model, field)
    ]
    assert offenders == [], f"这些正文字段会被剥首尾空白（首段缩进会丢）：{offenders}"
