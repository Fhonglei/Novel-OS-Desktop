"""token 估算测试。

规格依据：第 11.3 节（token_count）、第 11.4 节（预算裁剪）、
第 3.4 节（上下文长度不足时压缩或阻断）。

## 最重要的一组：估算方向

估算偏高的后果是多裁一点上下文（少注入一条低权重 Lorebook）。
估算偏低的后果是溢出模型窗口，请求在上游失败，用户拿到一个看不懂的报错。

因此 `TestEstimateHighNotLow` 断言的是**方向**，不是精度。
"""

from __future__ import annotations

import pytest

from utils.tokens import (
    DEFAULT_ESTIMATOR,
    ESTIMATOR_VERSION,
    PER_SECTION_OVERHEAD,
    HeuristicTokenEstimator,
    TokenEstimator,
    calibrate_estimator,
    describe_char_mix,
    estimate_tokens,
    normalize_for_hash,
)


@pytest.fixture
def estimator() -> HeuristicTokenEstimator:
    return HeuristicTokenEstimator()


class TestProtocolConformance:
    def test_default_satisfies_protocol(self) -> None:
        """Context Builder 只依赖协议，换精确计数时不用改 Builder。"""
        assert isinstance(DEFAULT_ESTIMATOR, TokenEstimator)

    def test_version_is_reported(self, estimator: HeuristicTokenEstimator) -> None:
        assert estimator.version == ESTIMATOR_VERSION
        assert estimator.version

    def test_rejects_invalid_coefficient(self) -> None:
        with pytest.raises(ValueError):
            HeuristicTokenEstimator(latin_chars_per_token=0)


class TestDeterminism:
    """同样输入必须同样输出。

    估算值进 `token_count`，而 `total_tokens` 与预算判定都基于它。
    不确定的估算会让同一份数据两次组装得到不同的裁剪结果。
    """

    @pytest.mark.parametrize(
        "text",
        ["", "林烬", "林烬睁开眼，左眼的黑焰印记正在发烫。", "hello world",
         "asset_id=abc123", "林烬 said hello", "啊" * 500],
    )
    def test_repeated_calls_agree(
        self, estimator: HeuristicTokenEstimator, text: str
    ) -> None:
        first = estimator.estimate(text)
        assert all(estimator.estimate(text) == first for _ in range(5))

    def test_two_instances_agree(self, estimator: HeuristicTokenEstimator) -> None:
        other = HeuristicTokenEstimator()
        text = "林烬睁开眼，left eye burning，印记发烫。"
        assert estimator.estimate(text) == other.estimate(text)


