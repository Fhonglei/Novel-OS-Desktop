"""项目、卷、章节 API 与创作参数测试。

规格依据：第 26.2 节（接口清单）、第 29.2 节（10 项创作参数）、
第 29.3 节（字数控制）、最高原则 13（草稿不是事实）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.state_manager import StateManager, count_chinese_words
from main import create_app, generate_launch_token
from schemas.project import USER_SETTABLE_CHAPTER_STATUSES
from services.project_service import build_word_count_report
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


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


@pytest.fixture
def project_id(client: TestClient) -> str:
    return client.post("/api/projects", json={"title": "黑焰纪"}).json()["project_id"]


@pytest.fixture
def volume_id(client: TestClient, project_id: str) -> str:
    return client.post(
        f"/api/projects/{project_id}/volumes", json={"title": "第一卷 放逐"}
    ).json()["volume_id"]


def message_of(response) -> str:
    return response.json()["detail"]["message"]


# ============================================================================
# 项目与创作参数（规格 29.2）
# ============================================================================


class TestProjectCrud:
    def test_create_with_defaults(self, client: TestClient) -> None:
        """未提供的创作参数用数据库默认值。"""
        response = client.post("/api/projects", json={"title": "黑焰纪"})
        assert response.status_code == 201
        body = response.json()
        assert body["title"] == "黑焰纪"
        assert body["genre"] == "default"
        assert body["chapter_target_words"] == 3000
        assert body["chapter_word_tolerance"] == 0.20
        assert body["pov_mode"] == "third_limited"
        assert body["hook_required"] is True
        assert body["revision_max_rounds"] == 2
        assert body["candidate_count"] == 1

    def test_create_with_all_ten_params(self, client: TestClient) -> None:
        """规格 29.2 的 10 项创作参数全部可设。"""
        response = client.post(
            "/api/projects",
            json={
                "title": "黑焰纪",
                "genre": "xuanhuan",
                "target_total_words": 1_500_000,
                "chapter_target_words": 2800,
                "chapter_word_tolerance": 0.15,
                "scenes_per_chapter_min": 2,
                "scenes_per_chapter_max": 4,
                "hook_required": True,
                "pov_mode": "third_limited",
                "revision_max_rounds": 3,
                "candidate_count": 3,
                "chapter_token_budget": 120_000,
            },
        )
        assert response.status_code == 201
        body = response.json()
        assert body["target_total_words"] == 1_500_000
        assert body["chapter_target_words"] == 2800
        assert body["chapter_word_tolerance"] == 0.15
        assert body["revision_max_rounds"] == 3
        assert body["chapter_token_budget"] == 120_000

    def test_empty_title_is_rejected(self, client: TestClient) -> None:
        assert client.post("/api/projects", json={"title": "  "}).status_code == 422

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            # 容差是比例，写 20 会被当成 ±2000%，等于没有约束。
            ("chapter_word_tolerance", 20),
            ("chapter_word_tolerance", 0),
            # 单章字数写成总字数是常见的填错单位。
            ("chapter_target_words", 1_000_000),
            ("chapter_target_words", 0),
            # 修订轮数过高会烧掉整章 token 预算（规格 8.3）。
            ("revision_max_rounds", 50),
            ("candidate_count", 0),
            ("candidate_count", 20),
            ("scenes_per_chapter_min", 0),
            ("target_total_words", 10),
        ],
    )
    def test_out_of_range_params_are_rejected(
        self, client: TestClient, field: str, value: object
    ) -> None:
        response = client.post("/api/projects", json={"title": "书", field: value})
        assert response.status_code == 422, f"{field}={value} 应被拒绝"

    def test_scene_range_reversed_is_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/api/projects",
            json={"title": "书", "scenes_per_chapter_min": 5, "scenes_per_chapter_max": 2},
        )
        assert response.status_code == 422

    def test_invalid_pov_mode_is_rejected(self, client: TestClient) -> None:
        response = client.post("/api/projects", json={"title": "书", "pov_mode": "第一人称"})
        assert response.status_code == 422

    def test_unknown_field_is_rejected(self, client: TestClient) -> None:
        """DTO 是 extra="forbid"：拼错参数名要立刻报错，而不是静默忽略。"""
        response = client.post("/api/projects", json={"title": "书", "chapter_words": 3000})
        assert response.status_code == 422

    def test_get_project(self, client: TestClient, project_id: str) -> None:
        response = client.get(f"/api/projects/{project_id}")
        assert response.status_code == 200
        assert response.json()["project_id"] == project_id

    def test_get_missing_project_returns_404(self, client: TestClient) -> None:
        assert client.get("/api/projects/no-such").status_code == 404

    def test_update_params(self, client: TestClient, project_id: str) -> None:
        response = client.put(
            f"/api/projects/{project_id}",
            json={"chapter_target_words": 4000, "genre": "urban"},
        )
        assert response.status_code == 200
        assert response.json()["chapter_target_words"] == 4000
        assert response.json()["genre"] == "urban"

    def test_partial_update_keeps_other_params(
        self, client: TestClient, project_id: str
    ) -> None:
        client.put(f"/api/projects/{project_id}", json={"chapter_target_words": 4000})
        response = client.put(f"/api/projects/{project_id}", json={"genre": "mystery"})
        assert response.json()["chapter_target_words"] == 4000

    def test_optional_targets_distinguish_omission_from_explicit_null(
        self, client: TestClient, project_id: str
    ) -> None:
        """清空必须经过 StateManager 真正落库，省略与其他字段的 null 不应覆盖旧值。"""
        url = f"/api/projects/{project_id}"
        initial = client.put(url, json={
            "target_total_words": 300_000, "chapter_token_budget": 90_000,
            "genre": "custom", "candidate_count": 4,
        })
        assert initial.status_code == 200
        renamed = client.put(url, json={"title": "修改标题"})
        assert renamed.json()["target_total_words"] == 300_000
        assert renamed.json()["chapter_token_budget"] == 90_000

        cleared = client.put(url, json={
            "target_total_words": None, "chapter_token_budget": None,
            "genre": None, "candidate_count": None,
        })
        assert cleared.status_code == 200
        stored = client.get(url).json()
        assert stored["target_total_words"] is None
        assert stored["chapter_token_budget"] is None
        assert stored["genre"] == "custom"
        assert stored["candidate_count"] == 4
        assert stored["title"] == "修改标题"

    def test_cross_field_check_uses_merged_values(
        self, client: TestClient, project_id: str
    ) -> None:
        """只传下限时也要和库里现有的上限比。

        否则「下限不得大于上限」这条规则在单字段更新时形同虚设。
        默认上限是 4，把下限设成 9 必须被拒。
        """
        response = client.put(
            f"/api/projects/{project_id}", json={"scenes_per_chapter_min": 9}
        )
        assert response.status_code == 400
        assert "下限" in message_of(response) and "上限" in message_of(response)

    def test_cross_field_check_passes_when_both_updated(
        self, client: TestClient, project_id: str
    ) -> None:
        response = client.put(
            f"/api/projects/{project_id}",
            json={"scenes_per_chapter_min": 6, "scenes_per_chapter_max": 9},
        )
        assert response.status_code == 200

    def test_list_includes_overview_counts(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"})
        response = client.get("/api/projects")
        assert response.status_code == 200
        entry = next(p for p in response.json() if p["project_id"] == project_id)
        assert entry["volume_count"] == 1
        assert entry["chapter_count"] == 1
        assert entry["committed_chapter_count"] == 0


# ============================================================================
# 卷
# ============================================================================


class TestVolumes:
    def test_volume_number_auto_increments(
        self, client: TestClient, project_id: str
    ) -> None:
        """连续创建多卷时不必让用户自己数到第几卷。"""
        first = client.post(f"/api/projects/{project_id}/volumes", json={"title": "第一卷"})
        second = client.post(f"/api/projects/{project_id}/volumes", json={"title": "第二卷"})
        assert first.json()["volume_number"] == 1
        assert second.json()["volume_number"] == 2

    def test_explicit_volume_number(self, client: TestClient, project_id: str) -> None:
        response = client.post(
            f"/api/projects/{project_id}/volumes",
            json={"title": "第五卷", "volume_number": 5},
        )
        assert response.json()["volume_number"] == 5

    def test_duplicate_volume_number_returns_409(
        self, client: TestClient, project_id: str
    ) -> None:
        client.post(
            f"/api/projects/{project_id}/volumes", json={"title": "甲", "volume_number": 1}
        )
        response = client.post(
            f"/api/projects/{project_id}/volumes", json={"title": "乙", "volume_number": 1}
        )
        assert response.status_code == 409
        assert "已存在" in message_of(response)

    def test_volume_on_missing_project_returns_404(self, client: TestClient) -> None:
        response = client.post("/api/projects/no-such/volumes", json={"title": "卷"})
        assert response.status_code == 404

    def test_update_volume_status(self, client: TestClient, volume_id: str) -> None:
        response = client.put(f"/api/volumes/{volume_id}", json={"status": "writing"})
        assert response.status_code == 200
        assert response.json()["status"] == "writing"

    def test_invalid_volume_status_is_rejected(
        self, client: TestClient, volume_id: str
    ) -> None:
        response = client.put(f"/api/volumes/{volume_id}", json={"status": "写作中"})
        assert response.status_code == 422

    def test_list_volumes_includes_chapter_count(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"})
        response = client.get(f"/api/projects/{project_id}/volumes")
        assert response.json()[0]["chapter_count"] == 1


# ============================================================================
# 章节
# ============================================================================


class TestChapters:
    def test_chapter_number_auto_increments_across_volumes(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """章节号在整个项目内连续唯一，跨卷也不重复。

        网文的章节编号是全书连续的，第二卷的第一章不是「第 1 章」。
        """
        client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"})
        second_volume = client.post(
            f"/api/projects/{project_id}/volumes", json={"title": "第二卷"}
        ).json()["volume_id"]

        response = client.post(
            f"/api/volumes/{second_volume}/chapters", json={"title": "新卷第一章"}
        )
        assert response.json()["chapter_number"] == 2

    def test_duplicate_chapter_number_returns_409(
        self, client: TestClient, volume_id: str
    ) -> None:
        client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "甲", "chapter_number": 1}
        )
        response = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "乙", "chapter_number": 1}
        )
        assert response.status_code == 409
        assert "已存在" in message_of(response)

    def test_new_chapter_has_no_content(
        self, client: TestClient, volume_id: str
    ) -> None:
        """规格最高原则 13：正文只能经草稿、正文写入或提交流程进入。"""
        response = client.post(
            f"/api/volumes/{volume_id}/chapters",
            json={"title": "第一章", "chapter_goal": "林烬被逐出青岚宗"},
        )
        body = response.json()
        assert body["status"] == "planned"
        assert body["word_count"] == 0
        assert body["has_draft"] is False
        assert body["chapter_goal"] == "林烬被逐出青岚宗"

    def test_create_chapter_rejects_content_field(
        self, client: TestClient, volume_id: str
    ) -> None:
        """建章节接口不接受正文——这是防止绕过草稿路径的第一道闸门。"""
        response = client.post(
            f"/api/volumes/{volume_id}/chapters",
            json={"title": "第一章", "content": "直接塞正文"},
        )
        assert response.status_code == 422

    def test_save_content_creates_version(
        self, client: TestClient, volume_id: str
    ) -> None:
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]

        client.put(f"/api/chapters/{chapter_id}", json={"content": "林烬睁开眼。"})
        client.put(f"/api/chapters/{chapter_id}", json={"content": "林烬缓缓睁开眼。"})

        versions = client.get(f"/api/chapters/{chapter_id}/versions").json()
        assert [v["version_number"] for v in versions] == [2, 1]
        assert all(v["source"] == "user" for v in versions)

    def test_title_only_update_creates_no_version(
        self, client: TestClient, volume_id: str
    ) -> None:
        """改个错别字标题不该在版本列表里留一条记录。"""
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]

        client.put(f"/api/chapters/{chapter_id}", json={"title": "第一章 黑焰"})

        assert client.get(f"/api/chapters/{chapter_id}/versions").json() == []

    def test_draft_does_not_create_version(
        self, client: TestClient, volume_id: str
    ) -> None:
        """规格最高原则 13：草稿不是事实，不产生正式版本。"""
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]

        response = client.put(
            f"/api/chapters/{chapter_id}", json={"draft_content": "草稿内容"}
        )
        assert response.status_code == 200
        assert response.json()["has_draft"] is True
        assert response.json()["word_count"] == 0
        assert client.get(f"/api/chapters/{chapter_id}/versions").json() == []

    def test_draft_is_not_searchable(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """草稿不进检索结果，避免误导（规格最高原则 13）。"""
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        client.put(
            f"/api/chapters/{chapter_id}", json={"draft_content": "草稿里出现了独一无二的词"}
        )

        response = client.post(
            "/api/search", json={"query": "独一无二的词", "project_id": project_id}
        )
        assert response.json() == []

    def test_status_committed_is_rejected(
        self, client: TestClient, volume_id: str
    ) -> None:
        """提交必须走 Canon 变更确认流程（规格 8.1 第 16 步）。"""
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]

        response = client.put(f"/api/chapters/{chapter_id}", json={"status": "committed"})
        assert response.status_code == 422

    @pytest.mark.parametrize(
        "status", ["planned", "drafting", "reviewing", "revising", "awaiting_confirm"]
    )
    def test_user_settable_statuses_are_accepted(
        self, client: TestClient, volume_id: str, status: str
    ) -> None:
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        response = client.put(f"/api/chapters/{chapter_id}", json={"status": status})
        assert response.status_code == 200
        assert response.json()["status"] == status

    def test_chapter_on_missing_volume_returns_404(self, client: TestClient) -> None:
        response = client.post("/api/volumes/no-such/chapters", json={"title": "章"})
        assert response.status_code == 404

    def test_list_chapters_omits_content(
        self, client: TestClient, volume_id: str
    ) -> None:
        """几百章 × 几千字会让响应体到几 MB。"""
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        client.put(f"/api/chapters/{chapter_id}", json={"content": "正文内容"})

        listed = client.get(f"/api/volumes/{volume_id}/chapters").json()
        assert listed[0]["content"] is None
        assert listed[0]["word_count"] == 4

        detail = client.get(f"/api/chapters/{chapter_id}").json()
        assert detail["content"] == "正文内容"

    def test_delete_planned_chapter(self, client: TestClient, volume_id: str) -> None:
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]

        assert client.delete(f"/api/chapters/{chapter_id}").status_code == 200
        assert client.get(f"/api/chapters/{chapter_id}").status_code == 404

    def test_delete_committed_chapter_requires_force(
        self, client: TestClient, volume_id: str
    ) -> None:
        """已提交章节的正文是 Canon，删除会连带删掉本章产生的事实。

        规格 30.5：涉及删除数据、重写正文、修改 Canon 都要先确认。
        """
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        # 直接经 State Manager 提交，模拟走完 Canon 确认流程后的状态。
        StateManager(client.app.state.db).commit_chapter(
            chapter_id, content="已确认的正文内容。", confirmed_by="user"
        )

        blocked = client.delete(f"/api/chapters/{chapter_id}")
        assert blocked.status_code == 409
        assert "不可撤销" in message_of(blocked)
        assert client.get(f"/api/chapters/{chapter_id}").status_code == 200

        forced = client.delete(f"/api/chapters/{chapter_id}", params={"force": True})
        assert forced.status_code == 200
        assert client.get(f"/api/chapters/{chapter_id}").status_code == 404


# ============================================================================
# 字数控制（规格 29.3）
# ============================================================================


class TestWordCount:
    def test_report_included_in_chapter_detail(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        client.put(f"/api/projects/{project_id}", json={"chapter_target_words": 1000})
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        client.put(f"/api/chapters/{chapter_id}", json={"content": "字" * 1000})

        report = client.get(f"/api/chapters/{chapter_id}").json()["word_count_report"]
        assert report["verdict"] == "ok"
        assert report["within_tolerance"] is True
        assert report["min_acceptable"] == 800
        assert report["max_acceptable"] == 1200

    def test_no_report_for_empty_chapter(
        self, client: TestClient, volume_id: str
    ) -> None:
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
        assert client.get(f"/api/chapters/{chapter_id}").json()["word_count_report"] is None

    @pytest.mark.parametrize(
        ("words", "expected"),
        [
            (3000, "ok"),
            (2500, "ok"),          # 容差 ±20%，下限 2400
            (2600, "ok"),
            (2000, "too_short"),   # 低于下限但超过目标一半
            (4000, "too_long"),
            (1400, "severely_short"),  # 低于目标 50%
        ],
    )
    def test_verdict_thresholds(self, words: int, expected: str) -> None:
        """规格 29.3 的三档判定。

        `severely_short` 对应规格里的 blocker（写手没写完），
        `too_short` / `too_long` 对应 minor Finding。
        Finding 本身属审校流程（Phase 8），这里只判定。
        """
        report = build_word_count_report(
            word_count=words, target_words=3000, tolerance=0.20
        )
        assert report.verdict == expected

    def test_report_message_is_chinese_and_actionable(self) -> None:
        report = build_word_count_report(
            word_count=1000, target_words=3000, tolerance=0.20
        )
        assert "不到目标" in report.message
        assert "没写完" in report.message

    def test_punctuation_excluded_from_count(self) -> None:
        """规格 29.3：中文字数按字符数计，排除空白与常见标点。"""
        # 「林烬睁开眼」5 字，逗号与句号不计。
        assert count_chinese_words("林烬，睁开眼。") == 5
        # 空格与换行不计，仍是 5 字。
        assert count_chinese_words("林 烬\n睁开眼") == 5
        # 全角引号不计。
        assert count_chinese_words("“黑焰”") == 2
        # 全角空格也要排除。
        assert count_chinese_words("黑　焰") == 2


# ============================================================================
# 全文检索（规格 26.2）
# ============================================================================


class TestSearch:
    @pytest.fixture
    def seeded(self, client: TestClient, project_id: str, volume_id: str) -> str:
        chapter_id = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章 黑焰"}
        ).json()["chapter_id"]
        client.put(
            f"/api/chapters/{chapter_id}",
            json={"content": "林烬睁开眼，左眼的黑焰印记正在发烫。青岚宗的钟声响了三次。"},
        )
        return chapter_id

    def test_two_char_query_uses_like(
        self, client: TestClient, project_id: str, seeded: str
    ) -> None:
        """trigram 索引 3 字符片段，2 字查询必须走 LIKE。

        中文人名大量是 2 字（林烬、苏挽），这不是可忽略的边界情况
        —— Phase 1 的实测发现，见 `database/search.py`。
        """
        response = client.post(
            "/api/search", json={"query": "林烬", "project_id": project_id}
        )
        assert response.status_code == 200
        hits = response.json()
        assert len(hits) == 1
        assert hits[0]["strategy"] == "like"
        assert hits[0]["rank"] is None

    def test_longer_query_uses_match(
        self, client: TestClient, project_id: str, seeded: str
    ) -> None:
        response = client.post(
            "/api/search", json={"query": "黑焰印记", "project_id": project_id}
        )
        hits = response.json()
        assert len(hits) == 1
        assert hits[0]["strategy"] == "match"
        assert hits[0]["rank"] is not None

    def test_no_match_returns_empty(
        self, client: TestClient, project_id: str, seeded: str
    ) -> None:
        response = client.post(
            "/api/search", json={"query": "完全不存在的内容", "project_id": project_id}
        )
        assert response.json() == []

    def test_fts_syntax_characters_do_not_crash(
        self, client: TestClient, project_id: str, seeded: str
    ) -> None:
        """用户搜带 FTS5 语法字符的内容不该撞语法错。"""
        for query in ['NEAR(林烬 苏挽)', '"引号"', "50%", "a_b", "^开头"]:
            response = client.post(
                "/api/search", json={"query": query, "project_id": project_id}
            )
            assert response.status_code == 200, query

    def test_empty_query_is_rejected(self, client: TestClient) -> None:
        assert client.post("/api/search", json={"query": ""}).status_code == 422

    def test_limit_is_capped(self, client: TestClient) -> None:
        response = client.post("/api/search", json={"query": "林烬", "limit": 10_000})
        assert response.status_code == 422


# ============================================================================
# 两处状态清单必须一致
# ============================================================================


class TestStatusListsStayInSync:
    def test_user_settable_statuses_match_state_manager(self) -> None:
        """schemas 与 State Manager 的清单必须一致。

        只改一边会让「DTO 放过了但数据层拒绝」或反之，
        两种都表现为难以理解的错误。
        """
        assert {s.value for s in USER_SETTABLE_CHAPTER_STATUSES} == set(
            StateManager.CHAPTER_USER_SETTABLE_STATUSES
        )

    def test_committed_is_not_user_settable(self) -> None:
        assert "committed" not in StateManager.CHAPTER_USER_SETTABLE_STATUSES

    def test_project_updatable_fields_match_dto(self) -> None:
        """State Manager 的白名单必须覆盖 DTO 能提交的所有字段。

        DTO 里有但白名单里没有的字段会在写入时被拒，
        表现为「我明明填了但没生效」。
        """
        from schemas.project import ProjectUpdateRequest

        dto_fields = set(ProjectUpdateRequest.model_fields)
        whitelist = set(StateManager.PROJECT_UPDATABLE_FIELDS)
        assert dto_fields <= whitelist, (
            f"DTO 有这些字段但 State Manager 白名单里没有：{sorted(dto_fields - whitelist)}"
        )


# ============================================================================
# 章节保存的乐观锁（expected_updated_at）
#
# 防的是浏览器模式的互踩：两个标签页开同一章、修订确认或 AI 生成改了草稿，
# 「最后写入赢」会静默吃掉正文。正文丢失是这个软件里最不可原谅的事故。
# ============================================================================


class TestChapterOptimisticLock:
    @pytest.fixture
    def chapter(self, client: TestClient, volume_id: str) -> dict:
        created = client.post(
            f"/api/volumes/{volume_id}/chapters", json={"title": "第一章"}
        ).json()
        # 用详情接口的返回做 base：前端拿到的就是这一份序列化结果，
        # 测试必须与真实调用方同源，否则测的是另一条编码路径。
        return client.get(f"/api/chapters/{created['chapter_id']}").json()

    def test_save_with_current_base_succeeds_and_advances(
        self, client: TestClient, chapter: dict
    ) -> None:
        """带着最新 base 保存：放行，且返回体里能拿到新的 base 供下次用。"""
        response = client.put(
            f"/api/chapters/{chapter['chapter_id']}",
            json={
                "draft_content": "林烬睁开眼。",
                "expected_updated_at": chapter["updated_at"],
            },
        )
        assert response.status_code == 200
        assert response.json()["draft_content"] == "林烬睁开眼。"

    def test_stale_base_is_rejected_with_409_and_writes_nothing(
        self, client: TestClient, chapter: dict
    ) -> None:
        """拿旧 base 保存（另一个标签页的典型时序）：409，且一个字都没写进去。"""
        chapter_id = chapter["chapter_id"]
        stale_base = chapter["updated_at"]

        # 标签页 A 先保存成功，updated_at 前进。
        first = client.put(
            f"/api/chapters/{chapter_id}",
            json={"draft_content": "标签页 A 写的新内容。", "expected_updated_at": stale_base},
        )
        assert first.status_code == 200

        # 标签页 B 还拿着旧 base，试图用旧正文覆盖。
        second = client.put(
            f"/api/chapters/{chapter_id}",
            json={"draft_content": "标签页 B 的旧内容。", "expected_updated_at": stale_base},
        )
        assert second.status_code == 409
        assert second.json()["detail"]["error"] == "chapter_conflict"
        # 规格 23.1：说明发生了什么、可以怎么做。
        assert "被改动" in message_of(second)
        assert "重新载入" in message_of(second)

        # 拒绝必须是真拒绝：A 的内容原封不动。
        current = client.get(f"/api/chapters/{chapter_id}").json()
        assert current["draft_content"] == "标签页 A 写的新内容。"

    def test_conflict_rejects_every_field_not_just_draft(
        self, client: TestClient, chapter: dict
    ) -> None:
        """冲突时标题等元数据也不能写：写一半会造出两边各占一半的科学怪人。"""
        chapter_id = chapter["chapter_id"]
        stale_base = chapter["updated_at"]
        client.put(
            f"/api/chapters/{chapter_id}",
            json={"draft_content": "先行保存。", "expected_updated_at": stale_base},
        )

        response = client.put(
            f"/api/chapters/{chapter_id}",
            json={"title": "被拒的新标题", "expected_updated_at": stale_base},
        )
        assert response.status_code == 409
        assert client.get(f"/api/chapters/{chapter_id}").json()["title"] == "第一章"

    def test_omitting_base_keeps_last_write_wins(
        self, client: TestClient, chapter: dict
    ) -> None:
        """不带 base 维持旧行为：老调用方（标题保存、脚本）不因此坏掉。"""
        chapter_id = chapter["chapter_id"]
        client.put(f"/api/chapters/{chapter_id}", json={"draft_content": "第一次。"})
        response = client.put(
            f"/api/chapters/{chapter_id}", json={"draft_content": "第二次。"}
        )
        assert response.status_code == 200
        assert response.json()["draft_content"] == "第二次。"

    def test_returned_base_chains_into_next_save(
        self, client: TestClient, chapter: dict
    ) -> None:
        """自动保存的实际用法：每次成功保存后用返回的 updated_at 当下一次的 base。"""
        chapter_id = chapter["chapter_id"]
        base = chapter["updated_at"]
        for index in range(3):
            response = client.put(
                f"/api/chapters/{chapter_id}",
                json={"draft_content": f"第 {index} 稿。", "expected_updated_at": base},
            )
            assert response.status_code == 200, response.json()
            base = response.json()["updated_at"]

    def test_concurrent_saves_with_same_base_only_one_wins(
        self, client: TestClient, chapter: dict, monkeypatch
    ) -> None:
        """两个标签页带同一个 base 同时保存：恰好一个成功，另一个 409。

        比对曾在事务外：第一个请求过了比对、还没写完时，第二个请求也能过比对，
        然后后写者静默覆盖前写者。这里让第一个请求在写入中途停住，
        把那个窗口撑开——修好之前第二个请求会在窗口里通过比对，得到 200。
        """
        import threading
        import time

        chapter_id = chapter["chapter_id"]
        base = chapter["updated_at"]
        original = StateManager.save_chapter_draft
        entered = threading.Event()

        def slow_save(self, cid: str, content: str) -> None:
            if content == "甲页。":
                entered.set()
                time.sleep(0.3)
            original(self, cid, content)

        monkeypatch.setattr(StateManager, "save_chapter_draft", slow_save)
        results: dict[str, int] = {}

        def save(text: str) -> None:
            response = client.put(
                f"/api/chapters/{chapter_id}",
                json={"draft_content": text, "expected_updated_at": base},
            )
            results[text] = response.status_code

        first = threading.Thread(target=save, args=("甲页。",))
        first.start()
        assert entered.wait(5)
        second = threading.Thread(target=save, args=("乙页。",))
        second.start()
        first.join(10)
        second.join(10)

        assert results == {"甲页。": 200, "乙页。": 409}
        assert client.get(f"/api/chapters/{chapter_id}").json()["draft_content"] == "甲页。"

    def test_failure_midway_writes_no_field(
        self, client: TestClient, chapter: dict, monkeypatch
    ) -> None:
        """标题与正文一起保存，正文那一步失败：标题也不能留下（一个字段都不写）。"""
        chapter_id = chapter["chapter_id"]

        def broken(self, cid: str, content: str) -> None:
            raise RuntimeError("模拟写入中途失败")

        monkeypatch.setattr(StateManager, "save_chapter_draft", broken)
        with pytest.raises(RuntimeError):
            client.put(
                f"/api/chapters/{chapter_id}",
                json={"title": "改过的标题", "draft_content": "新正文。"},
            )
        assert client.get(f"/api/chapters/{chapter_id}").json()["title"] == chapter["title"]
