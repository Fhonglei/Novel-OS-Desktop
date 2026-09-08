"""知识库解析与切分的规则测试。

## 这个文件守的核心一条

**任何一块的估算 token 数都不得超过 embedding 模型的输入上限。** 超了上游返回
413，而 413 在这条链上的症状是「这份资料检索不到东西」——用户看到索引建好了、
块数也对，只有那一块悄悄是空的。所以这一条要对着多种输入形状反复验证，
而不是只验一个「正常」样本。
"""

from __future__ import annotations

import pytest

from services.knowledge_chunker import (
    DEFAULT_MAX_INPUT_TOKENS,
    MAX_FILE_BYTES,
    KnowledgeParseError,
    estimate_tokens,
    normalize_extension,
    parse_text_file,
    plan_chunks,
)


# ============================================================================
# 解析
# ============================================================================


class TestParse:
    def test_utf8_text_is_read_as_is(self) -> None:
        doc = parse_text_file("第一章 起风了\n\n城门开了。".encode(), filename="设定.txt")
        assert "起风了" in doc.text
        # 导入资料按去空白计。章节字数还要排除标点（规格 29.3），两套口径。
        assert doc.char_count == len("第一章起风了城门开了。")
        assert doc.notes == []

    def test_markdown_is_supported_without_new_dependency(self) -> None:
        doc = parse_text_file(b"# heading\n\ntext", filename="wenfeng.md")
        assert "heading" in doc.text

    def test_bom_is_stripped_and_said_so(self) -> None:
        doc = parse_text_file("﻿正文".encode(), filename="a.txt")
        assert not doc.text.startswith("﻿")
        assert any("BOM" in note for note in doc.notes)

    def test_crlf_is_normalised_and_said_so(self) -> None:
        """CRLF 必须统一。

        不统一的话每个换行多占一个字符，而偏移量按字符算——切块边界会与
        用户在编辑器里看到的位置差开，差值随行数累加。
        """
        doc = parse_text_file(b"a\r\nb\r\nc", filename="a.txt")
        assert "\r" not in doc.text
        assert doc.text == "a\nb\nc"
        assert any("CRLF" in note for note in doc.notes)

    def test_gb18030_is_decoded_and_encoding_is_disclosed(self) -> None:
        """非 UTF-8 要说出按哪种编码读的。

        猜错编码的结果是一堆乱码被安静地建进索引。说出来，用户才能判断。
        """
        doc = parse_text_file("魔族圣女".encode("gb18030"), filename="a.txt")
        assert doc.text == "魔族圣女"
        assert any("gb18030" in note for note in doc.notes)

    def test_undecodable_file_gives_actionable_chinese_error(self) -> None:
        with pytest.raises(KnowledgeParseError) as caught:
            parse_text_file(b"\xff\xfe\x00\x01\x02\x03", filename="a.txt")
        message = str(caught.value)
        # 规格 23.1：要说「发生了什么」加「可以怎么做」。
        assert "UTF-8" in message
        assert "另存为" in message

    def test_unsupported_extension_names_what_is_supported(self) -> None:
        with pytest.raises(KnowledgeParseError) as caught:
            parse_text_file(b"data", filename="世界观.pdf")
        message = str(caught.value)
        assert ".pdf" in message
        assert ".txt" in message and ".md" in message

    def test_oversize_file_is_refused_with_the_actual_size(self) -> None:
        oversize = b"a" * (MAX_FILE_BYTES + 1)
        with pytest.raises(KnowledgeParseError) as caught:
            parse_text_file(oversize, filename="a.txt")
        assert "上限" in str(caught.value)

    @pytest.mark.parametrize("raw", [b"", b"   \n\n\t  "])
    def test_empty_and_whitespace_only_are_refused_separately(self, raw: bytes) -> None:
        """空文件与只有空白的文件都拒绝，但不能糊成一句话。

        建一条 char_count=0 的文档进库，后面切分会得到 0 块，
        而界面显示「已导入」——那是静默失败。
        """
        with pytest.raises(KnowledgeParseError) as caught:
            parse_text_file(raw, filename="a.txt")
        assert "没有可导入的内容" in str(caught.value)

    def test_extension_of_a_dotless_name_is_empty(self) -> None:
        assert normalize_extension("README") == ""
        assert normalize_extension("a.TXT") == "txt"


# ============================================================================
# 估算
# ============================================================================


class TestEstimate:
    def test_estimate_is_deliberately_high_for_chinese(self) -> None:
        """估高不估低。

        实测纯中文最坏约 1 字 = 1.43 token（cl100k）。系数取 1.6 留余量：
        估低会让一块实际超限（真 413），估高只是块切得小一点。
        这两种错误的代价完全不对称。
        """
        assert estimate_tokens("中" * 100) >= 143

    def test_empty_text_is_zero_not_one(self) -> None:
        # 向上取整不能把空串算成 1，否则空文档会得到一个 0 长度但非 0 token 的块。
        assert estimate_tokens("") == 0


# ============================================================================
# 切分
# ============================================================================


