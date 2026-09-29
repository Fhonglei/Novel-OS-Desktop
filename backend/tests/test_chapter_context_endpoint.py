"""章节聚合上下文端点测试（`GET /api/chapters/{chapter_id}/context`）。

规格依据：第 18.1 节（左栏资料区、状态线）、第 7.1 节（伏笔到期告警）、
第 19.2 节（启动令牌）、最高原则 17（未确认内容不得污染小说记忆）。

## 这个文件真正要钉住的东西

不是「接口返回 200」，而是**未确认的内容不会被当成既有事实呈现**：

- candidate 事实不算「本章出场」
- candidate 伏笔与 candidate 大纲不返回
- 已回收（paid_off）的伏笔根本不出现
- 已归档的资产不复活
- 拿不到的数据（本章目标字数）返回 null 并说明原因，不拿别的数字冒充

这几条的共同点是**不会立刻报错**。它们在几十章之后才表现为
「这个角色我没让他在第 3 章出现」或「状态线说我写完了但我没写完」，
届时极难追查。所以每一条都有独立断言。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.state_manager import StateManager, new_id, utcnow_iso
from main import create_app, generate_launch_token
from tests.conftest_db import make_asset, make_chapter, make_project, make_volume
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
def db(client: TestClient) -> Database:
    return client.app.state.db


@pytest.fixture
def project_id(db: Database) -> str:
    return make_project(db, title="黑焰纪")


@pytest.fixture
def volume_id(db: Database, project_id: str) -> str:
    return make_volume(db, project_id, number=1, title="第一卷 燃")


@pytest.fixture
def chapter_id(db: Database, project_id: str, volume_id: str) -> str:
    return make_chapter(
        db, project_id, volume_id, number=1, title="祠堂", content="林烬走进祠堂。"
    )


# ============================================================================
# 建数据辅助
# ============================================================================


def add_truth_event(
    db: Database,
    *,
    project_id: str,
    chapter_id: str,
    subject_id: str,
    object_id: str | None = None,
    status: str = "canon",
    event_type: str = "state_change",
    predicate: str = "进入",
) -> str:
    """插一条事实事件。

    **status 默认 'canon' 而不是照抄 schema 默认值。**
    truth_events 的建表默认是 'candidate'（002:32），既有测试里三处播种
    也都硬编码 'candidate'。本文件绝大多数用例要的是「已确认事实」，
    默认值取反能避免一整片用例因为忘了传 status 而查出空结果——
    那种失败长得像 SQL 写错了，会把人引向完全错误的方向。
    """
    event_id = new_id()
    db.execute(
        """
        INSERT INTO truth_events
            (event_id, project_id, chapter_id, event_type, subject_id, object_id,
             predicate, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            project_id,
            chapter_id,
            event_type,
            subject_id,
            object_id,
            predicate,
            status,
            utcnow_iso(),
        ),
    )
    return event_id


def add_outline(
    db: Database,
    *,
    project_id: str,
    level: str = "chapter",
    chapter_id: str | None = None,
    covers_from: int | None = None,
    covers_to: int | None = None,
    content: str = "林烬在祠堂发现祖牌裂痕。",
    status: str = "plan",
) -> str:
    outline_id = new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO outlines
            (outline_id, project_id, level, chapter_id, covers_from, covers_to,
             content, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            outline_id,
            project_id,
            level,
            chapter_id,
            covers_from,
            covers_to,
            content,
            status,
            now,
            now,
        ),
    )
    return outline_id


def archive_asset(db: Database, asset_id: str) -> None:
    """把资产移进回收站。

    列名是 `lifecycle`，取值只有 'rejected' / 'deleted'——没有 'active'
    这个取值（004:44-53）。`changed_by` 与 `changed_at` 都是必填。
    """
    db.execute(
        "INSERT INTO bible_asset_lifecycle "
        "(asset_id, lifecycle, reason, changed_by, changed_at) "
        "VALUES (?, 'rejected', ?, 'user', ?)",
        (asset_id, "测试用归档", utcnow_iso()),
    )


def add_foreshadow(
    db: Database,
    project_id: str,
    *,
    name: str,
    expected: int | None = 3,
    state: str = "planned",
    status: str = "canon",
) -> str:
    """建一条伏笔资产。

    payload 键名必须是 `expected_payoff_chapter`（schemas/bible.py:620）。
    写成 due_chapter / payoff_chapter 之类不会报错，只会让伏笔区永远空。
    """
    payload: dict[str, object] = {"state": state}
    if expected is not None:
        payload["expected_payoff_chapter"] = expected
    return make_asset(
        db,
        project_id,
        asset_type="foreshadow",
        name=name,
        payload=payload,
        status=status,
    )


