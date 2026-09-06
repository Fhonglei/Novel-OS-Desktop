"""AI 味词表扫描的位置判定（增补文档 3.2 的词表）。

## 这个文件在守什么

词表里有一半是中文正常用词。原实现是无条件子串匹配，于是一章正常小说
会刷出几十条命中：「最后一盏灯灭了」命中「最后」，「然后呢？」命中
「然后」，「事实上的掌权者」命中「事实上」，最糟的是「可以说话了吗」
命中「可以说」——把一句普通对白判成 AI 味。

这些命中不是无害的建议。它们进 Findings、进修订循环，并参与
`ai_style_blockers == 0` 的达标判定（`workflows/nodes.py`）。噪声高到
这个程度时，检测器的实际作用是**阻止达标**，用户看到的现象是「明明写得
没问题却一直过不了」，而且看不出根因在这张词表。

所以这里同时钉两个方向：误报（正常用法不许命中）与漏报（真的论述文腔
必须命中）。只钉一边都会退化——只钉误报，把词表清空就能全绿；
只钉漏报，退回无条件匹配也能全绿。
"""

from __future__ import annotations

import pytest

from agents.ai_style_detector import (
    AI_STYLE_PATTERNS,
    _PatternScanner,
    _is_connective_position,
)


def _patterns_hit(text: str) -> list[str]:
    return [hit.pattern for hit in _PatternScanner.scan(text)]


class TestWordListIntegrity:
    """词表本身的约束。增补文档 3.2 规定了这 15 个词，一个都不许少。"""

    #: 增补文档 3.2 明列的词。照抄在这里是有意的——生产代码删词时必须
    #: 有人同时改这份清单，那一步就是「你正在偏离规格」的提醒。
    SPEC_WORDS = frozenset({
        "首先", "其次", "然后", "最后", "总之", "综上所述",
        "值得注意的是", "需要指出的是", "显而易见", "毋庸置疑",
        "不言而喻", "可以说", "换句话说", "事实上", "实际上",
    })

    def test_all_spec_words_present(self) -> None:
        """降噪不许靠删词实现。

        「把误报多的词删掉」是最省事的降噪法，也是最坏的——它同时删掉了
        真阳性，而且违反增补文档 3.2。降噪必须靠位置判定，不靠缩词表。
        """
        actual = {pattern for pattern, _, _, _ in AI_STYLE_PATTERNS}
        assert self.SPEC_WORDS <= actual, (
            f"词表少了增补文档 3.2 要求的词：{sorted(self.SPEC_WORDS - actual)}。"
            "降噪要靠位置判定，不许删词。"
        )

    def test_no_duplicate_patterns(self) -> None:
        """同一个词出现两次会让同一处文本被报两遍，虚增 Findings 数量。"""
        patterns = [pattern for pattern, _, _, _ in AI_STYLE_PATTERNS]
        assert len(patterns) == len(set(patterns))

    def test_every_entry_has_suggestion(self) -> None:
        """规格 23.1：必须说明「可以怎么做」，不能只报「这里有问题」。"""
        for pattern, _, suggestion, _ in AI_STYLE_PATTERNS:
            assert suggestion.strip(), f"「{pattern}」没有修改建议"

    def test_position_insensitive_words_are_wrong_anywhere(self) -> None:
        """不看位置的那几个词，必须是在正文任何位置都错的词。

        判断依据：它们不是中文的常用句子成分。「综上所述」出现在句中
        也是论文腔；而「最后」出现在句中（「最后一排」）完全正常，
        所以它必须看位置。这条防的是把常用词误设成 connective_only=False，
        那会让位置判定被绕过、误报重新出现。
        """
        always_wrong = {
            pattern for pattern, _, _, connective_only in AI_STYLE_PATTERNS
            if not connective_only
        }
        assert always_wrong == {
            "综上所述", "值得注意的是", "需要指出的是",
            "显而易见", "毋庸置疑", "不言而喻",
        }, (
            f"不看位置的词集变成了 {sorted(always_wrong)}。"
            "新增到这个集合的词会绕过位置判定——只有「在正文任何位置都是"
            "论述文腔」的词才能进来。"
        )


