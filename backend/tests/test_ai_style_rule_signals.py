"""AI 味规则层的统计型检查（规格 15.1）与它们进入修订循环的那一段。

## 这个文件在守什么

与 `test_ai_style_scanner.py` 同一个态度：**误报比漏报贵**。这些信号会
变成 Finding，而 ai_style 的任何一条 major 都会被 `quality_gate_revision`
的 `ai_style_blockers == 0` 数进去、让章节无法以 QUALITY_MET 达标。

所以每条规则都成对地钉：

- 反例：正常人写的小说不许命中。语料在 `tests/support/ai_style_corpus/`——
  鲁迅《故乡》全文（公有领域）、`scripts/e2e` 跑出的一章真实模型正文
  （写手 prompt 禁了 AI 腔，质量接近人类）、一章手写的网文（刻意放了
  「仿佛……一样」「不是……而是」等四处人类也常用的套话，以及三连排比）。
- 正例：真 AI 腔必须命中。只钉反例时，把规则全关掉也能全绿。
- 边界：阈值两侧各一条。阈值本身的校准依据写在 `agents/ai_style_rules.py`
  各常量的注释里；这里改阈值的人会先看到哪条边界测试红了。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agents import ai_style_rules as rules
from agents.ai_style_detector import AiStyleDetectorAgent
from schemas.style_profile import StyleProfile
from schemas.workflow import ChapterWorkflowState
from schemas.writing import AiStyleReport, FindingSeverity, QualityAssessment
from services.job_execution import CancellationRegistry
from services.style_profile_distiller import distill_style_profile
from providers.fake import FakeProvider
from workflows.nodes import make_detect_ai_style, quality_gate_revision

CORPUS = Path(__file__).parent / "support" / "ai_style_corpus"


def _read(name: str) -> str:
    return (CORPUS / name).read_text(encoding="utf-8")


#: 「正常人写的」样本。任何规则在这里命中都是误报。
NORMAL_SAMPLES = ["luxun_guxiang.txt", "model_chapter_e2e.txt", "webnovel_handwritten.txt"]

#: 取不重复的汉字流做合成句子：句子之间内容互不相同，才不会顺带触发
#: 「逐字重复」与「句首重复」，让每条合成用例只测它想测的那一条规则。
_HAN_STREAM = "".join(ch for ch in _read("luxun_guxiang.txt") if "一" <= ch <= "鿿")


def _sentences_of(lengths: list[int], *, sep: str = "") -> str:
    """按给定句长拼出句子，每句取汉字流里不同的一段。"""
    parts: list[str] = []
    pos = 0
    for length in lengths:
        parts.append(_HAN_STREAM[pos:pos + length] + "。")
        pos += length + 7  # 错开，避免相邻句开头恰好相同
    return sep.join(parts)


def _rule_ids(text: str) -> list[str]:
    return [signal.rule_id for signal in rules.scan_rule_signals(text)]


def _detector() -> AiStyleDetectorAgent:
    return AiStyleDetectorAgent(provider=FakeProvider(), model_id="fake/model")


# ============================================================================
# 语料级：反例一条都不许命中，正例必须命中
# ============================================================================


class TestCorpus:
    @pytest.mark.parametrize("name", NORMAL_SAMPLES)
    def test_normal_prose_triggers_nothing(self, name: str) -> None:
        """正常小说一条统计型信号都不许出。

        命中意味着阈值压到了人类写作的分布里——每一条都会进修订循环，
        用户看到的是「明明写得没问题却一直被要求改」。
        """
        signals = rules.scan_rule_signals(_read(name))
        assert signals == [], (
            f"{name} 是正常写作，却命中了 "
            f"{[(s.rule_id, s.description) for s in signals]}。"
            "先查阈值是不是被调松了，不要改语料。"
        )

    @pytest.mark.parametrize("name", NORMAL_SAMPLES)
    def test_normal_prose_produces_no_ai_style_findings_end_to_end(self, name: str) -> None:
        """从 Agent 到节点整条路径：正常章节 ai_style 的 Finding 为 0。

        上一条只测规则函数；这一条把词表扫描也算进来，并经过节点的转换，
        是用户真正看到的数字。
        """
        findings = _run_node(_read(name))
        assert findings == [], f"{name} 产出了 ai_style Finding：{findings}"

    def test_ai_flavored_prose_is_caught(self) -> None:
        """手写的典型 AI 腔：套话堆砌、每段升华、四连「他知道」。"""
        signals = {s.rule_id: s for s in rules.scan_rule_signals(_read("ai_flavored_handwritten.txt"))}
        assert {"template_phrase_density", "summary_endings", "repeated_opening"} <= set(signals)
        # 这一段 550 字里二十处套话，属于「整章靠套话撑着」的极端形态，给 major。
        assert signals["template_phrase_density"].severity is FindingSeverity.MAJOR
        assert signals["summary_endings"].severity is FindingSeverity.MINOR
        assert signals["repeated_opening"].severity is FindingSeverity.MINOR

    def test_degenerate_repetition_is_caught_as_major(self) -> None:
        """模型复读（同一分句几十次）必须是 major：这是生成失败，不能以达标交出去。"""
        loop = "她每天给朋友们打电话告诉他们她的进展，"
        text = "天亮了，她起床洗脸。" + loop * 12 + "然后她睡着了。"
        signals = [s for s in rules.scan_rule_signals(text) if s.rule_id == "repeated_clause"]
        assert signals and signals[0].severity is FindingSeverity.MAJOR


# ============================================================================
# 规则 1：句长过于均匀
# ============================================================================


class TestSentenceUniformity:
    def test_uniform_sentences_are_flagged_with_span(self) -> None:
        text = _sentences_of([12, 13, 12, 11, 12, 13] * 8)  # 48 句，CV≈0.05
        [signal] = rules._check_sentence_uniformity(text)
        assert signal.severity is FindingSeverity.MINOR
        assert signal.metrics["sentence_cv"] < rules.SENTENCE_CV_MAX
        # span 必须落在正文里、覆盖真实文字，给修订 Agent 下手的地方。
        assert signal.span_start is not None and signal.span_end is not None
        assert 0 <= signal.span_start < signal.span_end <= len(text)

    def test_below_min_sentence_count_is_not_judged(self) -> None:
        """句数不够时变异系数不可信，宁可不判。"""
        n = rules.MIN_SENTENCES_FOR_UNIFORMITY - 1
        assert rules._check_sentence_uniformity(_sentences_of([12] * n)) == []
        assert rules._check_sentence_uniformity(_sentences_of([12] * (n + 1))) != []

    def test_threshold_boundary(self) -> None:
        """变异系数正好在阈值两侧。"""
        # 两种句长交替：CV = |a-b| / (a+b)。a=7,b=17 → 0.4167；a=8,b=16 → 0.3333。
        above = _sentences_of([7, 17] * 25)
        below = _sentences_of([8, 16] * 25)
        assert rules._check_sentence_uniformity(above) == []
        assert rules._check_sentence_uniformity(below) != []

    def test_ellipsis_does_not_split_sentences(self) -> None:
        """省略号是停顿不是句末：切开会造出一两字的碎句，把均匀的文本误判成参差。"""
        spans = rules.sentence_spans("「我……我不知道。」他说。")
        assert len(spans) == 2


# ============================================================================
# 规则 2：段落长度过于均匀
# ============================================================================


class TestParagraphUniformity:
    def test_uniform_paragraphs_are_flagged(self) -> None:
        paragraphs = [_HAN_STREAM[i * 67:i * 67 + 60] + "。" for i in range(20)]
        [signal] = rules._check_paragraph_uniformity("\n\n".join(paragraphs))
        assert signal.severity is FindingSeverity.MINOR

    def test_web_novel_one_line_paragraphs_are_not_uniform(self) -> None:
        """网文「一句一段」看着整齐，段长其实在几字到几十字之间跳。"""
        text = _read("webnovel_handwritten.txt")
        assert len(rules.paragraph_spans(text)) >= rules.MIN_PARAGRAPHS_FOR_UNIFORMITY
        assert rules._check_paragraph_uniformity(text) == []

    def test_below_min_paragraph_count_is_not_judged(self) -> None:
        n = rules.MIN_PARAGRAPHS_FOR_UNIFORMITY - 1
        paragraphs = [_HAN_STREAM[i * 67:i * 67 + 60] + "。" for i in range(n)]
        assert rules._check_paragraph_uniformity("\n".join(paragraphs)) == []

    def test_single_newline_counts_as_paragraph_break(self) -> None:
        """网文常用单换行分段；只认空行会把整章当成一段，这条规则就永远不触发。"""
        assert len(rules.paragraph_spans("第一段。\n第二段。\n\n第三段。")) == 3


# ============================================================================
# 规则 3：同一分句逐字重复
# ============================================================================


class TestRepeatedClause:
    CLAUSE = "他把那枚铜印按进泥里"  # 10 个汉字

    def _text(self, times: int, clause: str | None = None) -> str:
        clause = clause or self.CLAUSE
        filler = ["雨下大了。", "船晃了一下。", "远处有狗叫。", "他没抬头。", "灯灭了。", "风停了。"]
        return "".join(f"{clause}，{filler[i % len(filler)]}" for i in range(times))

    def test_twice_is_a_deliberate_echo(self) -> None:
        """人类样本里≥8字分句最多重复两次（刻意呼应），不报。"""
        assert rules._check_repeated_clauses(self._text(2)) == []

    def test_three_times_is_minor(self) -> None:
        [signal] = rules._check_repeated_clauses(self._text(3))
        assert signal.severity is FindingSeverity.MINOR
        assert signal.metrics["count"] == 3

    def test_five_times_is_major(self) -> None:
        [signal] = rules._check_repeated_clauses(self._text(5))
        assert signal.severity is FindingSeverity.MAJOR

    def test_short_clauses_are_ignored(self) -> None:
        """短分句（「他没说话」「我真傻」）重复是人类写作常态，《祝福》整篇靠它。"""
        assert rules._check_repeated_clauses(self._text(6, clause="我真傻真的")) == []

    def test_span_points_at_second_occurrence(self) -> None:
        """第一次是正常的，从第二次开始才多余——span 必须指向第二次。"""
        text = self._text(3)
        [signal] = rules._check_repeated_clauses(text)
        assert text[signal.span_start:signal.span_end] == self.CLAUSE
        assert signal.span_start == text.find(self.CLAUSE, 1)

    def test_number_of_signals_is_capped(self) -> None:
        """复读时成批的不同分句一起重复，全报会淹没其他 Finding。"""
        clauses = [_HAN_STREAM[i * 20:i * 20 + 10] for i in range(6)]
        text = "".join(f"{c}，" for _ in range(4) for c in clauses)
        assert len(rules._check_repeated_clauses(text)) == rules.MAX_REPEATED_CLAUSE_SIGNALS


# ============================================================================
# 规则 4：连续多句同一开头
# ============================================================================


class TestRepeatedOpening:
    def test_four_in_a_row_is_flagged_with_span(self) -> None:
        text = "雨停了。他知道对岸有人。他知道那人不会先开口。他知道这一趟躲不过。他知道自己会去。船动了。"
        [signal] = rules._check_repeated_openings(text)
        assert signal.severity is FindingSeverity.MINOR
        assert text[signal.span_start:signal.span_end].startswith("他知道对岸")
        assert text[signal.span_start:signal.span_end].endswith("他知道自己会去。")

    def test_deliberate_triple_is_allowed(self) -> None:
        """三连是正常的修辞。这句来自真实模型整章，写得好，不能报。"""
        text = "他沉下去。听不见岸。听不见船。听不见自己的心跳。水很冷。"
        assert rules._check_repeated_openings(text) == []

    def test_one_char_openings_do_not_count(self) -> None:
        """「好。」「嗯。」这种单字对白连着出现很正常，不参与比较。"""
        assert rules._check_repeated_openings("「好。」「好。」「好。」「好。」「好。」") == []

    def test_opening_quotes_are_skipped(self) -> None:
        """对白的开引号不算句首，否则「他知道」和「“他知道」会被当成不同开头。"""
        text = "「他知道的。」“他知道你来。”他知道一切。他知道结局。"
        assert len(rules._check_repeated_openings(text)) == 1


# ============================================================================
# 规则 5：套路句式密度
# ============================================================================


class TestTemplateDensity:
    #: 五种不同套路各一处。
    FIVE = (
        "她的眼中闪过一丝犹豫。",
        "他嘴角勾起一抹弧度。",
        "一股寒意从脚底升起。",
        "空气仿佛凝固了。",
        "他心中五味杂陈。",
    )

    def test_four_hits_do_not_fire(self) -> None:
        """人类作者偶尔用套话是正常的，手写网文反例里就有四处。"""
        assert rules._check_template_density("".join(self.FIVE[:4])) == []

    def test_five_hits_in_short_text_is_minor(self) -> None:
        [signal] = rules._check_template_density("".join(self.FIVE))
        assert signal.severity is FindingSeverity.MINOR
        # span 指向第一处套话本身。
        assert "".join(self.FIVE)[signal.span_start:signal.span_end] == "眼中闪过一丝"

    def test_five_hits_spread_over_long_chapter_do_not_fire(self) -> None:
        """次数够了但密度不够：长章天然多几处，不能只看次数。"""
        # 填充用真实模型整章（0 处套话）；汉字流去掉了标点，会凭空拼出跨句的「仿佛……一般」。
        filler = _read("model_chapter_e2e.txt") * 2
        step = len(filler) // 5
        text = "".join(sentence + filler[i * step:(i + 1) * step] for i, sentence in enumerate(self.FIVE))
        assert rules._han_count(text) > 5 * 1000 / rules.TEMPLATE_MINOR_DENSITY
        assert rules._check_template_density(text) == []

    def test_extreme_density_is_major(self) -> None:
        text = "".join(self.FIVE) * 2
        [signal] = rules._check_template_density(text)
        assert signal.severity is FindingSeverity.MAJOR

    def test_common_human_phrases_are_not_counted(self) -> None:
        """「深吸一口气」「不由得」「缓缓」在人类网文里同样高频，刻意不计。"""
        text = "他深吸一口气。她不由得笑了。门缓缓开了。他心中一凛。" * 4
        assert rules._check_template_density(text) == []

    @pytest.mark.parametrize("text", [
        "她向我诉说着往事。",  # 没有比喻词的「诉说」是正常叙述
        "他一抹嘴，站了起来。",  # 「一抹」是动作
        "时间还早，他停下来歇了歇。",  # 「时间」与「停」之间隔着逗号
        "不是我，是他。",  # 没有「而是」
    ])
    def test_normal_usages_are_not_templates(self, text: str) -> None:
        hits = [label for label, pattern in rules.TEMPLATE_PATTERNS if pattern.search(text)]
        assert hits == [], f"「{text}」被当成了套话：{hits}"

    def test_overlapping_matches_count_once(self) -> None:
        """「一股暖流涌上心头」同时命中两个模板，只能算一处，否则密度虚高。"""
        text = "一股暖流涌上心头。" * 5
        [signal] = rules._check_template_density(text)
        assert signal.metrics["count"] == 5


# ============================================================================
# 规则 6：段末总结腔
# ============================================================================


class TestSummaryEndings:
    def _chapter(self, endings: list[str], total: int = 20) -> str:
        paragraphs = []
        for i in range(total):
            body = _HAN_STREAM[i * 40:i * 40 + 30] + "。"
            if i < len(endings):
                body += endings[i]
            paragraphs.append(body)
        return "\n\n".join(paragraphs)

    def test_three_is_flagged(self) -> None:
        text = self._chapter(["这一刻，他终于放下了。", "或许，这就是命运。", "原来，一切早已注定。"])
        [signal] = rules._check_summary_endings(text)
        assert signal.severity is FindingSeverity.MINOR
        assert text[signal.span_start:signal.span_end] == "这一刻，他终于放下了。"

    def test_two_is_normal(self) -> None:
        text = self._chapter(["这一刻，他终于放下了。", "或许，这就是命运。"])
        assert rules._check_summary_endings(text) == []

    @pytest.mark.parametrize("ending", [
        "原来他早就走了。",  # 不带逗号：正常叙述
        "这就是那方印。",  # 真实模型整章里的句子，是在指认物件
        "今天才明白，我也在其中混了多年。",  # 鲁迅《狂人日记》
    ])
    def test_normal_endings_are_not_summaries(self, ending: str) -> None:
        text = self._chapter([ending] * 5)
        assert rules._check_summary_endings(text) == []

    def test_only_paragraph_final_sentence_counts(self) -> None:
        """段中的「这一刻，」不是收尾升华，不计。"""
        text = self._chapter(["这一刻，他站了起来。" + _HAN_STREAM[900:920] + "。"] * 5)
        assert rules._check_summary_endings(text) == []


# ============================================================================
# 统计层：StyleProfile 偏离
# ============================================================================


def _metric(actual: float, baseline: float, tolerance: float) -> dict:
    deviation = abs(actual - baseline) / max(abs(baseline), 1.0)
    return {"actual": actual, "baseline": baseline, "tolerance": tolerance,
            "deviation": deviation, "within_tolerance": deviation <= tolerance}


class TestProfileDeviation:
    def test_moderate_deviation_is_not_a_finding(self) -> None:
        """超出容差本身在同一作者的不同篇目之间天天发生，不转 Finding。"""
        metrics = {"sentence_length.mean": _metric(10 + 10 * 0.35 * 3.9, 10, 0.35)}
        assert metrics["sentence_length.mean"]["within_tolerance"] is False
        assert rules.profile_deviation_signals(metrics) == []

    def test_severe_deviation_becomes_one_minor(self) -> None:
        metrics = {
            "sentence_length.mean": _metric(10 + 10 * 0.35 * 4.5, 10, 0.35),
            "paragraph_length.mean": _metric(40 + 40 * 0.5 * 5, 40, 0.5),
            "vocabulary.richness": _metric(0.3, 0.3, 0.2),
        }
        [signal] = rules.profile_deviation_signals(metrics)
        assert signal.layer == "stats"
        assert signal.severity is FindingSeverity.MINOR
        # 两项合并成一条：它们高度相关，分开报会把同一个问题数成几条。
        assert "平均句长" in signal.evidence and "平均段长" in signal.evidence
        assert signal.span_start is None

    def test_dialogue_ratio_is_excluded(self) -> None:
        """对白占比由场景决定（吵架戏与独处戏），不是文风。"""
        metrics = {"syntax.dialogue_ratio": _metric(0.9, 0.1, 0.15)}
        assert rules.profile_deviation_signals(metrics) == []

    def test_same_author_other_half_is_clean(self) -> None:
        """用《故乡》前半蒸馏基线，后半比对：同一作者同一篇，不许出偏离整改项。"""
        paragraphs = _read("luxun_guxiang.txt").split("\n\n")
        half = len(paragraphs) // 2
        profile = distill_style_profile("\n\n".join(paragraphs[:half]))
        report = _detector().detect_ai_style(
            prose_draft="\n\n".join(paragraphs[half:]), style_profile=profile,
        ).output
        assert report.stats_skipped is False
        assert [s for s in report.signals if s.layer == "stats"] == []

    def test_severely_off_profile_prose_gets_a_stats_signal(self) -> None:
        paragraphs = _read("luxun_guxiang.txt").split("\n\n")
        profile = distill_style_profile("\n\n".join(paragraphs[: len(paragraphs) // 2]))
        loop = "她每天给朋友们打电话告诉他们她的进展和她的梦想，"
        report = _detector().detect_ai_style(prose_draft=loop * 40, style_profile=profile).output
        assert [s.rule_id for s in report.signals if s.layer == "stats"] == ["style_profile_deviation"]


# ============================================================================
# Agent 与报告
# ============================================================================


class TestDetectorReport:
    def test_rule_signals_run_without_style_profile(self) -> None:
        """这是本次修复的核心：没有基线时规则层的统计检查也要跑（规格 15.1）。

        此前这些指标只在 StyleProfile 比对里存在，没有基线时一项都不跑。
        """
        report = _detector().detect_ai_style(prose_draft=_read("ai_flavored_handwritten.txt")).output
        assert report.stats_skipped is True  # 统计层确实跳过了
        assert {s.rule_id for s in report.signals} >= {"template_phrase_density", "summary_endings"}
        assert all(s.layer == "rule" for s in report.signals)

    def test_any_blocker_or_major_counts_signals(self) -> None:
        """报告的「有无 major」必须与网关的 `ai_style_blockers` 同口径。"""
        report = _detector().detect_ai_style(prose_draft=_read("ai_flavored_handwritten.txt")).output
        assert report.rule_hits == []
        assert report.any_blocker_or_major() is True
        clean = _detector().detect_ai_style(prose_draft=_read("webnovel_handwritten.txt")).output
        assert clean.any_blocker_or_major() is False

    def test_report_round_trips_through_json(self) -> None:
        """适配器用 model_dump(mode="json") 交给节点，signals 必须能原样往返。"""
        report = _detector().detect_ai_style(prose_draft=_read("ai_flavored_handwritten.txt")).output
        again = AiStyleReport.model_validate(report.model_dump(mode="json"))
        assert again.signals == report.signals


# ============================================================================
# 节点与质量网关
# ============================================================================


class _RealDetectorPort:
    """用真检测器实现端口，走与生产相同的 model_dump(mode="json") 形状。"""

    def detect(self, *, prose_draft, job_id, node_name, style_profile=None):
        profile = StyleProfile.model_validate(style_profile) if style_profile else None
        envelope = _detector().detect_ai_style(
            prose_draft=prose_draft, job_id=job_id, node_name=node_name, style_profile=profile,
        )
        return envelope.output.model_dump(mode="json")


def _state(prose: str, **overrides) -> ChapterWorkflowState:
    defaults = {
        "job_id": "job-ai-style", "project_id": "p", "thread_id": "t", "chapter_id": "c",
        "prose_draft": prose, "revision_round": 1,
    }
    defaults.update(overrides)
    return ChapterWorkflowState(**defaults)


def _run_node(prose: str, **overrides) -> list[dict]:
    node = make_detect_ai_style(_RealDetectorPort(), CancellationRegistry())
    return node(_state(prose, **overrides)).get("findings", [])


class TestNodeConversion:
    def test_signals_become_flat_findings(self) -> None:
        findings = _run_node(_read("ai_flavored_handwritten.txt"))
        assert findings, "AI 腔样本没有产出任何 Finding"
        for finding in findings:
            assert finding["source_agent"] == "ai_style_detector"
            assert finding["category"] == "ai_style"
            # 统计型信号描述的是「写得平」，不是「写错了」。
            assert finding["finding_kind"] == "flat"
            assert finding["severity"] in {"minor", "major"}
            assert finding["suggestion"]
            assert finding["revision_round"] == 1
        descriptions = [f["description"] for f in findings]
        assert any(d.startswith("套话：") for d in descriptions)
        assert any(d.startswith("总结腔：") for d in descriptions)

    def test_finding_span_matches_the_text(self) -> None:
        """span 是修订 Agent 下手的位置，指错比不给更糟。"""
        prose = _read("ai_flavored_handwritten.txt")
        for finding in _run_node(prose):
            if finding["span_start"] is None:
                continue
            assert 0 <= finding["span_start"] < finding["span_end"] <= len(prose)

    def test_old_report_shape_without_signals_still_works(self) -> None:
        """测试替身与旧检查点里的报告没有 signals 键，节点不能因此崩。"""

        class _OldPort:
            def detect(self, **_: object) -> dict:
                return {"rule_hits": []}

        node = make_detect_ai_style(_OldPort(), CancellationRegistry())
        assert node(_state("李明走进房间。")).get("findings") == []

    def test_style_profile_deviation_reaches_findings(self) -> None:
        """有 StyleProfile 时，严重偏离也进 Findings——此前只进报告。"""
        paragraphs = _read("luxun_guxiang.txt").split("\n\n")
        profile = distill_style_profile("\n\n".join(paragraphs[: len(paragraphs) // 2]))
        loop = "她每天给朋友们打电话告诉他们她的进展和她的梦想，"
        findings = _run_node(loop * 40, style_profile=profile.model_dump(mode="json"))
        assert any(f["description"].startswith("风格偏离：") for f in findings)


class TestQualityGateOnNormalChapters:
    """新 Finding 不许让正常章节无法达标。"""

    @pytest.mark.parametrize("name", NORMAL_SAMPLES)
    def test_normal_chapter_still_meets_quality(self, name: str) -> None:
        findings = _run_node(_read(name))
        result = quality_gate_revision(_state(_read(name), findings=findings))
        assessment = QualityAssessment.model_validate(result["quality_assessment"])
        assert assessment.quality_met is True, assessment.details

    def test_minor_signals_alone_do_not_block(self) -> None:
        """只有 minor 的统计信号时仍然达标：它们是建议，不是门槛。"""
        findings = _run_node(_sentences_of([12, 13, 12, 11, 12, 13] * 8))
        assert findings and all(f["severity"] == "minor" for f in findings)
        result = quality_gate_revision(_state("x", findings=findings))
        assert QualityAssessment.model_validate(result["quality_assessment"]).quality_met is True

    def test_heavy_ai_flavor_blocks_quality_met(self) -> None:
        """与上一条配对：极端 AI 腔（套话 major）必须让本轮继续修订。"""
        prose = _read("ai_flavored_handwritten.txt")
        result = quality_gate_revision(_state(prose, findings=_run_node(prose)))
        assert "quality_assessment" not in result
        assert result["termination_reason"] is None