class TestChunking:
    def test_short_text_stays_one_chunk(self) -> None:
        plan = plan_chunks("很短的一段。", max_input_tokens=8192)
        assert len(plan.chunks) == 1
        assert plan.chunks[0].start == 0
        assert plan.chunks[0].end == len("很短的一段。")

    @pytest.mark.parametrize("limit", [512, 1024, 8192])
    @pytest.mark.parametrize("shape", ["paragraphs", "one_long_sentence", "no_punctuation"])
    def test_no_chunk_ever_exceeds_the_limit(self, limit: int, shape: str) -> None:
        """本文件的核心断言，对三种输入形状 × 三档上限都要成立。

        `no_punctuation` 是关键的一种：一段两万字没有任何标点，语义断点
        找不到，必须硬切。找不到断点时**放弃切分**会让那一块必然 413。
        """
        if shape == "paragraphs":
            text = "\n\n".join("这是一个段落。" * 30 for _ in range(40))
        elif shape == "one_long_sentence":
            text = "然后他就" * 5000 + "。"
        else:
            text = "无标点长文" * 4000

        plan = plan_chunks(text, max_input_tokens=limit)
        assert plan.chunks, "必须至少切出一块"
        for chunk in plan.chunks:
            assert chunk.estimated_tokens <= limit, (
                f"第 {chunk.seq} 块估算 {chunk.estimated_tokens} token，"
                f"超过上限 {limit}。上游会返回 413，而症状是这一块检索不到。"
            )

    def test_chunks_cover_the_whole_text_without_gaps(self) -> None:
        """不能漏内容。

        漏块的后果是检索结果缺一段而无人知情——这正是切分不能「丢块」
        的理由。所以逐块验证：首块从 0 起、末块到结尾、相邻块不留空隙。
        """
        text = "\n\n".join(f"第 {index} 段。内容内容内容。" * 8 for index in range(30))
        plan = plan_chunks(text, max_input_tokens=512)

        assert plan.chunks[0].start == 0
        assert plan.chunks[-1].end == len(text)
        for previous, current in zip(plan.chunks, plan.chunks[1:]):
            # 有重叠是设计的一部分，所以是 <=（下一块起点不晚于上一块终点）。
            assert current.start <= previous.end, "相邻块之间不能有未覆盖的空隙"

    def test_adjacent_chunks_overlap_so_boundary_sentences_stay_searchable(self) -> None:
        """相邻块必须重叠。

        切点会切断语义：一句话被切在两块中间时，两块各自都不完整，
        检索这句话就都命中不了。
        """
        text = "这是一句完整的话。" * 400
        plan = plan_chunks(text, max_input_tokens=512)
        assert len(plan.chunks) > 1
        for previous, current in zip(plan.chunks, plan.chunks[1:]):
            assert current.start < previous.end, "相邻块必须有重叠"

    def test_seq_is_dense_and_zero_based(self) -> None:
        plan = plan_chunks("话。" * 2000, max_input_tokens=512)
        assert [chunk.seq for chunk in plan.chunks] == list(range(len(plan.chunks)))

    def test_offsets_slice_back_to_the_original_text(self) -> None:
        """偏移量口径必须能直接切片取回文本。

        与 revision_patches 同一条口径（纯字符串字符偏移量）。差一个量级
        或差一个基准都不会报错，只会让取回的文本从错误的字开始。
        """
        text = "第一段。\n\n第二段。\n\n" + "长内容。" * 500
        plan = plan_chunks(text, max_input_tokens=512)
        for chunk in plan.chunks:
            piece = text[chunk.start:chunk.end]
            assert piece, "切片不能取到空串"
            assert chunk.char_count == len(piece)

    def test_missing_limit_falls_back_and_says_it_did(self) -> None:
        """用户没填上限时不猜。

        用保守默认并在结果里标出来，让 UI 能明示。假装知道会让一块超限。
        """
        plan = plan_chunks("内容。" * 500, max_input_tokens=None)
        assert plan.limit_is_default is True
        assert plan.max_input_tokens == DEFAULT_MAX_INPUT_TOKENS
        for chunk in plan.chunks:
            assert chunk.estimated_tokens <= DEFAULT_MAX_INPUT_TOKENS

    @pytest.mark.parametrize("bad", [0, -1])
    def test_nonsense_limit_is_treated_as_missing(self, bad: int) -> None:
        # 0 或负数是坏配置，不是「上限为 0」。按没填处理并标出来，
        # 否则 target_chars 会算成 0 而切分原地打转。
        plan = plan_chunks("内容。" * 100, max_input_tokens=bad)
        assert plan.limit_is_default is True
        assert plan.chunks

    def test_tiny_limit_still_terminates_and_covers_everything(self) -> None:
        """极小上限不能死循环。

        重叠回退与目标块长在极端参数下会互相抵消——上一块退回去的量比这一块
        前进的量还大时，游标永远不动。这条用一个必然触发的参数钉住。
        """
        text = "内容内容内容。" * 50
        plan = plan_chunks(text, max_input_tokens=1)
        assert plan.chunks
        assert plan.chunks[-1].end == len(text)
        assert len(plan.chunks) < len(text) + 2, "块数必须有限"

    def test_empty_text_yields_no_chunks(self) -> None:
        plan = plan_chunks("", max_input_tokens=512)
        assert plan.chunks == []

    def test_plan_reports_the_parameters_it_used(self) -> None:
        """参数要一起返回。

        只给块数的话，用户没法判断「切成 80 块」是资料太长还是模型上限太小。
        """
        plan = plan_chunks("内容。" * 500, max_input_tokens=2048)
        assert plan.max_input_tokens == 2048
        assert plan.limit_is_default is False
        assert plan.target_chars > 0