class TestBasicBehaviour:
    def test_empty_string_costs_nothing(self, estimator: HeuristicTokenEstimator) -> None:
        """空串不加固定开销。

        否则「过滤掉空 section」与「保留空 section」会得到不同的总量，
        而 Builder 确实会过滤空段落。
        """
        assert estimator.estimate("") == 0

    def test_monotonic_in_length(self, estimator: HeuristicTokenEstimator) -> None:
        """更长的文本估算不更小。"""
        previous = 0
        for length in range(1, 300, 7):
            current = estimator.estimate("林" * length)
            assert current >= previous, f"长度 {length} 处估算下降了"
            previous = current

    def test_convenience_function_matches_default(self) -> None:
        text = "林烬睁开眼。"
        assert estimate_tokens(text) == DEFAULT_ESTIMATOR.estimate(text)

    def test_section_overhead_applied_once(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """每段固定开销只加一次，不随长度增长。"""
        short = estimator.estimate("林")
        assert short == 1 + PER_SECTION_OVERHEAD

    def test_estimate_without_overhead(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        text = "林烬睁开眼"
        assert (
            estimator.estimate_without_overhead(text)
            == estimator.estimate(text) - PER_SECTION_OVERHEAD
        )
        assert estimator.estimate_without_overhead("") == 0


class TestEstimateHighNotLow:
    """估算必须偏高。见模块文档。"""

    def test_cjk_at_least_one_per_char(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """汉字至少按 1 token/字。

        主流 BPE 词表对常用汉字大多是 1 token，生僻字可能拆成 2 到 3 个
        byte-level token。按 1.0 算已是下界，绝不能更低。
        """
        text = "林" * 100
        assert estimator.estimate(text) >= 100

    def test_latin_not_underestimated(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """英文经验值约 4 字符/token，这里用 3.5 以偏高。

        断言 100 个字母的估算不低于 100/4——即不比经验值更乐观。
        """
        text = "a" * 100
        assert estimator.estimate(text) >= 100 / 4

    def test_mixed_text_not_underestimated(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """中英混排：不低于「汉字数 + 字母数/4」这个保守下界。"""
        text = "林烬 said hello 世界 123"
        cjk = sum(1 for c in text if "一" <= c <= "鿿")
        latin = sum(1 for c in text if c.isascii() and c.isalnum())
        assert estimator.estimate(text) >= cjk + latin / 4

    def test_punctuation_is_not_free(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """标点要计费。一段全是标点的文本不该估成 0。"""
        assert estimator.estimate("，。！？；：、" * 10) > 10

    def test_newlines_counted(self, estimator: HeuristicTokenEstimator) -> None:
        """换行要计费：大量空行也会占 token。"""
        assert estimator.estimate("\n" * 50) > 0

    def test_plain_spaces_do_not_inflate(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """普通空格不单独计费——它几乎总与相邻 token 合并。

        这是唯一一处刻意不偏高的地方：把空格按 1 token 算会让英文文本
        的估算翻倍，那种程度的高估会白白裁掉大量有用上下文。
        """
        assert estimator.estimate("a b c") < estimator.estimate("a\nb\nc")


class TestTruncation:
    """尾部截断（规格 11.2 第 9 项：「最近 N 章原文**尾部**」）。"""

    def test_keeps_tail_not_head(self, estimator: HeuristicTokenEstimator) -> None:
        """必须保留结尾。越靠近当前章的内容越相关。"""
        text = "开头部分。" * 50 + "结尾部分。"
        kept, _ = estimator.truncate_to_budget(text, 40)
        assert text.endswith(kept)
        assert "结尾部分。" in kept

    def test_result_fits_budget(self, estimator: HeuristicTokenEstimator) -> None:
        text = "林烬睁开眼。" * 200
        for budget in (1, 5, 20, 100, 500, 5000):
            kept, tokens = estimator.truncate_to_budget(text, budget)
            assert tokens <= budget, f"预算 {budget} 截断后仍有 {tokens}"
            assert tokens == estimator.estimate(kept)

    def test_no_truncation_when_already_fits(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        text = "短文本。"
        kept, tokens = estimator.truncate_to_budget(text, 10_000)
        assert kept == text
        assert tokens == estimator.estimate(text)

    def test_zero_budget_returns_empty(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        kept, tokens = estimator.truncate_to_budget("林烬睁开眼。", 0)
        assert kept == "" and tokens == 0

    def test_negative_budget_returns_empty(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        assert estimator.truncate_to_budget("林烬", -5) == ("", 0)

    def test_tiny_budget_may_drop_everything(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """预算小于每段固定开销时截不出任何内容。

        Builder 必须能处理这种情况——它会退回整条丢弃。
        """
        kept, tokens = estimator.truncate_to_budget("林烬睁开眼。", 1)
        assert tokens <= 1

    def test_large_text_completes_quickly(
        self, estimator: HeuristicTokenEstimator
    ) -> None:
        """二分而非逐字符累加。

        逐字符累加是 O(n²)，在几万字的正文上会明显变慢——
        而「最近 N 章原文」正是几万字量级。
        """
        import time

        text = "林烬睁开眼，左眼的黑焰印记正在发烫。" * 3000  # 约 5.4 万字
        start = time.perf_counter()
        kept, tokens = estimator.truncate_to_budget(text, 2000)
        elapsed = time.perf_counter() - start

        assert tokens <= 2000
        assert elapsed < 2.0, f"5 万字截断耗时 {elapsed:.2f}s，疑似退化成 O(n²)"


class TestCalibration:
    """估算值 vs 上游真实值的校准统计。

    这个报告的用途是回答「我们的保守到什么程度」——此前项目里
    完全没有办法回答，而全部预算与裁剪决策都建立在这个估算上。
    """

    def test_empty_samples_report_nothing(self) -> None:
        """没有样本就说没有样本，不编一个看起来正常的比值。"""
        report = calibrate_estimator([])
        assert report.sample_count == 0
        assert report.median_ratio == 0.0
        assert report.worst_underestimate_ratio is None

    def test_overestimate_is_flagged_as_conservative(self) -> None:
        report = calibrate_estimator([(120, 100), (240, 200), (60, 50)])
        assert report.sample_count == 3
        assert report.median_ratio == pytest.approx(1.2)
        assert report.is_conservative
        assert report.underestimated_count == 0

    def test_underestimate_is_counted_and_worst_case_kept(self) -> None:
        """低估必须单独拎出来：一次低估比一百次高估更值得处理。"""
        report = calibrate_estimator([(120, 100), (80, 100), (70, 100)])
        assert not report.is_conservative
        assert report.underestimated_count == 2
        assert report.worst_underestimate_ratio == pytest.approx(0.7)

    def test_zero_actual_samples_are_dropped_not_counted_as_underestimate(self) -> None:
        """真实值为 0 是「没记到 usage」，不是估算错了。

        算进去会让报告显示出根本不存在的低估——那会误导人去下调系数，
        而下调系数是往危险方向走。
        """
        report = calibrate_estimator([(120, 100), (500, 0), (240, 200)])
        assert report.sample_count == 2
        assert report.is_conservative
        assert report.actual_total == 300

    def test_median_resists_a_single_outlier(self) -> None:
        """用中位数而不是均值：一次上游 usage 失真不该带偏整体结论。"""
        samples = [(110, 100), (120, 100), (130, 100), (10_000, 100)]
        report = calibrate_estimator(samples)
        assert report.median_ratio == pytest.approx(1.25)

    def test_totals_are_absolute_not_just_ratios(self) -> None:
        """比值相同时量级不同、结论不同，所以绝对值也要给。"""
        report = calibrate_estimator([(240_000, 200_000)])
        assert report.estimated_total == 240_000
        assert report.actual_total == 200_000

    def test_exact_match_is_not_an_underestimate(self) -> None:
        """比值正好 1.0 不算低估——边界上别把「刚好准」报成危险。"""
        report = calibrate_estimator([(100, 100)])
        assert report.is_conservative
        assert report.median_ratio == pytest.approx(1.0)


class TestCharMix:
    def test_counts_categories(self) -> None:
        mix = describe_char_mix("林烬 said hello 123")
        assert mix["cjk"] == 2
        assert mix["latin"] == 12
        assert mix["whitespace"] == 3
        assert mix["total_chars"] == 17

    def test_does_not_return_original_text(self) -> None:
        """规格 19.3：日志不得出现完整正文。

        这个函数用于排查「为什么这段估算这么高」，只能返回计数。
        """
        secret = "林烬睁开眼，这是不该进日志的正文。"
        mix = describe_char_mix(secret)
        assert all(not isinstance(v, str) for v in mix.values())
        assert secret not in str(mix)


class TestHashNormalization:
    """content_hash 的前置归一化。

    同一份内容经不同路径（用户粘贴、文件导入、数据库往返）必须算出
    同一个哈希，否则缓存与复现都会失效。
    """

    def test_crlf_and_lf_agree(self) -> None:
        assert normalize_for_hash("a\r\nb") == normalize_for_hash("a\nb")

    def test_lone_cr_normalized(self) -> None:
        assert normalize_for_hash("a\rb") == "a\nb"

    def test_unicode_composition_unified(self) -> None:
        """NFC 归一化：组合字符与预组合字符视为同一内容。"""
        decomposed = "é"  # e + 组合尖音符
        precomposed = "é"  # é
        assert normalize_for_hash(decomposed) == normalize_for_hash(precomposed)

    def test_whitespace_preserved(self) -> None:
        """不去空白：那是有意义的内容差异。

        段落缩进与空行影响模型对文本结构的判断。
        """
        assert normalize_for_hash("  a  ") == "  a  "

    def test_case_preserved(self) -> None:
        assert normalize_for_hash("Abc") != normalize_for_hash("abc")
