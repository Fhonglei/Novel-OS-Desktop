"""大纲查询契约与过滤（规格 26.3、13 章、10.1、23.1）。

三件事被钉住：

1. **过滤在 Repository 里做。** Router 与 Service 都不写 SQL——那会出现
   第二套过滤规则，两套迟早不一致。
2. **candidate 不混入默认结果。** 默认只返回 canon / plan；candidate 只在
   显式请求时出现，且绝不进生成可见集合（规格最高原则 17）。
3. **空结果有中文说明。** 空数组分不清「没有数据」与「功能没做」（规格 23.1）。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.repositories import BibleRepository
from main import create_app, generate_launch_token
from schemas.outline import OutlineQueryResponse
from tests.conftest_outline import apply_now, create_outline_patch, make_outline_service
from tests.conftest_db import make_project, make_test_db
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

BACKEND_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def seeded(db):
    """一个项目 + 四条大纲：卷纲、两条近纲、一条单章纲，另加一条 candidate。"""
    project_id = make_project(db)
    service, state = make_outline_service(db)
    ids = {
        "volume": apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-vol", level="volume", covers=None, volume_number=1))[0],
        "near_1_5": apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-near1", level="near_term", covers=(1, 5)))[0],
        "near_6_10": apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-near2", level="near_term", covers=(6, 10)))[0],
        "chapter_3": apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-ch3", level="chapter", covers=(3, 3)))[0],
        "candidate": apply_now(service, state, create_outline_patch(
            project_id, patch_id="p-cand", level="near_term", covers=(11, 15),
            status="candidate"))[0],
    }
    return project_id, ids, service


# ======================================================================
# Repository 层过滤
# ======================================================================


class TestRepositoryFilters:
    def test_default_excludes_candidate(self, db, seeded) -> None:
        project_id, ids, _ = seeded

        rows = BibleRepository(db).list_outline_projections(project_id)

        asset_ids = {row["asset_id"] for row in rows}
        assert ids["candidate"] not in asset_ids
        assert len(asset_ids) == 4
        assert {row["status"] for row in rows} == {"plan"}

    @pytest.mark.parametrize(
        ("level", "expected"),
        [("volume", {"volume"}), ("near_term", {"near_1_5", "near_6_10"}), ("chapter", {"chapter_3"})],
    )
    def test_filter_by_level(self, db, seeded, level: str, expected: set[str]) -> None:
        project_id, ids, _ = seeded

        rows = BibleRepository(db).list_outline_projections(project_id, level=level)

        assert {row["asset_id"] for row in rows} == {ids[key] for key in expected}

    def test_filter_by_status_candidate_is_explicit_only(self, db, seeded) -> None:
        project_id, ids, _ = seeded

        rows = BibleRepository(db).list_outline_projections(project_id, status="candidate")

        assert {row["asset_id"] for row in rows} == {ids["candidate"]}
        # candidate 仍然不在生成可见集合里。
        visible = BibleRepository(db).list_generation_visible(project_id, "outline")
        assert ids["candidate"] not in {record.asset_id for record in visible}

    def test_filter_by_status_canon_is_empty_for_patch_writes(self, db, seeded) -> None:
        """Patch 永远写不出 canon，所以按 canon 过滤必然为空。"""
        project_id, _, _ = seeded

        assert BibleRepository(db).list_outline_projections(project_id, status="canon") == []

    @pytest.mark.parametrize(
        ("chapter_from", "chapter_to", "expected"),
        [
            (1, 5, {"near_1_5", "chapter_3", "volume"}),
            (5, 5, {"near_1_5", "volume"}),
            (5, 6, {"near_1_5", "near_6_10", "volume"}),
            (6, 10, {"near_6_10", "volume"}),
            (11, 20, {"volume"}),
        ],
    )
    def test_chapter_range_boundaries(
        self, db, seeded, chapter_from: int, chapter_to: int, expected: set[str]
    ) -> None:
        """边界章节号必须闭区间命中；卷纲没有范围，按无界处理恒命中。"""
        project_id, ids, _ = seeded

        rows = BibleRepository(db).list_outline_projections(
            project_id, chapter_from=chapter_from, chapter_to=chapter_to
        )

        assert {row["asset_id"] for row in rows} == {ids[key] for key in expected}

    def test_combined_filters(self, db, seeded) -> None:
        project_id, ids, _ = seeded

        rows = BibleRepository(db).list_outline_projections(
            project_id, level="near_term", status="plan", chapter_from=6, chapter_to=7
        )

        assert {row["asset_id"] for row in rows} == {ids["near_6_10"]}

    def test_other_project_is_never_leaked(self, db, seeded) -> None:
        project_id, _, _ = seeded
        other = make_project(db, title="另一本书")
        service, state = make_outline_service(db)
        apply_now(service, state, create_outline_patch(other, patch_id="p-other"))

        rows = BibleRepository(db).list_outline_projections(project_id)

        assert all(row["asset_id"] for row in rows)
        assert len(rows) == 4


# ======================================================================
# Service 只转发，不自己写 SQL
# ======================================================================


class TestServiceDelegatesToRepository:
    def test_service_passes_filters_through(self, db, seeded) -> None:
        project_id, ids, service = seeded

        rows = service.list_projections(project_id, level="chapter")

        assert {row["asset_id"] for row in rows} == {ids["chapter_3"]}

    @pytest.mark.parametrize(
        "module", ["services/outline_service.py", "api/outline_router.py"]
    )
    def test_no_sql_outside_repository(self, module: str) -> None:
        """Service 与 Router 里不得出现 SQL——查询只能经 Repository。"""
        text = (BACKEND_ROOT / module).read_text(encoding="utf-8").lower()
        for verb in ("select ", "insert into", "update ", "delete from"):
            assert verb not in text, f"{module} 里出现了 SQL 片段 {verb!r}"

    def test_router_has_no_direct_db_execute(self) -> None:
        """Router 不得直接调 `db.execute` / `query_all` 之类。"""
        tree = ast.parse((BACKEND_ROOT / "api" / "outline_router.py").read_text(encoding="utf-8"))
        called = {
            node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert not called & {"execute", "execute_many", "query_all", "query_one", "query_scalar"}


# ======================================================================
# API 契约
# ======================================================================


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


class TestApiQueryContract:
    def _seed(self, client: TestClient) -> tuple[str, dict[str, str]]:
        project_id = client.post("/api/projects", json={"title": "查询契约"}).json()["project_id"]
        service, state = make_outline_service(client.app.state.db)
        ids = {
            "volume": apply_now(service, state, create_outline_patch(
                project_id, patch_id="q-vol", level="volume", covers=None, volume_number=1))[0],
            "near": apply_now(service, state, create_outline_patch(
                project_id, patch_id="q-near", level="near_term", covers=(1, 5)))[0],
            "candidate": apply_now(service, state, create_outline_patch(
                project_id, patch_id="q-cand", level="chapter", covers=(9, 9),
                status="candidate"))[0],
        }
        return project_id, ids

    def test_response_matches_pydantic_contract(self, client: TestClient) -> None:
        project_id, _ = self._seed(client)

        body = client.get(f"/api/projects/{project_id}/outline").json()

        # 用契约本身校验响应：字段名或类型漂移会在这里失败。
        parsed = OutlineQueryResponse.model_validate(body)
        assert parsed.project_id == project_id
        assert set(parsed.by_level) == {"volume", "near_term", "chapter"}

    def test_candidate_not_in_default_response(self, client: TestClient) -> None:
        project_id, ids = self._seed(client)

        body = client.get(f"/api/projects/{project_id}/outline").json()

        assert ids["candidate"] not in {row["asset_id"] for row in body["outlines"]}
        assert body["by_level"]["chapter"] == []

    def test_candidate_requires_explicit_status(self, client: TestClient) -> None:
        project_id, ids = self._seed(client)

        body = client.get(
            f"/api/projects/{project_id}/outline", params={"status": "candidate"}
        ).json()

        assert {row["asset_id"] for row in body["outlines"]} == {ids["candidate"]}

    def test_level_filter(self, client: TestClient) -> None:
        project_id, ids = self._seed(client)

        body = client.get(f"/api/projects/{project_id}/outline", params={"level": "volume"}).json()

        assert {row["asset_id"] for row in body["outlines"]} == {ids["volume"]}
        assert body["by_level"]["near_term"] == []

    def test_chapter_range_filter(self, client: TestClient) -> None:
        project_id, ids = self._seed(client)

        body = client.get(
            f"/api/projects/{project_id}/outline",
            params={"level": "near_term", "chapter_from": 5, "chapter_to": 5},
        ).json()

        assert {row["asset_id"] for row in body["outlines"]} == {ids["near"]}

    def test_filtered_out_everything_still_explains(self, client: TestClient) -> None:
        project_id, _ = self._seed(client)

        body = client.get(
            f"/api/projects/{project_id}/outline",
            params={"level": "near_term", "chapter_from": 50, "chapter_to": 60},
        ).json()

        assert body["outlines"] == []
        assert "没有符合当前筛选条件" in body["message"]
        assert "可以调整筛选条件" in body["message"]

    @pytest.mark.parametrize(
        ("params", "needle"),
        [
            ({"level": "main_line"}, "大纲层级非法"),
            ({"level": ""}, "大纲层级非法"),
            ({"status": "pending"}, "大纲分层非法"),
            ({"chapter_from": 10, "chapter_to": 2}, "章节范围非法"),
        ],
    )
    def test_illegal_filters_are_400_in_chinese(
        self, client: TestClient, params: dict, needle: str
    ) -> None:
        project_id, _ = self._seed(client)

        response = client.get(f"/api/projects/{project_id}/outline", params=params)

        assert response.status_code == 400, response.text
        assert needle in response.json()["detail"]

    @pytest.mark.parametrize("field", ["chapter_from", "chapter_to"])
    def test_chapter_number_below_one_is_422(self, client: TestClient, field: str) -> None:
        """章节号从 1 起算，0 与负数由 FastAPI 的 ge=1 拦下。"""
        project_id, _ = self._seed(client)

        response = client.get(f"/api/projects/{project_id}/outline", params={field: 0})

        assert response.status_code == 422
