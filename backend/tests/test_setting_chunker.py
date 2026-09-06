"""设定文档切块的逐条行为。

这一层是纯函数，所以能把「切点落在哪」逐条钉住。钉得细是有理由的：
切点错了不会报错，只会让抽取产出残缺或重复的设定提案，而那要等用户
在确认界面上看到两条同名条目才会发现。
"""

from __future__ import annotations

from services.setting_chunker import (
    DEFAULT_TARGET_CHARS,
    MIN_CHUNK_CHARS,
    plan_setting_chunks,
)


class TestHeadingTree:
    """标题层级的解析与递归。"""

    def test_empty_text_yields_no_chunks(self) -> None:
        assert plan_setting_chunks("").chunks == []
        assert plan_setting_chunks("   \n\n \t ").chunks == []

    def test_no_heading_document_is_one_chunk(self) -> None:
        plan = plan_setting_chunks("一段没有任何标题的设定文字。" * 5)
        assert len(plan.chunks) == 1
        assert plan.chunks[0].heading_path == ()

    def test_each_section_becomes_its_own_chunk(self) -> None:
        text = (
            "# 文档\n\n"
            + "## 甲\n\n" + "甲的内容。" * 40 + "\n\n"
            + "## 乙\n\n" + "乙的内容。" * 40 + "\n\n"
            + "## 丙\n\n" + "丙的内容。" * 40 + "\n"
        )
        # 三节各约 200 字符，整份约 600 —— 不超硬上限，所以整份是一块。
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        labels = [chunk.label for chunk in plan.chunks]
        assert any("甲" in label for label in labels)
        assert any("乙" in label for label in labels)
        assert any("丙" in label for label in labels)

    def test_breadcrumb_carries_full_path(self) -> None:
        """深层小节必须带上父级标题，否则模型不知道自己在读什么范畴。"""
        text = (
            "# 宇宙设定圣经\n\n"
            "## 一、宇宙物理规则\n\n"
            "### 1.1 宇宙的六纪\n\n" + "六纪的内容。" * 100 + "\n\n"
            "### 1.2 折跃门\n\n" + "折跃门的内容。" * 100 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=300, hard_chars=600)
        six = next(c for c in plan.chunks if "六纪" in c.label)
        assert six.heading_path == ("宇宙设定圣经", "一、宇宙物理规则", "### 1.1 宇宙的六纪".split(" ", 1)[1])
        # 面包屑要进送给模型的文本，不只是给界面看的。
        assert "一、宇宙物理规则" in six.text

    def test_section_between_target_and_hard_limit_stays_whole(self) -> None:
        """这是本模块最重要的一条：宁可多送字，不要切开一份完整档案。

        一份文明档案被切两半，会产出两条同名残缺提案，用户得自己合并 ——
        而合并正是这条链路要替他省掉的事。
        """
        # 两节各 500 字符，父级合计超过硬上限 1000，所以父级会拆到 h2；
        # 而每个 h2 自己（500）在目标值 200 与硬上限 1000 之间，必须保持完整。
        # 只写一节的话父级整体也没超限，会整份成一块 —— 那样这条断言
        # 测的就不是「小节保持完整」了。
        body = "档案正文。" * 100
        text = f"# 档案\n\n## 01 人类\n\n{body}\n\n## 02 云鲸\n\n{body}\n"
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=1000)
        human = [c for c in plan.chunks if "人类" in c.label]
        assert len(human) == 1, "超过目标值但没超硬上限的小节被拆开了"

    def test_section_over_hard_limit_splits_into_children(self) -> None:
        text = (
            "# 顶\n\n"
            "## 大节\n\n引子。\n\n"
            "### 子一\n\n" + "子一内容。" * 100 + "\n\n"
            "### 子二\n\n" + "子二内容。" * 100 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        labels = [c.label for c in plan.chunks]
        assert any("子一" in label for label in labels)
        assert any("子二" in label for label in labels)


class TestForcedSplit:
    """没有更深标题又超硬上限时的兜底。"""

    def test_long_leaf_is_force_split_and_counted(self) -> None:
        text = "# 顶\n\n## 长节\n\n" + "没有子标题的长内容。" * 300 + "\n"
        plan = plan_setting_chunks(text, target_chars=300, hard_chars=600)
        long_chunks = [c for c in plan.chunks if "长节" in c.label]
        assert len(long_chunks) > 1
        # 硬切的块数要报出来：界面上要提示这几块的抽取结果更可能残缺。
        assert plan.force_split_count > 0

    def test_force_split_chunks_do_not_overlap(self) -> None:
        """抽取切块不重叠 —— 重叠会让同一段设定被抽两次，产出重复提案。

        与知识库切块相反：那边刻意重叠，因为检索命中依赖块内语义完整。
        """
        text = "# 顶\n\n## 长节\n\n" + "内容。" * 800 + "\n"
        plan = plan_setting_chunks(text, target_chars=300, hard_chars=600)
        spans = [(c.start, c.end) for c in plan.chunks]
        for (_, previous_end), (next_start, _) in zip(spans, spans[1:]):
            assert next_start >= previous_end, "切块出现重叠"

    def test_whole_document_is_covered_exactly_once(self) -> None:
        """切块要覆盖全文且不重复。漏掉的段落是静默丢设定，最难发现。"""
        text = (
            "开头无标题的地基说明。\n\n"
            "# 顶\n\n引子。\n\n"
            "## 甲\n\n" + "甲。" * 200 + "\n\n"
            "## 乙\n\n" + "乙。" * 200 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        covered = 0
        cursor = 0
        for chunk in plan.chunks:
            assert chunk.start >= cursor, "切块顺序错乱"
            cursor = chunk.end
            covered += chunk.char_count
        assert cursor == len(text), "文档尾部有内容没被任何块覆盖"
        assert covered == len(text), "覆盖长度与全文长度不一致"


class TestPreambleAndTiny:
    def test_preamble_before_first_heading_is_kept(self) -> None:
        """第一个标题之前的内容常常是全书地基，不能当噪音跳过。"""
        text = "**三条不可动摇的地基**：一、二、三。" * 10 + "\n\n# 正式开始\n\n内容。\n"
        plan = plan_setting_chunks(text)
        assert plan.chunks[0].start == 0
        assert "地基" in plan.chunks[0].text

    def test_tiny_section_merges_forward(self) -> None:
        """过小的块并进下一块：它通常是标题加一行引子，内容属于后面。"""
        text = (
            "# 顶\n\n"
            "## 索引\n\n短。\n\n"
            "## 正节\n\n" + "正节内容。" * 60 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=DEFAULT_TARGET_CHARS)
        assert all(
            chunk.char_count >= MIN_CHUNK_CHARS or len(plan.chunks) == 1
            for chunk in plan.chunks
        )

    def test_merged_chunk_keeps_the_receiving_section_name(self) -> None:
        """并块后的面包屑要跟着内容走，不能被小块的浅路径盖掉。

        真实踩到过：`# 文明档案` 这个只有几个字符的标题块并进「01 人类」时，
        合并后的块被标成「文明档案」，于是界面上一整列都叫「文明档案」，
        看不出哪块是哪份档案 —— 而用户要靠这一列判断哪块抽错了。
        """
        # 两个子节才能让 h1 整体超硬上限、从而拆到 h2 —— 只有一个子节时
        # h1 自己就装得下，整份成一块，压根不会走到并块那一步。
        text = (
            "# 文明档案\n\n"
            "## 01 人类\n\n" + "人类的内容。" * 50 + "\n\n"
            "## 02 云鲸\n\n" + "云鲸的内容。" * 50 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        assert any("01 人类" in chunk.label for chunk in plan.chunks), (
            f"小节名被并块盖掉了，实际标签：{[c.label for c in plan.chunks]}"
        )

    def test_seq_is_contiguous_from_zero(self) -> None:
        text = "# 顶\n\n" + "".join(
            f"## 第{i}节\n\n" + "内容。" * 80 + "\n\n" for i in range(6)
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        assert [c.seq for c in plan.chunks] == list(range(len(plan.chunks)))


class TestFalsePositiveHeadings:
    def test_setext_underline_is_not_treated_as_heading(self) -> None:
        """`---` 在设定文档里是分隔线，不是标题下划线。

        用户四份真实文档全都用 `---` 分隔条目。把它当 Setext 标题会让
        上一段正文的最后一行被误判成标题，切点全错。
        """
        text = (
            "# 顶\n\n"
            "## 甲\n\n" + "甲的内容。" * 60 + "\n\n"
            "---\n\n"
            "## 乙\n\n" + "乙的内容。" * 60 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=400)
        # 分隔线不该产生一个标题层级
        assert all("---" not in "".join(c.heading_path) for c in plan.chunks)

    def test_hash_inside_code_fence_is_not_a_heading(self) -> None:
        text = (
            "# 顶\n\n"
            "## 甲\n\n"
            "```yaml\n# 这是注释不是标题\nkey: value\n```\n\n"
            + "甲的内容。" * 60 + "\n"
        )
        plan = plan_setting_chunks(text, target_chars=200, hard_chars=4000)
        assert all(
            "这是注释不是标题" not in "".join(c.heading_path) for c in plan.chunks
        )