def fetch_context(client: TestClient, chapter_id: str) -> dict:
    response = client.get(f"/api/chapters/{chapter_id}/context")
    assert response.status_code == 200, response.text
    return response.json()


# ============================================================================
# 令牌
# ============================================================================


class TestRequiresToken:
    def test_missing_token_is_rejected(
        self, token: str, temp_data_dir: Path
    ) -> None:
        """规格 19.2：只读端点同样校验启动令牌。

        用不带令牌头的裸客户端，而不是把头置空——`client` 夹具已经设了头，
        覆盖成空串可能仍被中间件按「带了头」处理，那样这条就是永远通过
        的空壳。
        """
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=token, paths=paths)
        with TestClient(app) as bare_client:
            response = bare_client.get("/api/chapters/x/context")
        assert response.status_code == 401, response.text


# ============================================================================
# identity
# ============================================================================


class TestIdentity:
    def test_identity_carries_volume_and_chapter(
        self, client: TestClient, project_id: str, chapter_id: str
    ) -> None:
        identity = fetch_context(client, chapter_id)["identity"]
        assert identity["chapter_id"] == chapter_id
        assert identity["project_id"] == project_id
        assert identity["chapter_number"] == 1
        assert identity["title"] == "祠堂"
        assert identity["volume_number"] == 1
        assert identity["volume_title"] == "第一卷 燃"
        assert identity["status"] == "planned"

    def test_unset_target_follows_project_default_without_borrowing_it(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """没设过本章目标：target_words 为 null，作品默认单独给出。

        作品默认不能塞进 target_words——两个粒度混成一个数，用户分不清这一章
        是定过了还是在跟随默认。也不再记 unavailable：迁移 027 之后章节级
        目标有了真实数据源，再说「数据库暂无这个字段」就是说假话。
        """
        body = fetch_context(client, chapter_id)
        assert body["identity"]["target_words"] is None
        assert body["identity"]["default_target_words"] == 3000
        assert "identity.target_words" not in [item["block"] for item in body["unavailable"]]

    def test_chapter_target_is_reported_as_its_own(
        self, client: TestClient, db: Database, chapter_id: str
    ) -> None:
        StateManager(db).set_chapter_target_words(chapter_id, 5000)

        identity = fetch_context(client, chapter_id)["identity"]
        assert identity["target_words"] == 5000
        assert identity["default_target_words"] == 3000

    def test_project_level_target_is_not_borrowed(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """项目上有 chapter_target_words=3000，本章目标仍必须是 null。"""
        stored = db.query_scalar(
            "SELECT chapter_target_words FROM projects WHERE project_id = ?",
            (project_id,),
        )
        assert int(stored) == 3000
        assert fetch_context(client, chapter_id)["identity"]["target_words"] is None

    def test_has_draft_false_when_only_content(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """content 有字不等于有草稿：草稿不是事实（最高原则 13）。"""
        assert fetch_context(client, chapter_id)["identity"]["has_draft"] is False

    def test_has_draft_true_after_draft_written(
        self, client: TestClient, db: Database, chapter_id: str
    ) -> None:
        db.execute(
            "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
            ("林烬伸手碰了碰祖牌。", chapter_id),
        )
        assert fetch_context(client, chapter_id)["identity"]["has_draft"] is True

    def test_blank_draft_is_not_a_draft(
        self, client: TestClient, db: Database, chapter_id: str
    ) -> None:
        """全是空白的 draft_content 不算草稿。

        否则一次误触留下的空白会让界面显示「有未保存草稿」，
        用户去找一个不存在的草稿。
        """
        db.execute(
            "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
            ("   \n  ", chapter_id),
        )
        assert fetch_context(client, chapter_id)["identity"]["has_draft"] is False

    def test_unknown_chapter_returns_chinese_404(self, client: TestClient) -> None:
        """规格 23.1：错误要说明发生了什么、可以怎么做。"""
        response = client.get("/api/chapters/does-not-exist/context")
        assert response.status_code == 404, response.text
        detail = response.json()["detail"]
        assert "不存在" in detail
        # 只说「不存在」用户不知道下一步做什么，必须给动作。
        assert "重新选择" in detail

    def test_empty_project_returns_empty_blocks_not_500(
        self, client: TestClient, db: Database
    ) -> None:
        """什么都还没积累的章节要返回空结果，不是 500。

        500 会让前端把「这章还没积累内容」显示成「读取失败」，
        用户去查一个不存在的故障。
        """
        pid = make_project(db, title="空库")
        vid = make_volume(db, pid)
        cid = make_chapter(db, pid, vid, number=1)
        body = fetch_context(client, cid)
        assert body["entities"] == []
        assert body["foreshadows"] == []
        assert body["outlines"] == []
        assert body["redline_count"] == 0
        assert body["previous"] is None
        assert body["next"] is None


# ============================================================================
# 出场实体：从已确认事实反查
# ============================================================================


class TestEntities:
    def test_canon_events_produce_entities_sorted_by_mentions(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        quiet = make_asset(db, project_id, name="沈青", status="canon")
        loud = make_asset(db, project_id, name="林烬", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=quiet
        )
        for _ in range(3):
            add_truth_event(
                db, project_id=project_id, chapter_id=chapter_id, subject_id=loud
            )

        entities = fetch_context(client, chapter_id)["entities"]
        assert [item["name"] for item in entities] == ["林烬", "沈青"]
        assert entities[0]["mentions"] == 3
        assert entities[1]["mentions"] == 1

    def test_candidate_events_do_not_count_as_present(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """**本文件最重要的一条。**

        candidate 事实是从草稿里提取、用户还没确认的。把它算作「本章出场」
        会让用户把提案当既有事实去写后续章节（最高原则 17）。这条错误
        不会立刻报错，几十章后才表现为「这个角色我没让他在第 3 章出现」。
        """
        ghost = make_asset(db, project_id, name="未确认的人", status="canon")
        add_truth_event(
            db,
            project_id=project_id,
            chapter_id=chapter_id,
            subject_id=ghost,
            status="candidate",
        )

        entities = fetch_context(client, chapter_id)["entities"]
        assert "未确认的人" not in [item["name"] for item in entities]
        assert entities == []

    def test_same_asset_mentioned_twice_counts_twice(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """UNION（去重）会让这条变成 1。mentions 降序排序据此才有意义。"""
        hero = make_asset(db, project_id, name="林烬", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=hero
        )
        add_truth_event(
            db,
            project_id=project_id,
            chapter_id=chapter_id,
            subject_id=hero,
            predicate="离开",
        )

        entities = fetch_context(client, chapter_id)["entities"]
        assert len(entities) == 1
        assert entities[0]["mentions"] == 2

    def test_subject_and_object_each_count_once(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        hero = make_asset(db, project_id, name="林烬", status="canon")
        rival = make_asset(db, project_id, name="沈青", status="canon")
        add_truth_event(
            db,
            project_id=project_id,
            chapter_id=chapter_id,
            subject_id=hero,
            object_id=rival,
            event_type="relation_change",
        )

        entities = fetch_context(client, chapter_id)["entities"]
        assert {item["name"]: item["mentions"] for item in entities} == {
            "林烬": 1,
            "沈青": 1,
        }

    def test_null_object_does_not_produce_empty_entity(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        hero = make_asset(db, project_id, name="林烬", status="canon")
        add_truth_event(
            db,
            project_id=project_id,
            chapter_id=chapter_id,
            subject_id=hero,
            object_id=None,
        )

        entities = fetch_context(client, chapter_id)["entities"]
        assert len(entities) == 1
        assert all(item["asset_id"] and item["name"] for item in entities)

    def test_source_is_reported_truthfully(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """用户需要知道这份名单是反查来的，不是谁手工标注的。"""
        hero = make_asset(db, project_id, name="林烬", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=hero
        )
        entities = fetch_context(client, chapter_id)["entities"]
        assert entities[0]["source"] == "truth_event"

    def test_archived_asset_does_not_come_back(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """已归档的资产在 active_bible_assets 里是**缺失的行**。

        断言写「asset_id 不在结果里」而不是「lifecycle 等于某值」：
        视图是 `SELECT a.* ... NOT EXISTS`，本身不含 lifecycle 列，
        按字段断言会测一个不存在的东西。
        """
        kept = make_asset(db, project_id, name="林烬", status="canon")
        removed = make_asset(db, project_id, name="被删掉的人", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=kept
        )
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=removed
        )
        archive_asset(db, removed)

        ids = [item["asset_id"] for item in fetch_context(client, chapter_id)["entities"]]
        assert kept in ids
        assert removed not in ids

    def test_other_chapter_events_do_not_leak(
        self, client: TestClient, db: Database, project_id: str, volume_id: str,
        chapter_id: str,
    ) -> None:
        other = make_chapter(db, project_id, volume_id, number=2, title="山道")
        outsider = make_asset(db, project_id, name="别章的人", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=other, subject_id=outsider
        )

        entities = fetch_context(client, chapter_id)["entities"]
        assert "别章的人" not in [item["name"] for item in entities]


# ============================================================================
# 伏笔
# ============================================================================


class TestForeshadows:
    def test_overdue_foreshadow_is_flagged(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        """预期回收章早于本章且未回收 → overdue。

        基准是**本章章号**，不是「已提交的最大章号」：回看旧章时不该把
        后面所有伏笔都标成过期。
        """
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_foreshadow(db, project_id, name="祖牌裂痕", expected=3)

        items = fetch_context(client, chapter)["foreshadows"]
        assert len(items) == 1
        assert items[0]["due_chapter"] == 3
        assert items[0]["overdue"] is True

    def test_future_foreshadow_is_not_overdue(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_foreshadow(db, project_id, name="师门旧约", expected=8)

        items = fetch_context(client, chapter)["foreshadows"]
        assert items[0]["due_chapter"] == 8
        assert items[0]["overdue"] is False

    def test_foreshadow_without_expected_chapter(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """payload 里没有 expected_payoff_chapter → due_chapter=null 且不过期。

        没写计划回收章节不等于「已经过期」。标成过期会催用户去处理
        一件他还没安排时间的事。
        """
        add_foreshadow(db, project_id, name="来历不明的信", expected=None)

        items = fetch_context(client, chapter_id)["foreshadows"]
        assert len(items) == 1
        assert items[0]["due_chapter"] is None
        assert items[0]["overdue"] is False

    def test_paid_off_foreshadow_is_absent(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        """已回收的伏笔根本不出现（规格 24.3 验收清单第一条）。

        断言写「名字不在结果里」而不是「overdue is False」：后者会在一个
        不存在的条目上通过（`next(...)` 取不到就抛，或默认值恰好为 False），
        两种写法都绿，但只有前者描述了实际该发生的事。
        """
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_foreshadow(db, project_id, name="已经收了的线", expected=2, state="paid_off")
        add_foreshadow(db, project_id, name="还没收的线", expected=2)

        names = [item["name"] for item in fetch_context(client, chapter)["foreshadows"]]
        assert "已经收了的线" not in names
        assert "还没收的线" in names

    def test_abandoned_foreshadow_is_absent(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_foreshadow(db, project_id, name="放弃的线", expected=2, state="abandoned")

        names = [item["name"] for item in fetch_context(client, chapter)["foreshadows"]]
        assert "放弃的线" not in names

    def test_candidate_foreshadow_is_absent(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """未确认的伏笔不该以「本章待回收」的身份催用户（最高原则 17）。"""
        add_foreshadow(
            db, project_id, name="草稿里的线", expected=1, status="candidate"
        )
        add_foreshadow(db, project_id, name="确认过的线", expected=1, status="canon")

        names = [
            item["name"] for item in fetch_context(client, chapter_id)["foreshadows"]
        ]
        assert "草稿里的线" not in names
        assert "确认过的线" in names

    def test_far_future_foreshadow_is_outside_lookahead(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """lookahead=10：再远的提醒是噪音，用户此刻还改不到那里。"""
        add_foreshadow(db, project_id, name="第 40 章的线", expected=40)

        names = [
            item["name"] for item in fetch_context(client, chapter_id)["foreshadows"]
        ]
        assert "第 40 章的线" not in names

    def test_status_field_is_asset_status_not_payoff_state(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """status 承载资产状态（canon / plan），不是回收状态。

        前端 LeftRail 曾按 `status !== 'paid'` 过滤——那个条件恒真，
        因为回收状态在 payload.state 里且取值是 'paid_off'。
        这条断言把两个概念的分工钉住。
        """
        add_foreshadow(db, project_id, name="计划中的线", expected=2, status="plan")
        items = fetch_context(client, chapter_id)["foreshadows"]
        assert items[0]["status"] == "plan"


# ============================================================================
# 大纲
# ============================================================================


class TestOutlines:
    def test_chapter_outline_is_returned(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        add_outline(db, project_id=project_id, level="chapter", chapter_id=chapter_id)
        items = fetch_context(client, chapter_id)["outlines"]
        assert len(items) == 1
        assert items[0]["level"] == "chapter"

    def test_near_term_outline_hits_covered_range(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_outline(
            db,
            project_id=project_id,
            level="near_term",
            covers_from=3,
            covers_to=7,
            content="第 3-7 章：林烬离乡。",
        )
        items = fetch_context(client, chapter)["outlines"]
        assert len(items) == 1
        assert items[0]["level"] == "near_term"

    def test_near_term_outline_misses_outside_range(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        chapter = make_chapter(db, project_id, volume_id, number=9, title="城门")
        add_outline(
            db,
            project_id=project_id,
            level="near_term",
            covers_from=3,
            covers_to=7,
            content="第 3-7 章：林烬离乡。",
        )
        assert fetch_context(client, chapter)["outlines"] == []

    def test_near_term_with_null_range_does_not_match_everything(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """covers_from / covers_to 可空。

        SQL 里 `NULL <= 5` 求值为 NULL（既不真也不假），所以不判空不会
        误命中；但反过来，写成 `COALESCE(covers_from, 0)` 之类就会让一条
        没填区间的近纲挂到每一章上。这条断言锁住「不误命中」。
        """
        add_outline(
            db,
            project_id=project_id,
            level="near_term",
            covers_from=None,
            covers_to=None,
            content="还没定区间的近纲。",
        )
        assert fetch_context(client, chapter_id)["outlines"] == []

    def test_candidate_outline_is_absent(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """未确认的大纲不该以「本章大纲」的身份出现——用户会照着它写。"""
        add_outline(
            db,
            project_id=project_id,
            level="chapter",
            chapter_id=chapter_id,
            content="AI 提的候选纲。",
            status="candidate",
        )
        add_outline(
            db,
            project_id=project_id,
            level="chapter",
            chapter_id=chapter_id,
            content="用户确认过的纲。",
            status="canon",
        )
        items = fetch_context(client, chapter_id)["outlines"]
        assert [item["content"] for item in items] == ["用户确认过的纲。"]

    def test_chapter_outline_sorts_before_near_term(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        """单章纲比近纲具体，用户先看它。"""
        chapter = make_chapter(db, project_id, volume_id, number=5, title="断崖")
        add_outline(
            db,
            project_id=project_id,
            level="near_term",
            covers_from=1,
            covers_to=10,
            content="近纲。",
        )
        add_outline(
            db,
            project_id=project_id,
            level="chapter",
            chapter_id=chapter,
            content="单章纲。",
        )
        items = fetch_context(client, chapter)["outlines"]
        assert [item["level"] for item in items] == ["chapter", "near_term"]

    def test_other_project_outline_does_not_leak(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        other_project = make_project(db, title="另一本书")
        add_outline(
            db,
            project_id=other_project,
            level="near_term",
            covers_from=1,
            covers_to=10,
            content="别的书的近纲。",
        )
        assert fetch_context(client, chapter_id)["outlines"] == []


# ============================================================================
# 红线
# ============================================================================


class TestRedlineCount:
    def test_counts_only_canon(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        """plan 与 candidate 还没生效。

        数进去会让用户以为有 3 条在约束生成，实际只有 1 条。
        """
        make_asset(
            db, project_id, asset_type="redline", name="不得出现现代科技", status="canon"
        )
        make_asset(db, project_id, asset_type="redline", name="计划中的红线", status="plan")
        make_asset(
            db, project_id, asset_type="redline", name="候选红线", status="candidate"
        )
        assert fetch_context(client, chapter_id)["redline_count"] == 1

    def test_archived_redline_is_not_counted(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        kept = make_asset(
            db, project_id, asset_type="redline", name="生效红线", status="canon"
        )
        removed = make_asset(
            db, project_id, asset_type="redline", name="已归档红线", status="canon"
        )
        archive_asset(db, removed)
        assert kept and fetch_context(client, chapter_id)["redline_count"] == 1

    def test_other_project_redline_is_not_counted(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        other = make_project(db, title="另一本书")
        make_asset(db, other, asset_type="redline", name="别书的红线", status="canon")
        assert fetch_context(client, chapter_id)["redline_count"] == 0


# ============================================================================
# 相邻章节
# ============================================================================


class TestNeighbors:
    def test_first_chapter_has_no_previous(
        self, client: TestClient, db: Database, project_id: str, volume_id: str,
        chapter_id: str,
    ) -> None:
        make_chapter(db, project_id, volume_id, number=2, title="山道")
        body = fetch_context(client, chapter_id)
        assert body["previous"] is None
        assert body["next"]["chapter_number"] == 2

    def test_last_chapter_has_no_next(
        self, client: TestClient, db: Database, project_id: str, volume_id: str,
        chapter_id: str,
    ) -> None:
        last = make_chapter(db, project_id, volume_id, number=2, title="山道")
        body = fetch_context(client, last)
        assert body["next"] is None
        assert body["previous"]["chapter_id"] == chapter_id

    def test_neighbors_cross_volume_boundary(
        self, client: TestClient, db: Database, project_id: str, volume_id: str
    ) -> None:
        """跨卷也算相邻：写完一卷最后一章，下一步就是下一卷第一章。

        按 volume_id 分组会让卷末章的「下一章」变成 null，用户以为
        整本书写完了。
        """
        volume_one_last = make_chapter(
            db, project_id, volume_id, number=1, title="卷一末章"
        )
        volume_two = make_volume(db, project_id, number=2, title="第二卷 灰")
        volume_two_first = make_chapter(
            db, project_id, volume_two, number=2, title="卷二首章"
        )

        body = fetch_context(client, volume_one_last)
        assert body["next"]["chapter_id"] == volume_two_first
        assert body["next"]["title"] == "卷二首章"

        back = fetch_context(client, volume_two_first)
        assert back["previous"]["chapter_id"] == volume_one_last

    def test_neighbors_skip_gaps_in_numbering(
        self, client: TestClient, db: Database, project_id: str, volume_id: str,
        chapter_id: str,
    ) -> None:
        """章号不连续时取最近的一个，而不是 number±1 硬算。"""
        far = make_chapter(db, project_id, volume_id, number=7, title="很后面")
        body = fetch_context(client, chapter_id)
        assert body["next"]["chapter_id"] == far

    def test_other_project_chapters_are_not_neighbors(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        other = make_project(db, title="另一本书")
        other_volume = make_volume(db, other)
        make_chapter(db, other, other_volume, number=2, title="别书第二章")
        assert fetch_context(client, chapter_id)["next"] is None


# ============================================================================
# 契约形状
# ============================================================================


class TestResponseShape:
    def test_response_keys_match_frontend_contract(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """字段集与 `frontend/src/features/chapter/chapterContextTypes.ts` 对齐。

        多一个字段前端不会用，少一个前端读到 undefined 并在界面上表现为
        一块空白——两种都不该静默发生，所以这里锁住整个键集。
        """
        body = fetch_context(client, chapter_id)
        assert set(body) == {
            "identity",
            "entities",
            "foreshadows",
            "outlines",
            "redline_count",
            "previous",
            "next",
            "unavailable",
        }
        assert set(body["identity"]) == {
            "chapter_id",
            "project_id",
            "volume_id",
            "volume_number",
            "volume_title",
            "chapter_number",
            "title",
            "status",
            "word_count",
            "target_words",
            "default_target_words",
            "has_draft",
        }

    def test_entity_and_foreshadow_keys(
        self, client: TestClient, db: Database, project_id: str, chapter_id: str
    ) -> None:
        hero = make_asset(db, project_id, name="林烬", status="canon")
        add_truth_event(
            db, project_id=project_id, chapter_id=chapter_id, subject_id=hero
        )
        add_foreshadow(db, project_id, name="祖牌裂痕", expected=2)

        body = fetch_context(client, chapter_id)
        assert set(body["entities"][0]) == {
            "asset_id",
            "asset_type",
            "name",
            "source",
            "mentions",
        }
        assert set(body["foreshadows"][0]) == {
            "asset_id",
            "name",
            "due_chapter",
            "overdue",
            "status",
        }

    def test_get_does_not_shadow_context_packet_post(
        self, client: TestClient, chapter_id: str
    ) -> None:
        """同路径的 POST（组装 ContextPacket）仍然可路由。

        两者语义完全不同，只是路径撞了。这条锁住「GET 没有把 POST 挡掉」——
        真挡掉了会表现为 405，而不是任何一处业务报错。
        """
        response = client.post(f"/api/chapters/{chapter_id}/context", json={})
        assert response.status_code != 405, response.text

    def test_payload_is_json_serialisable_snapshot(
        self, client: TestClient, chapter_id: str
    ) -> None:
        body = fetch_context(client, chapter_id)
        assert json.loads(json.dumps(body)) == body