class TestConnectivePosition:
    """`_is_connective_position` 的前后文判定。

    判定规则：前面是句子边界/逗号/文本开头，**且**后面紧跟逗号。

    后一半是关键。先前那版反过来做——列一张「后面跟这些字符就不算连接词」
    的黑名单——那是在穷举中文里能跟在这些词后面的所有成分，永远列不全。
    实测列到 28 个字符仍然漏掉「首先生」「然后你就该走了」「实际上手很快」。
    逗号是连接词的正面特征：充当连接词时后面一定停顿，正常用法没有。
    """

    #: (整句, 词) —— 这些是正常中文，不许命中。
    #: 每一条都来自实测：无条件匹配时它们全部会被报成 AI 味。
    #:
    #: 末四条是写这份测试时新发现的：它们能穿过「后缀黑名单」那版实现
    #: （黑名单列了 28 个字符仍然漏掉「首先生」「然后你」「实际上手」），
    #: 正是把判定换成「后面必须跟逗号」的原因。
    NORMAL_USAGE = [
        ("最后一盏灯灭了。", "最后"),
        ("他最后看了一眼那扇门。", "最后"),
        ("「然后呢？」她问。", "然后"),
        ("他是事实上的掌权者。", "事实上"),
        ("「可以说话了吗？」", "可以说"),
        ("「可以说说你为什么走吗？」", "可以说"),
        ("这是他实际上的名字。", "实际上"),
        ("排在最后两个的是他。", "最后"),
        ("首先生把门带上。", "首先"),
        ("「然后你就该走了。」", "然后"),
        ("实际上手很快。", "实际上"),
        ("他想了想，最后还是走了。", "最后"),
    ]

    #: (整句, 词) —— 这些是真的论述文腔，必须命中。
    CONNECTIVE_USAGE = [
        ("首先，他检查了门锁。", "首先"),
        ("其次，粮草不够。", "其次"),
        ("总之，我不去。", "总之"),
        ("然后，天亮了。", "然后"),
        ("事实上，谁都没动。", "事实上"),
        ("实际上，没人在乎。", "实际上"),
        ("「总之，我不去。」", "总之"),  # 对白第一句同样可以是论述文腔
        ("换句话说，他撒谎了。", "换句话说"),
        ("可以说，这是最好的结果。", "可以说"),
        # 前面是逗号而不是句号，但确实是连接词用法。
        ("他想了想，最后，还是走了。", "最后"),
    ]

    @pytest.mark.parametrize("text,pattern", NORMAL_USAGE)
    def test_normal_usage_is_not_connective(self, text: str, pattern: str) -> None:
        pos = text.find(pattern)
        assert pos != -1, f"测试数据本身错了：「{text}」里没有「{pattern}」"
        assert _is_connective_position(text, pos, pattern) is False, (
            f"「{text}」里的「{pattern}」被判成了论述文连接词。"
            "这是正常中文用法，误报会阻止章节达标。"
        )

    @pytest.mark.parametrize("text,pattern", CONNECTIVE_USAGE)
    def test_connective_usage_is_detected(self, text: str, pattern: str) -> None:
        pos = text.find(pattern)
        assert pos != -1, f"测试数据本身错了：「{text}」里没有「{pattern}」"
        assert _is_connective_position(text, pos, pattern) is True, (
            f"「{text}」里的「{pattern}」没被判成论述文连接词——这是漏报。"
        )

    def test_text_start_counts_as_boundary(self) -> None:
        """文本开头没有前一个字符，必须当成句子边界。

        漏了这条，整章第一句的「首先」永远检不出来——而那正是最典型的
        AI 开篇。
        """
        assert _is_connective_position("首先，夜幕降临了。", 0, "首先") is True

    def test_trailing_comma_is_required(self) -> None:
        """同一个词、同一个位置，只差一个逗号，判定必须相反。

        这条把「逗号是判定依据」这件事单独钉住。上面的两组样本各自还掺着
        前文边界的差异，只看它们无法确定到底是哪一半在起作用——而如果有人
        把后半个条件删掉，那两组仍会大部分通过。
        """
        assert _is_connective_position("最后，他还是走了。", 0, "最后") is True
        assert _is_connective_position("最后他还是走了。", 0, "最后") is False

    def test_pattern_at_end_of_text_is_not_connective(self) -> None:
        """词出现在文本末尾（后面没有字符）不算连接词。

        边界情况，防的是 `tail[0]` 对空串取下标。「……到了最后」这种结尾
        是正常中文，不该命中。
        """
        assert _is_connective_position("他撑到了最后", 4, "最后") is False
        assert _is_connective_position("最后", 0, "最后") is False

    def test_known_tradeoff_no_comma_connective_is_missed(self) -> None:
        """已知的漏报：不带逗号的连接词用法会被放过。

        「总之我不去」里的「总之」确实是连接词，但没有逗号，判定放过它。
        这是**有意接受**的代价：误报会进 Findings 并参与
        `ai_style_blockers == 0` 的达标判定，把一章没问题的稿子卡住；
        漏报只是少一条建议，而写手 prompt 的禁用清单已经在生成端拦了一道。

        把这条写成测试而不是留在注释里，是为了让将来有人想「顺手把漏报也
        补上」时先看到取舍——补的代价是误报回来。
        """
        assert _is_connective_position("总之我不去。", 0, "总之") is False


