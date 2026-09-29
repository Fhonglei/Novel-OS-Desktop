"""章节级目标字数（迁移 027）：接口、优先级、与正文乐观锁互不干扰。

生成 payload 那一侧在 `test_chapters_api.py`（那里有记录派发的执行器）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def chapter_id(client: TestClient) -> str:
    project_id = client.post("/api/projects", json={"title": "黑焰纪"}).json()["project_id"]
    volume_id = client.post(
        f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
    ).json()["volume_id"]
    return client.post(
        f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
    ).json()["chapter_id"]


def _url(chapter_id: str) -> str:
    return f"/api/chapters/{chapter_id}/target-words"


def test_unset_chapter_follows_project_default(client: TestClient, chapter_id: str) -> None:
    body = client.get(_url(chapter_id)).json()
    assert body["target_words"] is None
    assert body["default_target_words"] == 3000
    assert body["effective_target_words"] == 3000
    assert body["source"] == "project"


def test_set_and_reset(client: TestClient, chapter_id: str) -> None:
    body = client.put(_url(chapter_id), json={"target_words": 5000}).json()
    assert (body["target_words"], body["effective_target_words"], body["source"]) == (5000, 5000, "chapter")
    assert client.get(_url(chapter_id)).json()["target_words"] == 5000

    body = client.put(_url(chapter_id), json={"target_words": None}).json()
    assert (body["target_words"], body["effective_target_words"], body["source"]) == (None, 3000, "project")


def test_unset_chapter_tracks_later_project_default_change(client: TestClient, chapter_id: str) -> None:
    """没设过的章节不把作品默认抄一份存下来：作品默认改了，它跟着变。"""
    project_id = client.get(f"/api/chapters/{chapter_id}").json()["project_id"]
    client.put(f"/api/projects/{project_id}", json={"chapter_target_words": 2200})
    assert client.get(_url(chapter_id)).json()["effective_target_words"] == 2200


@pytest.mark.parametrize("body", [{"target_words": 100}, {"target_words": 60_000}, {}])
def test_rejects_out_of_range_and_missing_field(client: TestClient, chapter_id: str, body: dict) -> None:
    """空请求体也拒：若当成 null，一次漏传字段就会悄悄清掉用户的设定。"""
    client.put(_url(chapter_id), json={"target_words": 4000})
    assert client.put(_url(chapter_id), json=body).status_code == 422
    assert client.get(_url(chapter_id)).json()["target_words"] == 4000


def test_unknown_chapter_is_404(client: TestClient) -> None:
    assert client.get(_url("nope")).status_code == 404
    assert client.put(_url("nope"), json={"target_words": 3000}).status_code == 404


def test_does_not_move_the_prose_lock_baseline(client: TestClient, chapter_id: str) -> None:
    """改目标字数后，编辑器手里的 updated_at 仍然能保存正文。

    `chapters.updated_at` 是正文乐观锁的基线。改标题曾经推进它却不更新编辑器
    的 base，之后每次保存都 409。
    """
    before = client.get(f"/api/chapters/{chapter_id}").json()["updated_at"]
    client.put(_url(chapter_id), json={"target_words": 4000})
    assert client.get(f"/api/chapters/{chapter_id}").json()["updated_at"] == before

    saved = client.put(
        f"/api/chapters/{chapter_id}",
        json={"content": "正文。", "expected_updated_at": before},
    )
    assert saved.status_code == 200


def test_word_count_report_compares_against_chapter_target(client: TestClient, chapter_id: str) -> None:
    """详情页的判定与写手收到的是同一个数。

    此前一律拿作品默认比：本章设成 1000、写出 1000，会按 3000 被判「不到一半」。
    """
    client.put(_url(chapter_id), json={"target_words": 1000})
    client.put(f"/api/chapters/{chapter_id}", json={"content": "字" * 1000})

    report = client.get(f"/api/chapters/{chapter_id}").json()["word_count_report"]
    assert report["target_words"] == 1000
    assert report["verdict"] == "ok"


def test_deleting_chapter_removes_its_target(client: TestClient, chapter_id: str) -> None:
    client.put(_url(chapter_id), json={"target_words": 4000})
    db = client.app.state.db
    db.execute("DELETE FROM chapters WHERE chapter_id = ?", (chapter_id,))
    assert db.query_scalar(
        "SELECT COUNT(*) FROM chapter_word_targets WHERE chapter_id = ?", (chapter_id,)
    ) == 0
