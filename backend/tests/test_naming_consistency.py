"""设定库命名一致性：服务的界面形状与只读路由。

判据本身（三类冲突、不误报两个互不相干的角色）已由
`test_phase11_novel30_acceptance.py::TestSpecItem9NamingConsistency` 在 30 章语料上钉住。
这里钉的是接上生产入口后才出现的东西：

- 空库、只有候选、比对过没问题——三种「没有问题条目」必须能分辨，
  否则用户会把「库是空的」读成「命名没问题」；
- 每条问题都带着涉及的资产 id，前端才能点进去；
- 给用户看的文案是中文类型名，不漏英文枚举值；
- `inspect_project` 与 `check_project` 用的是同一份判据，不会两个口径。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.repositories import BibleRepository
from main import create_app, generate_launch_token
from services.naming_consistency_service import NamingConsistencyService
from tests.conftest_db import make_asset, make_project, make_test_db
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def db(tmp_path: Path):
    database = make_test_db(tmp_path)
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def project_id(db: Database) -> str:
    return make_project(db, title="命名检查")


def _inspect(db: Database, project_id: str):
    return NamingConsistencyService(BibleRepository(db)).inspect_project(project_id)


def _character(db: Database, project_id: str, name: str, aliases: list[str] | None = None,
               *, status: str = "canon") -> str:
    return make_asset(db, project_id, asset_type="character", name=name,
                      payload={"aliases": aliases or []}, status=status)


class TestEmptyIsNotClean:
    """「没有问题条目」有三种含义，必须分得开。"""

    def test_empty_library_says_nothing_to_compare(self, db: Database, project_id: str) -> None:
        report = _inspect(db, project_id)
        assert report.issues == []
        assert report.checked_asset_count == 0
        assert "还没有" in report.message
        assert "不代表命名没有问题" in report.message
        assert "未发现" not in report.message

    def test_candidates_only_are_reported_as_skipped(self, db: Database, project_id: str) -> None:
        """候选层同名不算缺陷，但要告诉用户它们没被查，而不是装作不存在。"""
        _character(db, project_id, "陆昭", status="candidate")
        _character(db, project_id, "陆昭", status="candidate")
        report = _inspect(db, project_id)
        assert report.checked_asset_count == 0
        assert report.skipped_candidate_count == 2
        assert report.issues == []
        assert "2 条待确认" in report.message

    def test_clean_library_reports_how_many_were_checked(self, db: Database, project_id: str) -> None:
        _character(db, project_id, "林烬", ["黑焰公子"])
        _character(db, project_id, "沈重楼", ["沈老"])
        make_asset(db, project_id, asset_type="location", name="青云渡", status="plan")
        report = _inspect(db, project_id)
        assert report.issues == []
        assert report.checked_asset_count == 3
        assert "检查了 3 个" in report.message and "未发现" in report.message
        counts = {item.asset_type: item.count for item in report.checked_by_type}
        assert counts == {"character": 2, "location": 1, "faction": 0, "item": 0, "term": 0}
        assert report.is_model_generated is False
        assert "不检查正文" in report.scope_note

    def test_same_name_across_types_is_not_a_conflict(self, db: Database, project_id: str) -> None:
        """人叫「青云」、地方也叫「青云」是常见写法，不是同人异名。"""
        _character(db, project_id, "青云")
        make_asset(db, project_id, asset_type="location", name="青云", status="canon")
        assert _inspect(db, project_id).issues == []


class TestIssuesPointAtAssets:
    """每条问题都要带资产 id 与操作建议，否则面板只能念一句话。"""

    def test_alias_shadowing_lists_both_assets(self, db: Database, project_id: str) -> None:
        primary = _character(db, project_id, "林烬", ["黑焰公子"])
        duplicate = _character(db, project_id, "黑焰公子")
        report = _inspect(db, project_id)
        assert len(report.issues) == 1
        issue = report.issues[0]
        assert issue.kind == "alias_shadows_primary_name"
        assert issue.kind_label == "同人异名"
        assert (issue.original, issue.normalized) == ("黑焰公子", "林烬")
        assert [ref.asset_id for ref in issue.assets] == [primary, duplicate]
        assert {ref.asset_type_label for ref in issue.assets} == {"角色"}
        assert "别名里去掉「黑焰公子」" in issue.suggestion
        assert "发现 1 处" in report.message

    def test_duplicate_primary_name_lists_every_copy(self, db: Database, project_id: str) -> None:
        first = _character(db, project_id, "陆昭")
        second = _character(db, project_id, "陆昭")
        issue = _inspect(db, project_id).issues[0]
        assert issue.kind == "duplicate_primary_name"
        assert {ref.asset_id for ref in issue.assets} == {first, second}
        assert "共用同一正名" in issue.reason

    def test_ambiguous_alias_lists_every_owner(self, db: Database, project_id: str) -> None:
        a = _character(db, project_id, "林烬", ["阿烬"])
        b = _character(db, project_id, "沈烬", ["阿烬"])
        issue = _inspect(db, project_id).issues[0]
        assert issue.kind == "ambiguous_alias"
        assert issue.original == "阿烬"
        assert {ref.asset_id for ref in issue.assets} == {a, b}

    def test_one_alias_shadowing_two_copies_is_one_issue(self, db: Database, project_id: str) -> None:
        """同一处冲突从两个重复资产各发现一次，合并成一条，资产取并集。"""
        primary = _character(db, project_id, "林烬", ["黑焰公子"])
        copy_a = _character(db, project_id, "黑焰公子")
        copy_b = _character(db, project_id, "黑焰公子")
        issues = _inspect(db, project_id).issues
        shadow = [item for item in issues if item.kind == "alias_shadows_primary_name"]
        assert len(shadow) == 1
        assert shadow[0].assets[0].asset_id == primary
        assert {ref.asset_id for ref in shadow[0].assets} == {primary, copy_a, copy_b}
        # 两个副本同名本身也是一条重名。
        assert any(item.kind == "duplicate_primary_name" for item in issues)

    def test_term_variants_are_checked(self, db: Database, project_id: str) -> None:
        make_asset(db, project_id, asset_type="term", name="灵石",
                   payload={"variants": ["灵晶"]}, status="canon")
        make_asset(db, project_id, asset_type="term", name="灵晶", status="canon")
        issue = _inspect(db, project_id).issues[0]
        assert issue.kind == "alias_shadows_primary_name"
        assert issue.assets[0].asset_type_label == "术语与专有名词"

    def test_user_facing_text_has_no_english_enum(self, db: Database, project_id: str) -> None:
        """文案里曾直接拼 `character 类型下`——用户看不懂，规格 23.1 要求中文。"""
        _character(db, project_id, "林烬", ["黑焰公子", "阿烬"])
        _character(db, project_id, "黑焰公子")
        _character(db, project_id, "陆昭")
        _character(db, project_id, "陆昭")
        _character(db, project_id, "沈烬", ["阿烬"])
        issues = _inspect(db, project_id).issues
        assert {item.kind for item in issues} == {
            "alias_shadows_primary_name", "duplicate_primary_name", "ambiguous_alias",
        }
        for issue in issues:
            for text in (issue.reason, issue.suggestion):
                assert "character" not in text, text

    def test_suggestions_do_not_promise_a_merge_button(self, db: Database, project_id: str) -> None:
        """设定库界面没有合并与删除资产的按钮，建议里不能让用户去找它。"""
        _character(db, project_id, "陆昭")
        _character(db, project_id, "陆昭")
        issue = _inspect(db, project_id).issues[0]
        assert "暂时没有合并或删除资产的按钮" in issue.suggestion


def test_both_outputs_share_one_set_of_rules(db: Database, project_id: str) -> None:
    """面板与 `NamingReport` 契约是同一份判据，报出的写法对完全一致。"""
    _character(db, project_id, "林烬", ["黑焰公子", "阿烬"])
    _character(db, project_id, "黑焰公子")
    _character(db, project_id, "陆昭")
    _character(db, project_id, "陆昭")
    _character(db, project_id, "沈烬", ["阿烬"])
    service = NamingConsistencyService(BibleRepository(db))
    rich = {(item.original, item.normalized) for item in service.inspect_project(project_id).issues}
    legacy = {(fix.original, fix.normalized) for fix in service.check_project(project_id).fixes}
    assert rich == legacy
    # 旧文案写「修好后再继续生成」，但没有任何闸门读这份报告。
    assert "继续生成" not in service.check_project(project_id).summary


# ----------------------------------------------------------------------
# 路由
# ----------------------------------------------------------------------


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


URL = "/api/projects/{}/naming-consistency"


class TestRoute:
    def test_unknown_project_is_404_in_chinese(self, client: TestClient) -> None:
        response = client.get(URL.format("no-such-project"))
        assert response.status_code == 404
        assert "不存在" in response.json()["detail"]

    def test_empty_project(self, client: TestClient) -> None:
        app_db = client.app.state.db
        pid = make_project(app_db, title="空项目")
        body = client.get(URL.format(pid)).json()
        assert body["checked_asset_count"] == 0
        assert body["issues"] == []
        assert "不代表命名没有问题" in body["message"]

    def test_conflict_carries_asset_ids(self, client: TestClient) -> None:
        app_db = client.app.state.db
        pid = make_project(app_db, title="有冲突")
        primary = _character(app_db, pid, "林烬", ["黑焰公子"])
        duplicate = _character(app_db, pid, "黑焰公子")
        body = client.get(URL.format(pid)).json()
        assert body["is_model_generated"] is False
        [issue] = body["issues"]
        assert [ref["asset_id"] for ref in issue["assets"]] == [primary, duplicate]
        assert issue["suggestion"]

    def test_other_projects_do_not_leak(self, client: TestClient) -> None:
        app_db = client.app.state.db
        mine = make_project(app_db, title="甲")
        other = make_project(app_db, title="乙")
        _character(app_db, other, "陆昭")
        _character(app_db, other, "陆昭")
        body = client.get(URL.format(mine)).json()
        assert body["issues"] == [] and body["checked_asset_count"] == 0

    def test_route_requires_token(self, client: TestClient) -> None:
        pid = make_project(client.app.state.db, title="令牌")
        response = client.get(URL.format(pid), headers={TOKEN_HEADER: "wrong"})
        assert response.status_code in (401, 403)