class TestScannerOnRealisticProse:
    """整段扫描：噪声与真阳性一起验。"""

    #: 一段刻意大量使用词表里那些正常用词的自然正文。
    #: 无条件匹配时这段会刷出十条命中；正确实现应为 0。
    NATURAL_PROSE = (
        "最后一盏灯灭了，屋里只剩窗外的天光。\n\n"
        "他最后看了一眼桌上的信，把它折成两半，塞进袖口。\n\n"
        "「然后呢？」少年在门口问。\n\n"
        "「然后你就该走了。」\n\n"
        "「可以说话了吗？」\n\n"
        "「可以说说你为什么走吗。」少年又问了一遍。\n\n"
        "他没回答。这个人是这条街事实上的主人，实际上的名字没人知道，"
        "排在最后两个进城的人里也有他。\n\n"
        "他想了想，最后还是把门带上了。实际上手比脑子快。"
    )

    #: 真的 AI 腔：论述文骨架 + 说明文口吻。
    AI_FLAVORED_PROSE = (
        "首先，夜幕降临了，城墙上的火把一盏盏亮起。\n\n"
        "然后，老兵擦拭着长剑。值得注意的是，他的手很稳。\n\n"
        "显而易见，今晚不会太平。\n\n"
        "总之，李明知道自己别无选择。综上所述，守城是唯一的路。"
    )

    def test_natural_prose_produces_no_noise(self) -> None:
        """自然正文一条都不许命中。

        这段里每一个词表词都是正常用法。命中不为 0 说明位置判定漏了某种
        形态，而每一条误报都会参与 `ai_style_blockers == 0` 的达标判定。
        """
        hits = _patterns_hit(self.NATURAL_PROSE)
        assert hits == [], (
            f"自然正文误报了 {len(hits)} 条：{hits}。"
            "这些命中会进修订循环并阻止章节达标，用户看到的是"
            "「明明写得没问题却一直过不了」。"
        )

    def test_ai_flavored_prose_is_detected(self) -> None:
        """与上一条配对：真的论述文腔必须被抓到。

        缺这条时，把 `_is_connective_position` 直接 `return False`
        也能让上一条全绿——那等于关掉了整个检测器。
        """
        hits = set(_patterns_hit(self.AI_FLAVORED_PROSE))
        expected = {"首先", "然后", "值得注意的是", "显而易见", "总之", "综上所述"}
        assert expected <= hits, (
            f"漏报了 {sorted(expected - hits)}。这段是典型 AI 腔，"
            "全部应被命中。"
        )

    def test_hit_offsets_point_at_the_pattern(self) -> None:
        """offset 必须真的指向命中词。

        offset 用于给用户定位，指错位置比不给更糟——用户会去改一段没问题的
        文字。原实现里 `offset` 与提取上下文的 `start` 是两个变量，
        容易被改混。
        """
        for hit in _PatternScanner.scan(self.AI_FLAVORED_PROSE):
            actual = self.AI_FLAVORED_PROSE[hit.offset:hit.offset + len(hit.pattern)]
            assert actual == hit.pattern, (
                f"offset={hit.offset} 指向「{actual}」，而命中词是「{hit.pattern}」"
            )

    def test_empty_text_is_safe(self) -> None:
        assert _PatternScanner.scan("") == []

    def test_agent_delegates_to_scanner(self) -> None:
        """Agent 的 `_scan_patterns` 必须与 `_PatternScanner.scan` 同源。

        两处各写一份实现时，Agent 走的那条路可能与被测的这条不同——
        测试全绿而生产行为不变，是最难发现的一种失效。
        """
        from agents.ai_style_detector import AiStyleDetectorAgent

        agent_scan = AiStyleDetectorAgent._scan_patterns
        # 不构造 Agent（要 provider 与 model_id），直接拿未绑定方法调用。
        hits = agent_scan(None, self.AI_FLAVORED_PROSE)  # type: ignore[arg-type]
        assert [h.pattern for h in hits] == _patterns_hit(self.AI_FLAVORED_PROSE)
