"""作者偏好档案必须能录入、并且真的到达写手（规格第 10 章第 14 类）。

此前 schema 在，但设定库不能录、生成链不读：作者写下的习惯与禁忌，写手永远看不到。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.prose_writer import ProseWriterAgent
from database.connection import Database
from main import create_app, generate_launch_token
from providers.fake import FakeProvider, FakeProviderConfig
from schemas.workflow import ChapterWorkflowState
from services.author_preferences import MAX_INJECTED_PREFERENCES, injectable_author_preferences
from tests.conftest_db import make_asset, make_project, make_test_db
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


def _pref(db: Database, project_id: str, pattern: str, *, status: str = "canon", **extra: Any) -> str:
    return make_asset(
        db, project_id, asset_type="author_preference", name=pattern[:10],
        payload={"observed_pattern": pattern, **extra}, status=status,
    )


# ---------------------------------------------------------------------------
# 取哪些
# ---------------------------------------------------------------------------


def test_only_canon_preferences_are_injected(db: Database) -> None:
    """candidate 不自动进上下文（最高原则 17）：表单录入默认是 candidate，要转正才生效。"""
    project_id = make_project(db)
    _pref(db, project_id, "对白只用说和问", suggested_action="情绪靠动作表现")
    _pref(db, project_id, "还没转正的一条", status="candidate")

    injected = injectable_author_preferences(db, project_id)

    assert [item["observed_pattern"] for item in injected] == ["对白只用说和问"]
    assert injected[0]["suggested_action"] == "情绪靠动作表现"


def test_unconfirmed_inferred_preferences_are_skipped(db: Database) -> None:
    """带证据章节、作者没确认的，是推断出来的偏好，schema 明写不注入。"""
    project_id = make_project(db)
    _pref(db, project_id, "推断的偏好", evidence_chapters=[3, 5], confirmed_by_user=False)
    _pref(db, project_id, "确认过的推断", evidence_chapters=[3, 5], confirmed_by_user=True)
    _pref(db, project_id, "手动录入的")  # 没有证据章节：作者亲手写又亲手转正

    patterns = {item["observed_pattern"] for item in injectable_author_preferences(db, project_id)}

    assert patterns == {"确认过的推断", "手动录入的"}


def test_sorted_by_confidence_and_capped(db: Database) -> None:
    project_id = make_project(db)
    for index in range(MAX_INJECTED_PREFERENCES + 5):
        _pref(db, project_id, f"偏好{index:02d}", confidence=index / 100)

    injected = injectable_author_preferences(db, project_id)

    assert len(injected) == MAX_INJECTED_PREFERENCES
    confidences = [item["confidence"] for item in injected]
    assert confidences == sorted(confidences, reverse=True)


def test_other_projects_preferences_do_not_leak(db: Database) -> None:
    mine, other = make_project(db), make_project(db)
    _pref(db, other, "别的书的偏好")
    assert injectable_author_preferences(db, mine) == []


# ---------------------------------------------------------------------------
# 到达写手
# ---------------------------------------------------------------------------


def _write(preferences: list[dict[str, Any]] | None) -> str:
    provider = FakeProvider(FakeProviderConfig(
        structured_response={"content": "正文", "word_count": 2, "paragraph_count": 1}
    ))
    ProseWriterAgent(provider=provider, model_id="fake/model").write_prose(
        context_packet="上下文",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "目标", "reader_pull": {}},
        pacing_plan={}, foreshadow_plan={}, character_constraints=[], worldbuilding_constraints=[],
        author_preferences=preferences,
    )
    return provider.calls[-1].messages[0]["content"]


def test_prose_writer_prompt_lists_each_preference_with_its_action() -> None:
    prompt = _write([
        {"observed_pattern": "对白只用说和问", "suggested_action": "情绪靠动作表现"},
        {"observed_pattern": "不写天气开篇", "suggested_action": None},
    ])
    assert "- 对白只用说和问——情绪靠动作表现" in prompt
    assert "- 不写天气开篇" in prompt
    assert "{{author_preferences}}" not in prompt


def test_prose_writer_without_preferences_says_none() -> None:
    assert "作者没有录入写作偏好" in _write(None)


class _CapturingWriter:
    def __init__(self) -> None:
        self.contexts: list[dict[str, Any]] = []

    def write(self, *, context: dict[str, Any], job_id: str, node_name: str) -> str:
        self.contexts.append(context)
        return "正文。"


class _NoCancel:
    def check(self, job_id: str) -> None:
        return None


def test_write_prose_node_passes_preferences_from_state() -> None:
    from workflows.nodes import make_write_prose

    writer = _CapturingWriter()
    make_write_prose(writer, _NoCancel())(ChapterWorkflowState(
        job_id="job-1", project_id="p", thread_id="t", context_packet_id="packet-1",
        chapter_blueprint={"scene_list": [], "key_beats": [], "chapter_goal": "目标"},
        author_preferences=[{"observed_pattern": "对白只用说和问"}],
    ))

    assert writer.contexts[-1]["author_preferences"] == [{"observed_pattern": "对白只用说和问"}]


def test_executor_seeds_preferences_into_initial_state() -> None:
    """入口查库放进 state：节点不查库，入口不放，写手就永远收到空列表。"""
    source = (Path(__file__).resolve().parents[1] / "workflows" / "executor.py").read_text(encoding="utf-8")
    assert "author_preferences=injectable_author_preferences(self._db, project_id)" in source


# ---------------------------------------------------------------------------
# 能录入
# ---------------------------------------------------------------------------


def test_form_fields_are_accepted_by_the_api(temp_data_dir: Path) -> None:
    """前端表单只给这三个字段；接口必须照收，其余字段走 schema 默认值。"""
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as client:
        client.headers.update({TOKEN_HEADER: token})
        project_id = client.post("/api/projects", json={"title": "黑焰纪"}).json()["project_id"]

        response = client.post(
            f"/api/projects/{project_id}/bible/author_preference",
            json={"name": "对白动词", "payload": {
                "observed_pattern": "对白只用说和问",
                "suggested_action": "情绪靠动作表现",
                "preference_type": "对白",
            }},
        )
        assert response.status_code == 201, response.text
        assert response.json()["status"] == "candidate"
