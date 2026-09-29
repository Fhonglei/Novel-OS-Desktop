"""章节回收站（K-3，迁移 018）。

## 三件最容易做错的事，各有断言

1. **只收未提交章节。** 已提交 = Canon。软删它意味着 `fact_assertions` 里那一章
   提取出的事实**仍然在 Canon 里**，而用户以为那一章已经删了——后续生成会引用
   一个「已删除」章节的事实，而这种矛盾不报错。

2. **FTS5 要往返一致。** 软删只往侧表插一行，`chapters` 表没有任何变化，所以挂在
   chapters 上的三个 FTS 触发器**一个都不会触发**。不显式删索引，已删章节的正文
   仍会被全文检索命中，而检索结果会进生成上下文。反过来恢复时必须重插，否则那一章
   从此搜不到，且用户不会立刻发现。

3. **章节号仍被占用。** `UNIQUE(project_id, chapter_number)` 建在 chapters 上，
   视图管不到。所以「下一个章节号」与建章前的重号预检都必须读基表——否则删掉第 5
   章后新建的一章会拿到 5，撞 UNIQUE 报英文 IntegrityError。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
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
        f"/api/projects/{project_id}/volumes", json={"title": "第一卷"}
    ).json()["volume_id"]


def make_chapter(client: TestClient, volume_id: str, title: str, content: str = "") -> str:
    chapter_id = client.post(
        f"/api/volumes/{volume_id}/chapters", json={"title": title}
    ).json()["chapter_id"]
    if content:
        client.put(f"/api/chapters/{chapter_id}", json={"content": content})
    return chapter_id


class TestOnlyUncommittedGoesToBin:
    def test_uncommitted_chapter_can_be_recycled(
        self, client: TestClient, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id, "写废了的一章")
        response = client.post(f"/api/chapters/{chapter_id}/recycle")
        assert response.status_code == 200
        assert "可以随时恢复" in response.json()["message"]

    def test_committed_chapter_is_refused_with_the_reason(
        self, client: TestClient, volume_id: str
    ) -> None:
        """已提交章节返回 409，并说清为什么以及该走哪条路。

        只说「不允许」没用：用户要知道替代方案是强制删除，
        以及那么做的代价是一并删掉本章产生的事实。
        """
        chapter_id = make_chapter(client, volume_id, "已提交的一章", "正文")
        db = client.app.state.db
        db.execute(
            "UPDATE chapters SET status = 'committed' WHERE chapter_id = ?", (chapter_id,)
        )

        response = client.post(f"/api/chapters/{chapter_id}/recycle")
        assert response.status_code == 409
        detail = response.json()["detail"]
        text = detail if isinstance(detail, str) else detail.get("message", "")
        assert "已提交" in text
        assert "事实" in text, "要说清代价：本章提取的事实仍在生效"
        assert "强制删除" in text, "要给出替代路径"

    def test_recycling_twice_is_refused(
        self, client: TestClient, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id, "一章")
        client.post(f"/api/chapters/{chapter_id}/recycle")
        assert client.post(f"/api/chapters/{chapter_id}/recycle").status_code == 409

    def test_missing_chapter_is_404(self, client: TestClient) -> None:
        assert client.post("/api/chapters/no-such/recycle").status_code == 404


class TestBinHidesFromListsAndCounts:
    def test_recycled_chapter_leaves_the_tree(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        keep = make_chapter(client, volume_id, "留下的")
        drop = make_chapter(client, volume_id, "删掉的")
        client.post(f"/api/chapters/{drop}/recycle")

        listed = client.get(f"/api/volumes/{volume_id}/chapters").json()
        ids = [item["chapter_id"] for item in listed]
        assert keep in ids
        assert drop not in ids

    def test_volume_chapter_count_excludes_the_bin(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        make_chapter(client, volume_id, "留下的", "一二三四五")
        drop = make_chapter(client, volume_id, "删掉的", "六七八九十")
        client.post(f"/api/chapters/{drop}/recycle")

        volumes = client.get(f"/api/projects/{project_id}/volumes").json()
        assert volumes[0]["chapter_count"] == 1

    def test_no_exposed_word_total_can_include_the_bin(self) -> None:
        """字数统计这一条是**结构上**不可能出错，不是「没测」。

        交接说明里写「字数统计只算未删除的章节」。实查之后发现对外暴露的每一个
        字数聚合（`ProjectView.committed_word_count`、卷的
        `committed_word_count`、仪表盘的 `committed_words`）都带
        `status = 'committed'` 过滤，而已提交章节**进不了回收站**
        （软删只收未提交章节）。两个条件叠起来，回收站里的章节不可能被算进任何
        对外字数。

        所以这里不写一条恒真的断言假装测过，而是把这个静态事实钉住：
        将来若有人加一个不带 committed 过滤的字数聚合，这条会红，
        提醒他那个聚合必须读 active_chapters。
        """
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        # 仓储原是单文件 repositories.py，拆成包后扫包内全部子模块；
        # 断言非空，免得包挪走后这条守卫扫空列表恒真通过。
        repository_files = sorted((root / "database" / "repositories").glob("*.py"))
        assert repository_files, "找不到 database/repositories 包，字数聚合守卫无从扫描。"
        for path in (
            *repository_files,
            root / "services" / "dashboard_service.py",
        ):
            text = path.read_text(encoding="utf-8")
            # 找 SUM(word_count) 或 SUM(c.word_count) 所在的那一段子查询。
            for match in re.finditer(r"SUM\((?:c\.)?word_count\)(.{0,220})", text, re.S):
                fragment = match.group(0)
                if "active_chapters" in fragment:
                    continue
                if "status = 'committed'" in fragment:
                    continue
                offenders.append(f"{path.name}: {fragment[:110]!r}")

        assert not offenders, (
            "这些字数聚合既不读 active_chapters 也不限定 committed，"
            "回收站里的章节会被算进去：\n" + "\n".join(offenders)
        )

    def test_last_activity_time_excludes_the_bin(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """「最近改动时间」不带 committed 过滤，所以它真的会漏。

        仪表盘的 `last_chapter_at` 取 `MAX(updated_at)`，不限定状态——
        不读 active_chapters 的话，删掉一章之后首页仍然显示那一章的时间，
        用户会以为自己那天写过东西。
        """
        make_chapter(client, volume_id, "早先的", "甲")
        drop = make_chapter(client, volume_id, "刚删的", "乙")
        db = client.app.state.db
        # 把被删那章的时间推到未来，让它成为 MAX。
        db.execute(
            "UPDATE chapters SET updated_at = '2099-01-01T00:00:00+00:00' "
            "WHERE chapter_id = ?", (drop,),
        )
        client.post(f"/api/chapters/{drop}/recycle")

        row = db.query_one(
            "SELECT MAX(c.updated_at) AS latest FROM active_chapters c WHERE c.project_id = ?",
            (project_id,),
        )
        assert row is not None
        assert not str(row["latest"]).startswith("2099"), (
            "已删章节的时间仍被当成最近改动"
        )

    def test_chapter_count_excludes_the_bin(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        make_chapter(client, volume_id, "甲")
        drop = make_chapter(client, volume_id, "乙")
        client.post(f"/api/chapters/{drop}/recycle")
        body = client.get(f"/api/projects/{project_id}").json()
        assert body["chapter_count"] == 1


class TestFullTextIndexRoundTrip:
    """FTS5 往返。软删删索引、恢复重插，不在查询时过滤。"""

    @staticmethod
    def _fts_hits(client: TestClient, needle: str) -> int:
        return client.app.state.db.query_scalar(
            "SELECT COUNT(*) FROM chapters_fts WHERE chapters_fts MATCH ?", (needle,)
        ) or 0

    def test_recycling_removes_from_index(
        self, client: TestClient, volume_id: str
    ) -> None:
        """不删索引的话，已删章节的正文仍会被检索命中并进生成上下文。

        触发器帮不了：软删只往侧表插一行，chapters 表没变，
        三个 FTS 触发器一个都不会触发。
        """
        chapter_id = make_chapter(client, volume_id, "一章", "姬夜璃推开驿站木门")
        assert self._fts_hits(client, "驿站木门") == 1

        client.post(f"/api/chapters/{chapter_id}/recycle")
        assert self._fts_hits(client, "驿站木门") == 0

    def test_restoring_puts_it_back(self, client: TestClient, volume_id: str) -> None:
        """恢复必须重插索引，否则那一章从此搜不到——而这件事不会立刻被发现。"""
        chapter_id = make_chapter(client, volume_id, "一章", "姬夜璃推开驿站木门")
        client.post(f"/api/chapters/{chapter_id}/recycle")
        client.post(f"/api/chapters/{chapter_id}/restore")
        assert self._fts_hits(client, "驿站木门") == 1

    def test_other_chapters_index_untouched(
        self, client: TestClient, volume_id: str
    ) -> None:
        """删一章不能把别章的索引带走。

        检索词用三个字以上：`chapters_fts` 用的是 trigram 分词
        （迁移 002），两个字的词匹配不到——那是分词器的性质，不是索引缺失。
        """
        make_chapter(client, volume_id, "甲", "北境的风雪")
        drop = make_chapter(client, volume_id, "乙", "南方的春雨")
        client.post(f"/api/chapters/{drop}/recycle")
        assert self._fts_hits(client, "北境的") == 1
        assert self._fts_hits(client, "南方的") == 0


class TestChapterNumberStaysReserved:
    def test_next_number_skips_the_recycled_one(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """回收站里的章节仍占着章节号。

        `UNIQUE(project_id, chapter_number)` 建在 chapters 上，视图管不到它。
        按视图取最大章号的话，删掉第 2 章后新建的一章也会拿到 2——
        插入时撞 UNIQUE，或者插进去之后用户恢复第 2 章时才失败。
        """
        make_chapter(client, volume_id, "第一章")
        second = make_chapter(client, volume_id, "第二章")
        client.post(f"/api/chapters/{second}/recycle")

        created = client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "新的一章"})
        assert created.status_code == 201, created.text
        assert created.json()["chapter_number"] == 3, "章节号不该复用回收站占着的号"

    def test_restore_after_creating_more_still_works(
        self, client: TestClient, volume_id: str
    ) -> None:
        """建了新章之后仍能恢复——号没被抢走。"""
        make_chapter(client, volume_id, "第一章")
        second = make_chapter(client, volume_id, "第二章")
        client.post(f"/api/chapters/{second}/recycle")
        client.post(f"/api/volumes/{volume_id}/chapters", json={"title": "第三章"})

        assert client.post(f"/api/chapters/{second}/restore").status_code == 200
        listed = client.get(f"/api/volumes/{volume_id}/chapters").json()
        assert [item["chapter_number"] for item in listed] == [1, 2, 3]


class TestRecycleBinListing:
    def test_lists_newest_first_with_reason(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        first = make_chapter(client, volume_id, "先删的")
        second = make_chapter(client, volume_id, "后删的")
        client.post(f"/api/chapters/{first}/recycle", json={"reason": "写废了"})
        client.post(f"/api/chapters/{second}/recycle")

        body = client.get(f"/api/projects/{project_id}/recycle-bin").json()
        assert len(body["items"]) == 2
        # 最近删的最可能是误删，排最前。
        assert body["items"][0]["chapter_id"] == second
        assert body["items"][1]["reason"] == "写废了"

    def test_empty_bin_says_so(self, client: TestClient, project_id: str) -> None:
        body = client.get(f"/api/projects/{project_id}/recycle-bin").json()
        assert body["items"] == []
        assert "空的" in body["message"]

    def test_restore_removes_it_from_the_bin(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        chapter_id = make_chapter(client, volume_id, "一章")
        client.post(f"/api/chapters/{chapter_id}/recycle")
        client.post(f"/api/chapters/{chapter_id}/restore")
        assert client.get(f"/api/projects/{project_id}/recycle-bin").json()["items"] == []

    def test_restoring_a_live_chapter_is_refused(
        self, client: TestClient, volume_id: str
    ) -> None:
        """没在回收站里的章节不能「恢复」——那说明调用方状态不对。"""
        chapter_id = make_chapter(client, volume_id, "一章")
        response = client.post(f"/api/chapters/{chapter_id}/restore")
        assert response.status_code == 409

    def test_content_survives_the_round_trip(
        self, client: TestClient, volume_id: str
    ) -> None:
        """软删是可撤销的：正文必须完好回来。"""
        chapter_id = make_chapter(client, volume_id, "一章", "要保住的正文")
        client.post(f"/api/chapters/{chapter_id}/recycle")
        client.post(f"/api/chapters/{chapter_id}/restore")
        assert client.get(f"/api/chapters/{chapter_id}").json()["content"] == "要保住的正文"


class TestArchiveRoundTrip:
    def test_recycled_chapters_do_not_resurrect_after_restore(
        self, client: TestClient, project_id: str, volume_id: str
    ) -> None:
        """归档往返之后回收站状态要保住。

        `chapter_lifecycle` 不导出的话，还原之后被删的章节会**全部复活**
        ——因为「没有 lifecycle 行」就等于「没删过」。
        """
        keep = make_chapter(client, volume_id, "留下的", "甲")
        drop = make_chapter(client, volume_id, "删掉的", "乙")
        client.post(f"/api/chapters/{drop}/recycle", json={"reason": "写废了"})

        exported = client.post(f"/api/projects/{project_id}/export")
        assert exported.status_code == 200, exported.text
        # 导出响应的字段是 `path`，导入请求的字段是 `archive_path`——两边不同名。
        archive_path = exported.json()["path"]

        imported = client.post(
            "/api/projects/import", json={"archive_path": archive_path}
        )
        assert imported.status_code == 200, imported.text
        new_project = imported.json()["project_id"]

        bin_items = client.get(f"/api/projects/{new_project}/recycle-bin").json()["items"]
        assert len(bin_items) == 1, "回收站状态没有跟着归档往返"
        assert bin_items[0]["title"] == "删掉的"
        assert bin_items[0]["reason"] == "写废了"

        # 未删的那一章正常在树里，且只有它算字数。
        assert client.get(f"/api/projects/{new_project}").json()["chapter_count"] == 1
        assert keep  # 原项目的 id 不参与断言，仅表明两章都建过
