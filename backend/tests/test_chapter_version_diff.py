"""章节版本 diff：算法与 API 合同。

对应规格 25.1 不放宽项「所有 AI 修改先显示 diff」、规格 7.5「diff 是确定性
任务，用代码实现不做成 Agent」、规格 24.2「diff 计算」属单元测试层。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from services.text_diff import CHAR_LEVEL_BUDGET, diff_text
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


# ============================================================================
# 算法层
# ============================================================================


def _ops(text_left: str, text_right: str) -> list[str]:
    return [line.op for line in diff_text(text_left, text_right).lines]


def _segments(text_left: str, text_right: str, index: int) -> list[tuple[str, str]]:
    line = diff_text(text_left, text_right).lines[index]
    return [(segment.op, segment.text) for segment in line.segments]


class TestDiffAlgorithm:
    def test_identical_text_is_flagged_identical_not_just_zero_counts(self) -> None:
        """「完全相同」要有独立结论，不能让调用方拿三个计数去做减法。"""
        result = diff_text("第一段\n第二段", "第一段\n第二段")
        assert result.identical is True
        assert _ops("第一段\n第二段", "第一段\n第二段") == ["equal", "equal"]
        assert (result.lines_added, result.lines_removed, result.lines_changed) == (0, 0, 0)

    def test_empty_both_sides_is_identical_with_no_lines(self) -> None:
        result = diff_text("", "")
        assert result.identical is True
        assert result.lines == []

    def test_changed_paragraph_is_narrowed_down_to_the_changed_characters(self) -> None:
        """字符级细分是这一整块功能的目的：要能指到「血红」这两个字。"""
        left = "他抬头看了看天，月亮是白的。"
        right = "他抬头看了看天，月亮是血红的。"
        assert _ops(left, right) == ["replace"]
        segments = _segments(left, right, 0)
        assert ("delete", "白") in segments
        assert ("insert", "血红") in segments
        # 未改动的部分必须仍以 equal 段出现，否则前端只能整段重绘。
        assert segments[0] == ("equal", "他抬头看了看天，月亮是")

    def test_adjacent_same_op_segments_are_merged(self) -> None:
        """相邻同类段要合并，否则前端会渲染出一串紧挨的独立标记。"""
        segments = _segments("abcdef", "axxxef", 0)
        # 只应有一处 delete 与一处 insert，而不是三处相邻的单字符标记。
        assert [segment[0] for segment in segments].count("delete") == 1
        assert [segment[0] for segment in segments].count("insert") == 1

    def test_pure_insert_and_delete_carry_only_one_side_line_number(self) -> None:
        """纯新增没有左行号，纯删除没有右行号。用 0 占位会渲染出第 0 段。"""
        result = diff_text("第一段\n第三段", "第一段\n第二段\n第三段")
        inserted = [line for line in result.lines if line.op == "insert"]
        assert len(inserted) == 1
        assert inserted[0].left_line is None
        assert inserted[0].right_line == 2

        result = diff_text("第一段\n第二段\n第三段", "第一段\n第三段")
        deleted = [line for line in result.lines if line.op == "delete"]
        assert len(deleted) == 1
        assert deleted[0].right_line is None
        assert deleted[0].left_line == 2

    def test_line_numbers_are_one_based_and_match_editor_gutter(self) -> None:
        result = diff_text("甲\n乙\n丙", "甲\n乙\n丙")
        assert [line.left_line for line in result.lines] == [1, 2, 3]
        assert [line.right_line for line in result.lines] == [1, 2, 3]

    def test_wholly_different_paragraphs_are_not_interleaved_char_by_char(self) -> None:
        """两段几无共同字符时整段删+整段插，不拆成交错碎片。"""
        left = "他握着剑站在城墙上，看远处的火光。"
        right = "苏挽把药碗放下，转身推开了窗。"
        segments = _segments(left, right, 0)
        assert segments == [("delete", left), ("insert", right)]

    def test_similar_paragraphs_do_get_char_level_detail(self) -> None:
        """与上一条成对：足够相似时必须走字符级，否则阈值等于永远不生效。"""
        left = "他握着剑站在城墙上，看远处的火光。"
        right = "他握着剑站在城墙上，看远处的血光。"
        segments = _segments(left, right, 0)
        assert len(segments) > 2
        assert ("insert", "血") in segments

    def test_oversized_paragraph_skips_char_level_and_says_so(self) -> None:
        """超预算要显式标记，否则用户会把「整段都变了」当成事实。"""
        left = "甲" * (CHAR_LEVEL_BUDGET // 2 + 10)
        right = "乙" * (CHAR_LEVEL_BUDGET // 2 + 10)
        line = diff_text(left, right).lines[0]
        assert line.op == "replace"
        assert line.char_level_skipped is True

        small = diff_text("甲甲甲", "甲乙甲").lines[0]
        assert small.char_level_skipped is False

    def test_autojunk_is_disabled_so_a_small_change_stays_small(self) -> None:
        """回归锁：difflib 默认的 autojunk 会把两个字的插入报成整段被改。

        样本是对白密集的中文正文——本项目最典型的文本形态。实测
        （270 字，只把一处「你来了」改成「你终于来了」）：

            autojunk=True   → replace 2-270，删 268 字插 270 字
            autojunk=False  → insert 2-4，插 2 字

        把 `services/text_diff.py` 里的 `autojunk=False` 去掉，这条会红。
        """
        left = "「你来了。」他说。" * 30
        right = left.replace("你来了", "你终于来了", 1)
        line = diff_text(left, right).lines[0]
        deleted = sum(len(seg.text) for seg in line.segments if seg.op == "delete")
        inserted = sum(len(seg.text) for seg in line.segments if seg.op == "insert")
        assert inserted == 2, f"被标记新增 {inserted} 字，autojunk 可能又被打开了"
        assert deleted == 0, f"被标记删除 {deleted} 字，autojunk 可能又被打开了"

    def test_blank_lines_are_preserved_not_normalized_away(self) -> None:
        """不做空行规整：展示的差异必须与实际入库的正文一致。"""
        result = diff_text("甲\n\n乙", "甲\n\n乙")
        assert len(result.lines) == 3
        assert result.lines[1].segments[0].text == ""

    def test_char_counts_sum_over_all_lines(self) -> None:
        result = diff_text("甲乙丙\n丁", "甲X丙\n丁戊")
        assert result.chars_deleted == 1      # 乙
        assert result.chars_inserted == 2     # X 与 戊
        assert result.identical is False


# ============================================================================
# API 合同
# ============================================================================


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def chapter(client: TestClient) -> str:
    project = client.post("/api/projects", json={"title": "测试项目"}).json()
    volume = client.post(
        f"/api/projects/{project['project_id']}/volumes", json={"title": "第一卷"}
    ).json()
    return str(
        client.post(
            f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
    )


def _save_content(client: TestClient, chapter_id: str, content: str) -> None:
    response = client.put(f"/api/chapters/{chapter_id}", json={"content": content})
    assert response.status_code == 200


def _versions(client: TestClient, chapter_id: str) -> list[dict]:
    response = client.get(f"/api/chapters/{chapter_id}/versions")
    assert response.status_code == 200
    return list(response.json())


class TestVersionDetailApi:
    def test_version_detail_returns_content_while_list_does_not(
        self, client: TestClient, chapter: str
    ) -> None:
        """列表不带正文（几十条 × 几千字），详情带。"""
        _save_content(client, chapter, "第一版正文")
        listed = _versions(client, chapter)
        assert len(listed) == 1
        assert "content" not in listed[0]

        detail = client.get(
            f"/api/chapters/{chapter}/versions/{listed[0]['version_id']}"
        )
        assert detail.status_code == 200
        body = detail.json()
        assert body["content"] == "第一版正文"
        assert body["chapter_id"] == chapter
        assert body["version_number"] == listed[0]["version_number"]

    def test_version_of_another_chapter_is_404_not_a_silent_wrong_body(
        self, client: TestClient, chapter: str
    ) -> None:
        """版本号在章节内才唯一。跨章取到别人的正文比报错难查得多。"""
        _save_content(client, chapter, "甲章正文")
        other_volume = client.post(
            f"/api/projects/{client.get('/api/projects').json()[0]['project_id']}/volumes",
            json={"title": "第二卷"},
        ).json()
        other = client.post(
            f"/api/volumes/{other_volume['volume_id']}/chapters", json={"title": "第二章"}
        ).json()["chapter_id"]
        _save_content(client, other, "乙章正文")

        foreign_version = _versions(client, other)[0]["version_id"]
        response = client.get(f"/api/chapters/{chapter}/versions/{foreign_version}")
        assert response.status_code == 404
        assert "不属于" in response.json()["detail"]["message"]

    def test_unknown_chapter_is_404(self, client: TestClient) -> None:
        response = client.get("/api/chapters/nope/versions/whatever")
        assert response.status_code == 404


class TestRestoreApi:
    """回滚到历史版本。

    核心不变式：**任何情况下都不能让用户已经写下的内容无从恢复**。
    正常写作时内容全在 draft_content，而草稿不产生版本，所以回滚前必须
    先给当前内容留一条版本快照。
    """

    def _restore(self, client: TestClient, chapter_id: str, version_id: str):
        return client.post(
            f"/api/chapters/{chapter_id}/versions/{version_id}/restore"
        )

    def test_restore_puts_target_content_into_draft(
        self, client: TestClient, chapter: str
    ) -> None:
        _save_content(client, chapter, "第一版正文")
        _save_content(client, chapter, "第二版正文")
        oldest = _versions(client, chapter)[-1]

        response = self._restore(client, chapter, oldest["version_id"])
        assert response.status_code == 200
        body = response.json()
        assert body["content"] == "第一版正文"
        assert body["restored_from_version_number"] == oldest["version_number"]

        # 草稿里是回滚结果，编辑器读的就是它。
        chapter_body = client.get(f"/api/chapters/{chapter}").json()
        assert chapter_body["draft_content"] == "第一版正文"

    def test_restore_never_touches_formal_content(
        self, client: TestClient, chapter: str
    ) -> None:
        """已提交章节的正文是 Canon，回滚不得覆盖它（最高原则 11、12）。"""
        _save_content(client, chapter, "第一版正文")
        _save_content(client, chapter, "第二版正文")
        oldest = _versions(client, chapter)[-1]

        self._restore(client, chapter, oldest["version_id"])
        chapter_body = client.get(f"/api/chapters/{chapter}").json()
        assert chapter_body["content"] == "第二版正文"

    def test_unsaved_draft_is_kept_as_a_version_before_being_overwritten(
        self, client: TestClient, chapter: str
    ) -> None:
        """这是本块最要紧的一条。

        草稿不产生版本。若回滚直接覆盖草稿，用户刚写的几千字会永久消失。
        """
        _save_content(client, chapter, "旧的正文")
        target = _versions(client, chapter)[0]
        assert client.put(
            f"/api/chapters/{chapter}", json={"draft_content": "用户刚写的、还没成为版本的内容"}
        ).status_code == 200

        body = self._restore(client, chapter, target["version_id"]).json()

        snapshot_number = body["snapshot_version_number"]
        assert snapshot_number is not None, "回滚前的草稿没有被留存，用户写的字会丢"
        # 快照能被取回，不只是记了个号。
        snapshot = next(
            item for item in _versions(client, chapter)
            if item["version_number"] == snapshot_number
        )
        detail = client.get(
            f"/api/chapters/{chapter}/versions/{snapshot['version_id']}"
        ).json()
        assert detail["content"] == "用户刚写的、还没成为版本的内容"
        # 文案要说清原来的东西去哪了，否则用户会以为它没了。
        assert str(snapshot_number) in body["message"]

    def test_snapshot_records_why_it_was_made(
        self, client: TestClient, chapter: str
    ) -> None:
        _save_content(client, chapter, "旧的正文")
        target = _versions(client, chapter)[0]
        client.put(f"/api/chapters/{chapter}", json={"draft_content": "写了一半的草稿"})

        self._restore(client, chapter, target["version_id"])
        snapshot = _versions(client, chapter)[0]
        assert snapshot["source"] == "user"
        assert "回滚" in (snapshot["source_detail"] or "")

    def test_consecutive_restores_do_not_pile_up_duplicate_snapshots(
        self, client: TestClient, chapter: str
    ) -> None:
        """第二次回滚时的「当前内容」正是上一次取回的那一版，不该重复留存。"""
        _save_content(client, chapter, "第一版")
        _save_content(client, chapter, "第二版")
        versions = _versions(client, chapter)
        v1, v2 = versions[-1], versions[0]

        self._restore(client, chapter, v1["version_id"])
        count_after_first = len(_versions(client, chapter))

        second = self._restore(client, chapter, v2["version_id"]).json()
        assert second["snapshot_version_number"] is None
        # 说明为什么没留，而不是静默跳过。
        assert "已存为第" in (second["snapshot_skipped_reason"] or "")
        assert len(_versions(client, chapter)) == count_after_first

    def test_restoring_identical_content_is_a_no_op_and_says_so(
        self, client: TestClient, chapter: str
    ) -> None:
        _save_content(client, chapter, "一模一样的内容")
        target = _versions(client, chapter)[0]
        client.put(f"/api/chapters/{chapter}", json={"draft_content": "一模一样的内容"})

        body = self._restore(client, chapter, target["version_id"]).json()
        assert body["snapshot_version_number"] is None
        assert "完全相同" in body["message"]
        # 没有产生任何新版本。
        assert len(_versions(client, chapter)) == 1

    def test_empty_draft_needs_no_snapshot(
        self, client: TestClient, chapter: str
    ) -> None:
        """草稿是空串时无需快照——但前提是别把空串当成「没有草稿」。

        前端读章节用 `draft_content ?? content`，空串保留、只有 null 才回退。
        服务端若用 `or` 判断，用户清空全章后会回退到正文，于是回滚被判成
        「与目标版本完全相同」而什么都不做，可编辑器里明明是空的。
        这条用例就是那个区别：草稿 = ''、正文 = 目标版本内容，两者不相等。
        """
        _save_content(client, chapter, "有内容的一版")
        target = _versions(client, chapter)[0]
        client.put(f"/api/chapters/{chapter}", json={"draft_content": ""})

        body = self._restore(client, chapter, target["version_id"]).json()
        assert body["snapshot_version_number"] is None
        assert "没有内容" in (body["snapshot_skipped_reason"] or "")
        # 真的把内容放回了草稿，而不是走「完全相同」那条什么都不做的分支。
        assert body["content"] == "有内容的一版"
        assert client.get(f"/api/chapters/{chapter}").json()["draft_content"] == "有内容的一版"

    def test_restore_foreign_version_is_404(
        self, client: TestClient, chapter: str
    ) -> None:
        _save_content(client, chapter, "甲章正文")
        project_id = client.get("/api/projects").json()[0]["project_id"]
        other_volume = client.post(
            f"/api/projects/{project_id}/volumes", json={"title": "第二卷"}
        ).json()
        other = client.post(
            f"/api/volumes/{other_volume['volume_id']}/chapters", json={"title": "第二章"}
        ).json()["chapter_id"]
        _save_content(client, other, "乙章正文")

        foreign = _versions(client, other)[0]["version_id"]
        assert self._restore(client, chapter, foreign).status_code == 404

    def test_snapshot_word_count_feeds_today_delta_correctly(
        self, client: TestClient, chapter: str
    ) -> None:
        """快照的字数必须是真实字数。

        驾驶舱用相邻版本的 word_count 差分算今日新增
        （`dashboard_service`），字数写错会让那个数字直接错。
        """
        _save_content(client, chapter, "短")
        target = _versions(client, chapter)[0]
        client.put(f"/api/chapters/{chapter}", json={"draft_content": "一二三四五六七八九十"})

        body = self._restore(client, chapter, target["version_id"]).json()
        snapshot = next(
            item for item in _versions(client, chapter)
            if item["version_number"] == body["snapshot_version_number"]
        )
        assert snapshot["word_count"] == 10


class TestDiffApi:
    def test_diff_between_two_versions(self, client: TestClient, chapter: str) -> None:
        _save_content(client, chapter, "月亮是白的。")
        _save_content(client, chapter, "月亮是血红的。")
        listed = _versions(client, chapter)
        # 列表按版本号倒序，取最新与最旧。
        newest, oldest = listed[0], listed[-1]

        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={
                "left": {"kind": "version", "version_id": oldest["version_id"]},
                "right": {"kind": "version", "version_id": newest["version_id"]},
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["identical"] is False
        assert body["lines_changed"] == 1
        segments = body["lines"][0]["segments"]
        assert {"op": "insert", "text": "血红"} in segments

    def test_diff_draft_against_content(self, client: TestClient, chapter: str) -> None:
        """草稿与正式正文是两个不同概念，必须能分别指定（原则 13）。"""
        _save_content(client, chapter, "正式正文这一句。")
        assert client.put(
            f"/api/chapters/{chapter}", json={"draft_content": "草稿改过这一句。"}
        ).status_code == 200

        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={"left": {"kind": "content"}, "right": {"kind": "draft"}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["identical"] is False
        assert body["left_word_count"] > 0
        assert body["right_word_count"] > 0

    def test_empty_draft_does_not_fall_back_to_content(
        self, client: TestClient, chapter: str
    ) -> None:
        """草稿为空不能回退到正文。

        回退会把「草稿还没写」显示成「草稿与正文完全相同」——后者会让用户
        以为改动已经同步过去了。
        """
        _save_content(client, chapter, "正式正文这一句。")
        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={"left": {"kind": "content"}, "right": {"kind": "draft"}},
        )
        body = response.json()
        assert body["identical"] is False
        assert body["right_word_count"] == 0
        assert body["lines_removed"] == 1

    def test_version_kind_without_version_id_is_422(
        self, client: TestClient, chapter: str
    ) -> None:
        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={"left": {"kind": "version"}, "right": {"kind": "draft"}},
        )
        assert response.status_code == 422

    def test_non_version_kind_with_version_id_is_422(
        self, client: TestClient, chapter: str
    ) -> None:
        """静默忽略多余的 version_id 会让用户以为自己比的是那个版本。"""
        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={
                "left": {"kind": "draft", "version_id": "v1"},
                "right": {"kind": "content"},
            },
        )
        assert response.status_code == 422

    def test_diff_of_identical_sides_reports_identical(
        self, client: TestClient, chapter: str
    ) -> None:
        _save_content(client, chapter, "一模一样的正文。")
        response = client.post(
            f"/api/chapters/{chapter}/versions/diff",
            json={"left": {"kind": "content"}, "right": {"kind": "content"}},
        )
        body = response.json()
        assert body["identical"] is True
        assert body["chars_inserted"] == 0
        assert body["chars_deleted"] == 0

    def test_diff_on_unknown_chapter_is_404(self, client: TestClient) -> None:
        response = client.post(
            "/api/chapters/nope/versions/diff",
            json={"left": {"kind": "content"}, "right": {"kind": "draft"}},
        )
        assert response.status_code == 404
