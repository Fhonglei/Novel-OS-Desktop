"""增量取 `reply` 字段的提取器。

## 为什么值得穷举切分点

这段代码的全部难点是「片段边界落在任何位置都要对」。按几个手挑的切法测，
恰好漏掉的那个位置就是线上会遇到的位置 —— 而它的表现是回复里少一个字或多
一个反斜杠，没人会立刻发现是流式解析的问题。

所以主力测试是：对同一份 JSON，**穷举所有可能的切分方式**（逐字符喂、
每种块长、随机块长），断言拼起来的结果与 `json.loads` 的结果完全一致。
"""

from __future__ import annotations

import json
import random

import pytest

from agents.reply_stream import ReplyTextExtractor


def _feed_in_chunks(payload: str, size: int) -> str:
    extractor = ReplyTextExtractor()
    return "".join(
        extractor.feed(payload[start : start + size])
        for start in range(0, len(payload), size)
    )


def _expected(payload: str) -> str:
    return json.loads(payload)["reply"]


# ============================================================================
# 穷举切分
# ============================================================================


class TestEveryChunkBoundary:
    """同一份 JSON 在任意切分下结果一致。"""

    #: 覆盖：纯中文、转义引号、换行、反斜杠、BMP 外字符、字段不在最前。
    PAYLOADS = [
        '{"reply": "在。要接着上一章往下捋吗？", "grounded_in": [], "answered_from_data": false}',
        '{"reply": "他说\\"不行\\"，然后走了。", "grounded_in": []}',
        '{"reply": "第一行\\n第二行\\t带缩进", "grounded_in": []}',
        '{"reply": "路径是 C:\\\\Users\\\\Novel", "grounded_in": []}',
        '{"answered_from_data": true, "grounded_in": ["角色A"], "reply": "角色A 的动机还空着。"}',
        '{"reply": "\\u4e2d\\u6587\\u8f6c\\u4e49", "grounded_in": []}',
        '{"reply": "表情：\\ud83d\\ude00 完", "grounded_in": []}',
        '{"reply": "", "grounded_in": []}',
    ]

    @pytest.mark.parametrize("payload", PAYLOADS)
    def test_one_character_at_a_time(self, payload: str) -> None:
        """最严的切法：每次只喂一个字符。"""
        assert _feed_in_chunks(payload, 1) == _expected(payload)

    @pytest.mark.parametrize("payload", PAYLOADS)
    def test_every_fixed_chunk_size(self, payload: str) -> None:
        """所有固定块长都要对。"""
        for size in range(1, len(payload) + 1):
            assert _feed_in_chunks(payload, size) == _expected(payload), size

    @pytest.mark.parametrize("payload", PAYLOADS)
    def test_random_chunk_sizes(self, payload: str) -> None:
        """随机块长，固定种子以便复现。"""
        rng = random.Random(20260830)
        for _ in range(40):
            extractor = ReplyTextExtractor()
            out: list[str] = []
            cursor = 0
            while cursor < len(payload):
                step = rng.randint(1, 7)
                out.append(extractor.feed(payload[cursor : cursor + step]))
                cursor += step
            assert "".join(out) == _expected(payload)

    def test_whole_payload_at_once(self) -> None:
        for payload in self.PAYLOADS:
            extractor = ReplyTextExtractor()
            assert extractor.feed(payload) == _expected(payload)


# ============================================================================
# 边界与异常
# ============================================================================


class TestBoundaries:
    def test_stops_at_closing_quote(self) -> None:
        """闭合引号之后的内容不再吐字。

        否则 `grounded_in` 里的条目名会被当成回复的一部分接在后面。
        """
        payload = '{"reply": "答案", "grounded_in": ["角色A", "势力甲"]}'
        extractor = ReplyTextExtractor()
        assert extractor.feed(payload) == "答案"
        assert extractor.finished is True
        assert extractor.feed('{"reply": "第二段"}') == ""

    def test_key_split_across_chunks(self) -> None:
        """键名本身被切断也要认出来。"""
        extractor = ReplyTextExtractor()
        assert extractor.feed('{"rep') == ""
        assert extractor.feed('ly": "接上了"}') == "接上了"

    def test_does_not_match_reply_inside_another_value(self) -> None:
        """`reply` 出现在别的字符串值里时不能误命中。

        找的是带引号的 `"reply"`，所以 `"see reply below"` 不会触发。
        """
        payload = '{"note": "see reply below", "reply": "真正的回复"}'
        extractor = ReplyTextExtractor()
        assert extractor.feed(payload) == "真正的回复"

    def test_markdown_fence_prefix_is_tolerated(self) -> None:
        """模型有时把 JSON 包在围栏里。围栏在键之前，不影响定位。"""
        payload = '```json\n{"reply": "带围栏"}\n```'
        extractor = ReplyTextExtractor()
        assert extractor.feed(payload) == "带围栏"

    def test_non_string_value_emits_nothing(self) -> None:
        """`reply` 是 null 时不吐字，交给流结束后的正式解析报错。"""
        extractor = ReplyTextExtractor()
        assert extractor.feed('{"reply": null}') == ""
        assert extractor.finished is True

    def test_missing_key_emits_nothing(self) -> None:
        extractor = ReplyTextExtractor()
        assert extractor.feed('{"grounded_in": [], "answered_from_data": false}') == ""
        assert extractor.finished is False

    def test_unterminated_string_keeps_what_it_has(self) -> None:
        """流被截断时，已经确定的字仍然有效。

        用户看到的是半句话 —— 这比看到空白更好，而「回复不完整」由流结束时
        的校验失败去说明。
        """
        extractor = ReplyTextExtractor()
        assert extractor.feed('{"reply": "说到一半就断') == "说到一半就断"
        assert extractor.finished is False

    def test_trailing_backslash_is_held_back(self) -> None:
        """块尾是反斜杠时不能先吐出去。

        下一块是 `n"` 还是 `\\"`，决定它是换行还是字面反斜杠。宁可晚一块出字。
        """
        extractor = ReplyTextExtractor()
        assert extractor.feed('{"reply": "行尾\\') == "行尾"
        assert extractor.feed('n续行"}') == "\n续行"

    def test_surrogate_pair_split_across_chunks(self) -> None:
        """代理对的两半被切开时要拼回一个字符，不能吐出半个。"""
        extractor = ReplyTextExtractor()
        first = extractor.feed('{"reply": "\\ud83d')
        second = extractor.feed('\\ude00"}')
        assert first + second == "\U0001f600"

    def test_lone_high_surrogate_does_not_crash(self) -> None:
        """只有高代理、字符串就结束了 —— 不崩，把它原样交出去。"""
        extractor = ReplyTextExtractor()
        result = extractor.feed('{"reply": "\\ud83d"}')
        assert "d83d" in result

    def test_empty_chunks_are_ignored(self) -> None:
        extractor = ReplyTextExtractor()
        assert extractor.feed("") == ""
        assert extractor.feed('{"reply": "有内容"}') == "有内容"
