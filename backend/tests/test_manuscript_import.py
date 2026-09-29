"""导入旧稿（按章节切分）测试（规格 5.3、29.1 第 2 步 c）。

四层：分章器纯函数的边界用例、编码、State Manager 写入（事务、不覆盖、
草稿不是事实）、HTTP 路由。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.repositories import ChapterRepository
from database.state_manager import (
    CanonWriteError,
    ImportedChapterInput,
    ImportedVolumeInput,
    StateManager,
)
from main import create_app, generate_launch_token
from services.manuscript_splitter import (
    MAX_MANUSCRIPT_BYTES,
    ManuscriptFormatError,
    decode_manuscript,
    excerpt,
    fingerprint,
    parse_chinese_number,
    split_manuscript,
)
from tests.conftest_db import make_chapter, make_project, make_test_db, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

BODY = "　　" + "林烬睁开眼，天色已暗。" * 40  # 约 400 字，不触发「过短」


def _kinds(result) -> list[str]:
    return [segment.kind for segment in result.chapters]


def _titles(result) -> list[str]:
    return [segment.title for segment in result.chapters]


def _codes(segment) -> set[str]:
    return {issue.code for issue in segment.issues}


# ============================================================================
# 中文数字
# ============================================================================


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("一", 1), ("十", 10), ("十二", 12), ("二十", 20), ("二十一", 21),
        ("一百", 100), ("一百零三", 103), ("一百一十", 110), ("两百", 200),
        ("一千零一", 1001), ("一万二千三百", 12300), ("一零三", 103), ("〇〇七", 7),
        ("壹佰贰拾", 120), ("12", 12), ("0", 0), ("零", 0),
    ],
)
def test_parse_chinese_number(raw: str, expected: int) -> None:
    assert parse_chinese_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "1百", "一x"])
def test_parse_chinese_number_rejects_garbage(raw: str) -> None:
    assert parse_chinese_number(raw) is None


# ============================================================================
# 章节标题识别
# ============================================================================


class TestHeadingFormats:
    @pytest.mark.parametrize(
        ("heading", "title", "number"),
        [
            ("第十二章 风起", "风起", 12),
            ("第12章 风起", "风起", 12),
            ("第12章", "第12章", 12),
            ("第一百零三章 归来", "归来", 103),
            ("第１２章　风起", "风起", 12),          # 全角数字 + 全角空格
            ("第十二章：风起", "风起", 12),
            ("第十二章风起", "风起", 12),            # 章与标题连写
            ("第 12 章 风起", "风起", 12),
            ("第三回 大闹天宫", "大闹天宫", 3),
            ("Chapter 3: The Fall", "The Fall", 3),
            ("CHAPTER 12", "CHAPTER 12", 12),
            ("Chapter IV", "Chapter IV", 4),
            ("【第十二章 风起】", "风起", 12),       # 成对括号
            ("===第十二章 风起===", "风起", 12),     # 装饰线
            ("  第十二章 风起  ", "风起", 12),       # 前后空白
        ],
    )
    def test_chapter_heading(self, heading: str, title: str, number: int) -> None:
        result = split_manuscript(f"{heading}\n{BODY}\n")
        assert _kinds(result) == ["chapter"]
        assert result.chapters[0].title == title
        assert result.chapters[0].detected_number == number
        assert result.chapters[0].body == BODY

    @pytest.mark.parametrize(
        "line",
        [
            "第三章的时候他就已经知道了结局，这件事谁也没说。",  # 句子
            "第一回合他就输了",                                  # 回合不是章回
            "序列号被他记在心里",                                # 「序」开头的普通词
            "后记得他还说过一句话。",
            "他翻到了第十二章。",
            "第十二章" + "很长的标题" * 12,                      # 超过 50 字
        ],
    )
    def test_body_lines_are_not_headings(self, line: str) -> None:
        result = split_manuscript(f"第一章 开始\n{BODY}\n{line}\n{BODY}\n")
        assert _kinds(result) == ["chapter"]
        assert line.strip() in result.chapters[0].body

    @pytest.mark.parametrize(
        ("heading", "kind"),
        [
            ("序章 血夜", "prologue"), ("楔子", "prologue"), ("楔子 血夜", "prologue"),
            ("引子", "prologue"), ("序", "prologue"), ("序：旧事", "prologue"),
            ("尾声", "epilogue"), ("终章 归途", "epilogue"),
            ("番外一 春日", "extra"), ("番外篇", "extra"), ("番外2：夏夜", "extra"),
            ("外传 少年游", "extra"),
            ("完本感言", "note"), ("作者的话", "note"), ("上架感言", "note"), ("后记", "note"),
        ],
    )
    def test_special_headings(self, heading: str, kind: str) -> None:
        result = split_manuscript(f"第一章 开始\n{BODY}\n{heading}\n{BODY}\n")
        assert _kinds(result) == ["chapter", kind]
        assert result.chapters[1].title == heading

    def test_notes_and_preface_are_excluded_by_default(self) -> None:
        result = split_manuscript(f"书名\n作者：某\n\n第一章 开始\n{BODY}\n作者的话\n求月票\n")
        assert [s.default_included for s in result.chapters] == [False, True, False]
        assert "preface" in _codes(result.chapters[0])
        assert "author_note" in _codes(result.chapters[2])


class TestVolumes:
    def test_volume_headings_group_chapters(self) -> None:
        text = (
            f"第一卷 放逐\n第一章 甲\n{BODY}\n第二章 乙\n{BODY}\n"
            f"第二卷 归来\n第三章 丙\n{BODY}\n"
        )
        result = split_manuscript(text)
        assert [v.title for v in result.volumes] == ["放逐", "归来"]
        assert [s.volume_index for s in result.chapters] == [0, 0, 1]

    @pytest.mark.parametrize("heading", ["第一卷 放逐", "卷一 放逐", "第一部 放逐", "Volume 1 放逐", "Book 1 放逐"])
    def test_volume_formats(self, heading: str) -> None:
        result = split_manuscript(f"{heading}\n第一章 甲\n{BODY}\n")
        assert len(result.volumes) == 1
        assert result.volumes[0].title == "放逐"

    def test_volume_and_chapter_on_one_line(self) -> None:
        result = split_manuscript(f"第一卷 第一章 风起\n{BODY}\n第二章 云涌\n{BODY}\n")
        assert len(result.volumes) == 1
        assert result.volumes[0].title == "第一卷"
        assert _titles(result) == ["风起", "云涌"]
        assert [s.volume_index for s in result.chapters] == [0, 0]

    def test_volume_intro_becomes_excluded_preface(self) -> None:
        result = split_manuscript(f"第一卷 放逐\n卷首语：少年出山。\n第一章 甲\n{BODY}\n")
        assert _kinds(result) == ["preface", "chapter"]
        assert result.chapters[0].volume_index == 0
        assert result.chapters[0].default_included is False

    def test_restart_numbering_per_volume_is_not_a_gap(self) -> None:
        text = (
            f"第一卷 甲\n第1章 a\n{BODY}\n第2章 b\n{BODY}\n"
            f"第二卷 乙\n第1章 c\n{BODY}\n第2章 d\n{BODY}\n"
        )
        result = split_manuscript(text)
        assert all(not _codes(s) & {"number_gap", "number_backward"} for s in result.chapters)
        assert "number_restart" in {issue.code for issue in result.issues}


class TestPrefaceAndNoHeadings:
    def test_leading_text_is_preface(self) -> None:
        result = split_manuscript(f"九天剑主\n简介：少年逆袭。\n\n第一章 开始\n{BODY}\n")
        assert result.chapters[0].kind == "preface"
        assert result.chapters[0].body == "九天剑主\n简介：少年逆袭。"
        assert result.chapters[1].title == "开始"

    def test_blank_leading_text_makes_no_preface(self) -> None:
        result = split_manuscript(f"\n\n　\n第一章 开始\n{BODY}\n")
        assert _kinds(result) == ["chapter"]

    def test_no_headings_becomes_one_chapter_with_warning(self) -> None:
        result = split_manuscript(BODY)
        assert _kinds(result) == ["chapter"]
        assert result.chapters[0].default_included is True
        assert result.heading_style == "none"
        assert "no_headings" in {issue.code for issue in result.issues}

    def test_only_volume_headings_warns(self) -> None:
        result = split_manuscript("第一卷 放逐\n一些卷首文字。\n")
        assert "no_chapters" in {issue.code for issue in result.issues}


class TestNumberingDiagnostics:
    def test_gap(self) -> None:
        result = split_manuscript(f"第1章 a\n{BODY}\n第2章 b\n{BODY}\n第5章 c\n{BODY}\n")
        assert "number_gap" in _codes(result.chapters[2])
        assert "缺了 2 章" in result.chapters[2].issues[0].message

    def test_duplicate(self) -> None:
        result = split_manuscript(f"第1章 a\n{BODY}\n第1章 b\n{BODY}x\n")
        assert "number_duplicate" in _codes(result.chapters[1])

    def test_backward(self) -> None:
        result = split_manuscript(f"第3章 a\n{BODY}\n第2章 b\n{BODY}x\n")
        assert "number_backward" in _codes(result.chapters[1])

    def test_specials_do_not_break_the_sequence(self) -> None:
        result = split_manuscript(f"楔子\n{BODY}\n第1章 a\n{BODY}\n番外一\n{BODY}x\n第2章 b\n{BODY}y\n")
        assert all(not _codes(s) & {"number_gap", "number_duplicate", "number_backward"}
                   for s in result.chapters)

    def test_repeated_heading_line_is_merged(self) -> None:
        result = split_manuscript(f"第一章 风起\n\n第一章 风起\n{BODY}\n第二章 云涌\n{BODY}x\n")
        assert _titles(result) == ["风起", "云涌"]
        assert "repeated_heading" in {issue.code for issue in result.issues}


class TestLengthDiagnostics:
    def test_too_short(self) -> None:
        result = split_manuscript(f"第1章 a\n{BODY}\n第2章 b\n请假一天。\n")
        assert "too_short" in _codes(result.chapters[1])

    def test_empty(self) -> None:
        result = split_manuscript(f"第1章 a\n{BODY}\n第2章 b\n\n第3章 c\n{BODY}x\n")
        assert "empty" in _codes(result.chapters[1])

    def test_too_long(self) -> None:
        huge = "字" * 30_000
        result = split_manuscript(f"第1章 a\n{BODY}\n第2章 b\n{BODY}x\n第3章 c\n{huge}\n")
        assert "too_long" in _codes(result.chapters[2])
        assert "too_long" not in _codes(result.chapters[0])

    def test_duplicate_content(self) -> None:
        result = split_manuscript(f"第1章 a\n{BODY}\n第2章 b\n{BODY}\n")
        assert "duplicate_content" in _codes(result.chapters[1])


class TestBodyPreservation:
    def test_paragraph_indent_and_blank_lines_kept(self) -> None:
        body = "　　第一段。\n\n　　第二段。"
        result = split_manuscript(f"第一章 甲\n\n{body}\n\n\n第二章 乙\n{BODY}\n")
        assert result.chapters[0].body == body

    def test_word_count_uses_the_project_rule(self) -> None:
        result = split_manuscript("第一章 甲\n你好，世界。\n")
        assert result.chapters[0].word_count == 4

    def test_excerpt_takes_first_lines(self) -> None:
        assert excerpt("\n　　一\n\n　　二\n三\n四") == "一\n二\n三"


class TestMarkdown:
    def test_numbered_markdown_headings(self) -> None:
        text = f"# 九天剑主\n\n## 第一章 风起\n{BODY}\n\n### 场景一\n小节\n\n## 第二章 云涌\n{BODY}x\n"
        result = split_manuscript(text, markdown=True)
        assert _titles(result)[1:] == ["风起", "云涌"]
        # 带编号的标题存在时，### 小节是正文。
        assert "### 场景一" in result.chapters[1].body
        assert result.chapters[0].kind == "preface"

    def test_unnumbered_markdown_uses_most_common_level(self) -> None:
        text = f"# 书名\n\n## 开端\n{BODY}\n\n## 发展\n{BODY}x\n\n## 高潮\n{BODY}y\n"
        result = split_manuscript(text, markdown=True)
        assert result.heading_style == "markdown"
        assert [s.title for s in result.chapters if s.kind == "chapter"] == ["开端", "发展", "高潮"]
        assert result.volumes == []

    def test_unnumbered_markdown_volumes(self) -> None:
        text = (
            f"# 上部\n## 开端\n{BODY}\n## 发展\n{BODY}x\n## 转折\n{BODY}y\n"
            f"# 下部\n## 高潮\n{BODY}z\n## 结局\n{BODY}w\n"
        )
        result = split_manuscript(text, markdown=True)
        assert [v.title for v in result.volumes] == ["上部", "下部"]

    def test_txt_with_hash_headings_is_detected(self) -> None:
        result = split_manuscript(f"# 第一章 甲\n{BODY}\n# 第二章 乙\n{BODY}x\n")
        assert _titles(result) == ["甲", "乙"]


class TestFingerprint:
    def test_stable_across_runs(self) -> None:
        text = f"第1章 a\n{BODY}\n第2章 b\n{BODY}x\n"
        assert fingerprint(split_manuscript(text)) == fingerprint(split_manuscript(text))

    def test_changes_with_body(self) -> None:
        a = split_manuscript(f"第1章 a\n{BODY}\n")
        b = split_manuscript(f"第1章 a\n{BODY}改\n")
        assert fingerprint(a) != fingerprint(b)


# ============================================================================
# 编码
# ============================================================================


SAMPLE = f"第一章 风起\n{BODY}\n"


class TestDecoding:
    def test_utf8(self) -> None:
        decoded = decode_manuscript(SAMPLE.encode("utf-8"))
        assert decoded.text == SAMPLE and decoded.encoding == "UTF-8"

    def test_utf8_bom(self) -> None:
        decoded = decode_manuscript(SAMPLE.encode("utf-8-sig"))
        assert decoded.text == SAMPLE
        assert "BOM" in decoded.encoding

    def test_gbk(self) -> None:
        decoded = decode_manuscript(SAMPLE.encode("gbk"))
        assert decoded.text == SAMPLE
        assert "GBK" in decoded.encoding
        assert decoded.notes  # 说明按 GBK 读的

    def test_utf16_with_bom(self) -> None:
        decoded = decode_manuscript(SAMPLE.encode("utf-16"))
        assert decoded.text == SAMPLE

    def test_crlf_normalized(self) -> None:
        decoded = decode_manuscript(SAMPLE.replace("\n", "\r\n").encode("utf-8"))
        assert "\r" not in decoded.text

    def test_undecodable_gives_chinese_reason(self) -> None:
        with pytest.raises(ManuscriptFormatError, match="UTF-8"):
            decode_manuscript(b"\x81\x20\xff\xfe\x80" * 10)

    def test_binary_is_rejected(self) -> None:
        with pytest.raises(ManuscriptFormatError, match="不是纯文本"):
            decode_manuscript(b"PK\x03\x04\x00\x00binary")

    def test_empty(self) -> None:
        with pytest.raises(ManuscriptFormatError, match="空"):
            decode_manuscript(b"")

    def test_whitespace_only(self) -> None:
        with pytest.raises(ManuscriptFormatError, match="空白"):
            decode_manuscript("  \n　\n".encode("utf-8"))

    def test_oversized(self) -> None:
        with pytest.raises(ManuscriptFormatError, match="上限"):
            decode_manuscript(b"a" * (MAX_MANUSCRIPT_BYTES + 1))


# ============================================================================
# State Manager 写入
# ============================================================================


@pytest.fixture
def env(tmp_path: Path):
    db = make_test_db(tmp_path, "manuscript_import.db")
    project_id = make_project(db)
    try:
        yield db, project_id
    finally:
        db.close()


def _group(n: int, **kwargs) -> ImportedVolumeInput:
    return ImportedVolumeInput(
        chapters=[ImportedChapterInput(title=f"旧章{i}", body=f"正文{i}") for i in range(n)],
        **kwargs,
    )


class TestStateManagerImport:
    def test_writes_drafts_not_canon(self, env) -> None:
        db, project_id = env
        written = StateManager(db).import_chapter_drafts(project_id, [_group(2, title="旧稿")])
        rows = db.query_all(
            "SELECT * FROM chapters WHERE project_id = ? ORDER BY chapter_number", (project_id,)
        )
        assert [r["chapter_number"] for r in rows] == [1, 2]
        for row in rows:
            assert row["status"] == "drafting"
            assert row["content"] == ""              # 正文列不动：草稿不是事实
            assert row["draft_content"].startswith("正文")
            assert row["committed_at"] is None
            assert row["word_count"] == 0
        # 不产生版本（否则会被统计成今日新增字数），不排提交后任务。
        assert db.query_scalar("SELECT COUNT(*) FROM chapter_versions") == 0
        assert written.drafted_count == 2 and written.empty_count == 0

    def test_not_in_fulltext_index(self, env) -> None:
        db, project_id = env
        StateManager(db).import_chapter_drafts(
            project_id,
            [ImportedVolumeInput(title="旧稿", chapters=[
                ImportedChapterInput(title="甲", body="独一无二的暗号词语"),
            ])],
        )
        hits = db.query_scalar(
            "SELECT COUNT(*) FROM chapters_fts WHERE chapters_fts MATCH ?", ("独一无二",)
        )
        assert hits == 0

    def test_empty_body_becomes_planned_shell(self, env) -> None:
        db, project_id = env
        StateManager(db).import_chapter_drafts(
            project_id,
            [ImportedVolumeInput(title="旧稿", chapters=[ImportedChapterInput(title="空", body="  ")])],
        )
        row = db.query_one("SELECT status, draft_content FROM chapters WHERE project_id = ?", (project_id,))
        assert row["status"] == "planned" and row["draft_content"] is None

    def test_appends_after_existing_chapters(self, env) -> None:
        db, project_id = env
        volume = make_volume(db, project_id)
        existing = make_chapter(db, project_id, volume, number=1, status="committed")
        db.execute("UPDATE chapters SET content = '旧正文' WHERE chapter_id = ?", (existing,))

        written = StateManager(db).import_chapter_drafts(project_id, [_group(2, volume_id=volume)])
        assert (written.first_chapter_number, written.last_chapter_number) == (2, 3)
        kept = db.query_one("SELECT content, status FROM chapters WHERE chapter_id = ?", (existing,))
        assert kept["content"] == "旧正文" and kept["status"] == "committed"

    def test_numbers_skip_recycled_chapters(self, env) -> None:
        db, project_id = env
        volume = make_volume(db, project_id)
        chapter = make_chapter(db, project_id, volume, number=1, status="planned")
        StateManager(db).soft_delete_chapter(chapter)
        written = StateManager(db).import_chapter_drafts(project_id, [_group(1, volume_id=volume)])
        assert written.first_chapter_number == 2

    def test_refuses_volume_followed_by_chapters(self, env) -> None:
        db, project_id = env
        first = make_volume(db, project_id, number=1, title="甲")
        second = make_volume(db, project_id, number=2, title="乙")
        make_chapter(db, project_id, second, number=1, status="planned")
        with pytest.raises(CanonWriteError, match="乱序"):
            StateManager(db).import_chapter_drafts(project_id, [_group(1, volume_id=first)])

    def test_empty_middle_volume_before_empty_last_is_allowed(self, env) -> None:
        db, project_id = env
        first = make_volume(db, project_id, number=1, title="甲")
        make_volume(db, project_id, number=2, title="乙")
        StateManager(db).import_chapter_drafts(project_id, [_group(1, volume_id=first)])

    def test_new_volumes_come_after_existing(self, env) -> None:
        db, project_id = env
        make_volume(db, project_id, number=1, title="已有")
        written = StateManager(db).import_chapter_drafts(
            project_id, [_group(1, title="新甲"), _group(1, title="新乙")]
        )
        numbers = db.query_all(
            "SELECT volume_number, title FROM volumes WHERE project_id = ? ORDER BY volume_number",
            (project_id,),
        )
        assert [(r["volume_number"], r["title"]) for r in numbers] == [(1, "已有"), (2, "新甲"), (3, "新乙")]
        assert len(written.created_volume_ids) == 2

    def test_failure_rolls_back_everything(self, env, monkeypatch) -> None:
        db, project_id = env
        manager = StateManager(db)
        original = manager.save_chapter_draft
        calls = {"n": 0}

        def flaky(chapter_id: str, text: str) -> None:
            calls["n"] += 1
            if calls["n"] == 3:
                raise CanonWriteError("模拟第 3 章写入失败")
            original(chapter_id, text)

        monkeypatch.setattr(manager, "save_chapter_draft", flaky)
        with pytest.raises(CanonWriteError, match="模拟"):
            manager.import_chapter_drafts(project_id, [_group(3, title="甲"), _group(2, title="乙")])
        assert db.query_scalar("SELECT COUNT(*) FROM chapters WHERE project_id = ?", (project_id,)) == 0
        assert db.query_scalar("SELECT COUNT(*) FROM volumes WHERE project_id = ?", (project_id,)) == 0

    def test_foreign_volume_rejected(self, env) -> None:
        db, project_id = env
        other = make_project(db, title="别的书")
        foreign = make_volume(db, other)
        with pytest.raises(CanonWriteError, match="不属于"):
            StateManager(db).import_chapter_drafts(project_id, [_group(1, volume_id=foreign)])

    def test_existing_volume_only_first(self, env) -> None:
        db, project_id = env
        volume = make_volume(db, project_id)
        with pytest.raises(CanonWriteError):
            StateManager(db).import_chapter_drafts(
                project_id, [_group(1, title="新"), _group(1, volume_id=volume)]
            )

    def test_nothing_to_import(self, env) -> None:
        db, project_id = env
        with pytest.raises(CanonWriteError, match="没有要导入"):
            StateManager(db).import_chapter_drafts(project_id, [ImportedVolumeInput(chapters=[], title="空")])

    def test_imported_draft_counts_as_starting_point(self, env) -> None:
        """冷启动第 2 步 c：导入的草稿就是「已有前几章旧文」。"""
        db, project_id = env
        assert ChapterRepository(db).has_written_chapter(project_id) is False
        StateManager(db).import_chapter_drafts(project_id, [_group(1, title="旧稿")])
        assert ChapterRepository(db).has_written_chapter(project_id) is True


# ============================================================================
# HTTP 路由
# ============================================================================


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(temp_data_dir)))
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def project(client: TestClient) -> str:
    return client.post("/api/projects", json={"title": "黑焰纪"}).json()["project_id"]


MANUSCRIPT = (
    f"黑焰纪\n作者：某\n\n第一卷 放逐\n第一章 风起\n{BODY}\n第二章 云涌\n{BODY}x\n"
    f"作者的话\n求月票\n第二卷 归来\n第三章 重逢\n{BODY}y\n"
)


def _preview(client: TestClient, project: str, data: bytes, name: str = "旧稿.txt"):
    return client.post(
        f"/api/projects/{project}/manuscript-imports/preview",
        files={"file": (name, data, "text/plain")},
    )


def _commit(client: TestClient, project: str, data: bytes, fp: str, name: str = "旧稿.txt", **form):
    return client.post(
        f"/api/projects/{project}/manuscript-imports",
        files={"file": (name, data, "text/plain")},
        data={"fingerprint": fp, **form},
    )


def _default_excluded(preview: dict) -> str:
    return ",".join(str(c["index"]) for c in preview["chapters"] if not c["default_included"])


class TestRoutes:
    def test_preview_writes_nothing(self, client: TestClient, project: str) -> None:
        response = _preview(client, project, MANUSCRIPT.encode("gbk"))
        assert response.status_code == 200, response.text
        body = response.json()
        assert "GBK" in body["encoding"]
        assert [c["kind"] for c in body["chapters"]] == ["preface", "chapter", "chapter", "note", "chapter"]
        assert [v["title"] for v in body["volumes"]] == ["放逐", "归来"]
        assert body["start_chapter_number"] == 1
        assert body["chapters"][1]["excerpt"].startswith("林烬")
        assert "还没有写入" in body["message"]
        volumes = client.get(f"/api/projects/{project}/volumes").json()
        assert volumes == []

    def test_commit_by_volume_headings(self, client: TestClient, project: str) -> None:
        data = MANUSCRIPT.encode("utf-8")
        preview = _preview(client, project, data).json()
        response = _commit(client, project, data, preview["fingerprint"],
                           excluded=_default_excluded(preview))
        assert response.status_code == 201, response.text
        result = response.json()
        assert result["chapter_count"] == 3
        assert result["chapter_status"] == "drafting"
        assert "不是正式正文" in result["message"]
        assert any("导入设定文档" in step for step in result["next_steps"])

        volumes = client.get(f"/api/projects/{project}/volumes").json()
        assert [v["title"] for v in volumes] == ["放逐", "归来"]
        chapters = client.get(f"/api/volumes/{volumes[0]['volume_id']}/chapters").json()
        assert [(c["chapter_number"], c["title"], c["status"], c["has_draft"]) for c in chapters] == [
            (1, "风起", "drafting", True), (2, "云涌", "drafting", True),
        ]
        detail = client.get(f"/api/chapters/{chapters[0]['chapter_id']}").json()
        assert detail["content"] == ""
        # 接口读回的必须就是库里存的原样正文，段首全角缩进不能丢。此前 ChapterView
        # 设了 str_strip_whitespace，这里只能断言 BODY.strip()；那是个缺陷，已修
        # （schemas/prose_text.py、tests/test_prose_whitespace.py）。
        stored = client.app.state.db.query_scalar(
            "SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapters[0]["chapter_id"],)
        )
        assert detail["draft_content"] == stored
        assert detail["draft_content"].startswith("　") or not BODY.startswith("　")

    def test_commit_appends_to_existing_volume(self, client: TestClient, project: str) -> None:
        volume = client.post(f"/api/projects/{project}/volumes", json={"title": "已有"}).json()
        client.post(f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "原第一章"})
        data = MANUSCRIPT.encode("utf-8")
        preview = _preview(client, project, data).json()
        assert preview["start_chapter_number"] == 2
        assert preview["append_targets"][0]["allowed"] is True
        response = _commit(client, project, data, preview["fingerprint"],
                           volume_id=volume["volume_id"], excluded=_default_excluded(preview))
        assert response.status_code == 201, response.text
        chapters = client.get(f"/api/volumes/{volume['volume_id']}/chapters").json()
        assert [c["title"] for c in chapters] == ["原第一章", "风起", "云涌", "重逢"]
        assert [c["chapter_number"] for c in chapters] == [1, 2, 3, 4]
        # 原文的卷标题在追加模式下被忽略，不新建卷。
        assert len(client.get(f"/api/projects/{project}/volumes").json()) == 1

    def test_append_target_blocked_when_later_volume_has_chapters(
        self, client: TestClient, project: str
    ) -> None:
        first = client.post(f"/api/projects/{project}/volumes", json={"title": "甲"}).json()
        second = client.post(f"/api/projects/{project}/volumes", json={"title": "乙"}).json()
        client.post(f"/api/volumes/{second['volume_id']}/chapters", json={"title": "x"})
        data = MANUSCRIPT.encode("utf-8")
        preview = _preview(client, project, data).json()
        targets = {t["volume_id"]: t for t in preview["append_targets"]}
        assert targets[first["volume_id"]]["allowed"] is False
        assert targets[second["volume_id"]]["allowed"] is True
        response = _commit(client, project, data, preview["fingerprint"], volume_id=first["volume_id"])
        assert response.status_code == 409
        assert "乱序" in response.json()["detail"]["message"]

    def test_stale_fingerprint_is_rejected(self, client: TestClient, project: str) -> None:
        preview = _preview(client, project, MANUSCRIPT.encode("utf-8")).json()
        changed = (MANUSCRIPT + "第四章 新\n新内容\n").encode("utf-8")
        response = _commit(client, project, changed, preview["fingerprint"])
        assert response.status_code == 409
        assert "重新预览" in response.json()["detail"]["message"]
        assert client.get(f"/api/projects/{project}/volumes").json() == []

    def test_leading_volume_title_for_chapters_without_volume(
        self, client: TestClient, project: str
    ) -> None:
        data = f"第一章 甲\n{BODY}\n第二章 乙\n{BODY}x\n".encode("utf-8")
        preview = _preview(client, project, data).json()
        response = _commit(client, project, data, preview["fingerprint"], new_volume_title="旧稿卷")
        assert response.status_code == 201, response.text
        volumes = client.get(f"/api/projects/{project}/volumes").json()
        assert [v["title"] for v in volumes] == ["旧稿卷"]

    def test_unsupported_extension(self, client: TestClient, project: str) -> None:
        response = _preview(client, project, b"x", name="a.docx")
        assert response.status_code == 400
        assert "暂不支持" in response.json()["detail"]["message"]

    def test_undecodable_file(self, client: TestClient, project: str) -> None:
        response = _preview(client, project, b"\x81\x20\xff\xfe\x80" * 10)
        assert response.status_code == 400
        assert "UTF-8" in response.json()["detail"]["message"]

    def test_unknown_project(self, client: TestClient) -> None:
        response = _preview(client, "nope", MANUSCRIPT.encode("utf-8"))
        assert response.status_code == 404

    def test_bad_excluded(self, client: TestClient, project: str) -> None:
        data = MANUSCRIPT.encode("utf-8")
        preview = _preview(client, project, data).json()
        assert _commit(client, project, data, preview["fingerprint"], excluded="a").status_code == 400
        assert _commit(client, project, data, preview["fingerprint"], excluded="99").status_code == 400
        everything = ",".join(str(c["index"]) for c in preview["chapters"])
        assert _commit(client, project, data, preview["fingerprint"], excluded=everything).status_code == 400

    def test_markdown_file(self, client: TestClient, project: str) -> None:
        data = f"# 书名\n\n## 开端\n{BODY}\n\n## 发展\n{BODY}x\n".encode("utf-8")
        preview = _preview(client, project, data, name="旧稿.md").json()
        assert preview["heading_style"] == "markdown"
        assert [c["title"] for c in preview["chapters"] if c["kind"] == "chapter"] == ["开端", "发展"]
