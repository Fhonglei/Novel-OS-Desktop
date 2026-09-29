"""AI 味检测 Agent（规格第 15 章、增补文档 3.1/3.2）。

ai_style_detector Agent 检测正文中的 AI 味特征：
- 规则层：硬编码词表扫描（"首先"、"总之"、"值得注意的是"等），以及
  `agents/ai_style_rules.py` 里不依赖基线的统计型检查（句长/段长均匀、
  逐字重复、句首重复、套路句式密度、段末总结腔，规格 15.1）
- 统计层：与 StyleProfile 比对，不存在时 stats_skipped=True + 原因；
  严重偏离转成一条整改项（同样在 `ai_style_rules.py`）
- 禁止模型层（硬约束 16）：ai_style_includes_model_layer 恒为 False

输入：
- prose_draft：待检测的正文初稿

输出：
- AiStyleReport：规则层命中 + 统计层状态（不含模型层）

硬约束：
1. 模型层不得实现（硬约束 16）
2. stats_skipped 时必须显式说明原因（硬约束 18）
"""

from __future__ import annotations

import json
import re
from typing import Any

from agents.ai_style_rules import profile_deviation_signals, scan_rule_signals
from agents.base import AgentExecutionResult, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.style_profile import StyleProfile
from schemas.writing import AiStyleReport, AiStyleRuleHit, FindingSeverity
from services.style_statistics import compare_style_profile
from utils.async_bridge import run_coroutine_sync

#: AI 味词表（规则层，硬编码）
#: 增补文档 3.2 列出的 15 个高频 AI 味词汇
#:
#: 第四列 `connective_only` 是**是否只在句首算问题**。
#:
#: ## 为什么必须有这一列
#:
#: 词表里有一半是中文正常用词，只有当它们**作为论述文连接词**出现时才是
#: AI 味。原先是无条件子串匹配，于是：
#:
#: - 「最后一盏灯灭了」「他最后看了一眼」「排在最后两个」→ 命中「最后」
#: - 「然后呢？」「然后你就该走了。」（对白）→ 命中「然后」
#: - 「事实上的掌权者」→ 命中「事实上」
#: - 「实际上手很快」→ 命中「实际上」
#: - 「可以说话了吗」→ 命中「可以说」（这条最糟：把对白判成 AI 味）
#: - 「首先生把门带上」→ 命中「首先」
#:
#: 一章三千字的正常小说能刷出几十条命中，而这些命中会进 Findings、
#: 进修订循环、并参与 `ai_style_blockers == 0` 的达标判定。噪声高到这个
#: 程度时，检测器的实际作用是**阻止达标**，不是发现问题——用户看到的是
#: 「明明写得没问题却一直过不了」，而且看不出根因在这张词表。
#:
#: 判定见 `_is_connective_position`：要求前面是句子边界或逗号、后面紧跟
#: 逗号。降噪**不许**靠从词表里删词实现——那会同时删掉真阳性，并且违反
#: 增补文档 3.2（这 15 个词是规格明列的）。
#:
#: 「综上所述」「值得注意的是」这类标 `False`：它们在小说正文里任何位置
#: 都是错的，不需要看位置。往这个集合里加常用词等于绕过位置判定，
#: 误报会立刻回来——`test_ai_style_scanner.py` 正面钉住了这个集合的内容。
AI_STYLE_PATTERNS: list[tuple[str, FindingSeverity, str, bool]] = [
    ("首先", FindingSeverity.MAJOR, "删除或改为场景描写开篇", True),
    ("其次", FindingSeverity.MAJOR, "删除或改为自然过渡", True),
    ("然后", FindingSeverity.MINOR, "减少使用，改为动作描写", True),
    ("最后", FindingSeverity.MINOR, "避免总结式结尾", True),
    ("总之", FindingSeverity.BLOCKER, "删除，小说不需要总结", True),
    ("综上所述", FindingSeverity.BLOCKER, "删除，小说不是论文", False),
    ("值得注意的是", FindingSeverity.BLOCKER, "删除，不要用说明文口吻", False),
    ("需要指出的是", FindingSeverity.BLOCKER, "删除，不要用说明文口吻", False),
    ("显而易见", FindingSeverity.MAJOR, "删除或改为角色视角的观察", False),
    ("毋庸置疑", FindingSeverity.MAJOR, "删除或改为角色的确信", False),
    ("不言而喻", FindingSeverity.MAJOR, "删除或通过场景展示", False),
    ("可以说", FindingSeverity.MAJOR, "删除，直接叙述即可", True),
    ("换句话说", FindingSeverity.MAJOR, "删除或改为角色对话", True),
    ("事实上", FindingSeverity.MINOR, "减少使用，改为具体事件", True),
    ("实际上", FindingSeverity.MINOR, "减少使用，改为具体事件", True),
]

#: 句子边界字符。命中词前面是这些字符（或文本开头）时，才算「起句」。
#:
#: 引号也算边界：对白第一句同样可以是论述文腔（「总之，我不去。」）。
#: 逗号也算：「他想了想，最后，还是走了」里的「最后」确实是连接词，
#: 而它前面是逗号不是句号。
_SENTENCE_BOUNDARIES = frozenset("。！？…\n\r　！？.!?；;：:「」『』\"'（）()，,")

#: 连接词后面紧跟的标点。**必须**跟这个，才算论述文连接词。
#:
#: 为什么用「后面跟逗号」这个正面特征，而不是列黑名单排除「后面跟什么算
#: 正常用法」：黑名单是在穷举中文里所有可能跟在这些词后面的成分，永远列不全。
#: 先前那版列了 28 个字符（数词、量词、助词、以及为「可以说说」补的「说」），
#: 仍然漏掉「首先生」「然后你就该走了」「实际上手很快」——每漏一个就是一条
#: 误报，而误报会阻止章节达标。
#:
#: 逗号是论述文连接词的真正标志：「首先，」「事实上，」「换句话说，」
#: 这些词充当连接词时后面一定停顿。自然用法则没有那个停顿
#: （「首先生」「事实上的掌权者」「最后一盏灯」）。
#:
#: 实测对比（见词表注释里列的那批句子）：黑名单版 3 条误报 1 条漏报，
#: 逗号版 0 误报 0 漏报，且对 prose_writer 的 AI 腔反例命中完全相同。
_CONNECTIVE_TRAILING_PUNCTUATION = ("，", ",", "、")


class AiStyleDetectorAgent(BaseAgent[AiStyleReport]):
    """AI 味检测 Agent。

    规则层（词表）+ 统计层骨架（StyleProfile 检查）。
    模型层不实现（硬约束 16）。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        super().__init__(
            agent_id="ai_style_detector",
            # `ai_style_detection` 而不是 `quality_reasoning`：后者不是
            # `CapabilitySlot` 的合法值。库里 `agents.ai_style_detector` 这一行
            # 写的是 `ai_style_detection`，而这个槽位刻意是**可选**槽位
            # （未绑定时降级运行并在 UI 明示，见 CLAUDE.md 能力槽位一节）。
            # 槽位名写错会让降级判断找不到对应绑定，本该「降级并说明」的路径
            # 变成按未知槽位处理。
            capability_slot="ai_style_detection",
            output_schema=AiStyleReport,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider

    def detect_ai_style(
        self,
        *,
        prose_draft: str,
        job_id: str | None = None,
        node_name: str | None = None,
        style_profile: StyleProfile | None = None,
    ):
        """执行 AI 味检测，返回 Envelope[AiStyleReport]。"""
        # 规则层：硬编码词表扫描（本地执行，不调用模型）
        rule_hits = self._scan_patterns(prose_draft)
        # 规则层的统计型检查：不依赖基线，所以无论有没有 StyleProfile 都跑
        # （规格 15.1 把它们列在规则层）。
        signals = scan_rule_signals(prose_draft)

        stats_summary: dict[str, Any] = {}
        if style_profile is None:
            stats_skipped = True
            stats_skip_reason = "无 StyleProfile 基线，未运行统计层。"
            style_deviation_status = "skipped"
            style_deviation = stats_skip_reason
        else:
            comparison = compare_style_profile(prose_draft, style_profile)
            stats_summary = comparison["metrics"]
            # 只把严重偏离转成整改项；「超出容差」本身在同一作者的不同篇目
            # 之间也天天发生，阈值理由见 PROFILE_DEVIATION_FACTOR。
            signals.extend(profile_deviation_signals(comparison["metrics"]))
            stats_skipped = False
            stats_skip_reason = ""
            style_deviation_status = "checked"
            style_deviation = (
                "正文统计全部在 StyleProfile 容许区间内。"
                if comparison["within_tolerance"]
                else f"正文有 {comparison['outside_tolerance_count']} 项统计指标超出容许区间。"
            )

        report = AiStyleReport(
            rule_hits=rule_hits,
            rules_skipped=False,
            signals=signals,
            stats_skipped=stats_skipped,
            stats_skip_reason=stats_skip_reason,
            stats_summary=stats_summary,
            style_deviation_status=style_deviation_status,
            style_deviation=style_deviation,
            model_layer_status="unavailable",
            model_layer_reason="E3 模型层未配置；本次仅运行本地规则层与统计层，未发起网络或 Provider 调用。",
            model_layer={},
        )

        # 模型层：禁止实现（硬约束 16）
        # ai_style_includes_model_layer 恒为 False（由 QualityAssessment 的校验器强制）

        # 包装成信封（本地检测不消耗 token，usage 为 0）
        from agents.envelope import AgentRunStatus
        from providers.base import TokenUsage

        return self._envelope(
            job_id=job_id,
            node_name=node_name,
            input_packet_hash=self._compute_input_hash({"prose_draft": prose_draft}),
            output=report,
            usage=TokenUsage(),  # 本地检测不消耗 token
            latency_ms=0,
            status=AgentRunStatus.OK,
            retry_count=0,
        )

    def _scan_patterns(self, text: str) -> list[AiStyleRuleHit]:
        """扫描硬编码词表，返回命中列表。

        实现在 `_PatternScanner`：那一层不依赖 provider，可以单独被测。
        这个方法保留是因为它已是本类的既有接口（有测试直接调它）。
        """
        return _PatternScanner.scan(text)

    def _execute(self, prompt: str, retry_count: int):
        """本 Agent 不调用模型，此方法不应被调用。"""
        raise NotImplementedError(
            "ai_style_detector 规则层是本地扫描，不调用模型。"
            "使用 detect_ai_style() 方法代替 run()。"
        )


def _is_connective_position(text: str, pos: int, pattern: str) -> bool:
    """判断这次命中是否处于「论述文连接词」的位置。

    两个条件都要满足：

    1. 前面是句子边界、逗号或文本开头 —— 否则它是句子成分
       （「他最后看了一眼」「排在最后两个」）。
    2. 后面紧跟逗号 —— 连接词一定带停顿（「首先，他……」）。
       没有停顿的是正常用法（「首先生」「最后一盏灯」「事实上的掌权者」
       「然后你就该走了」）。

    刻意用「前后各看一个字符」这种笨办法，不引分词库：分词器对小说文本
    （大量生僻人名、自造术语）的切分不可靠，而这里判错的代价不对称——
    漏报只是少一条建议，误报会进 Findings 并参与 `ai_style_blockers == 0`
    的达标判定，把一章没问题的稿子卡住。所以宁可漏，不可误。

    注意「综上所述」「显而易见」这类词走不到这里：它们在正文任何位置都是
    论述文腔，词表里标了 `connective_only=False`。
    """
    if pos > 0 and text[pos - 1] not in _SENTENCE_BOUNDARIES:
        return False

    tail = text[pos + len(pattern):]
    return bool(tail) and tail[0] in _CONNECTIVE_TRAILING_PUNCTUATION


class _PatternScanner:
    """把词表扫描单独拿出来，让它可以脱离 Agent 被测。

    Agent 的构造要 provider 与 model_id，而这一层是纯字符串处理、不碰模型。
    绑在 Agent 上会让「词表命中判定」这件事只能连着 FakeProvider 一起测。
    """

    @staticmethod
    def scan(text: str) -> list[AiStyleRuleHit]:
        hits: list[AiStyleRuleHit] = []
        for pattern, severity, suggestion, connective_only in AI_STYLE_PATTERNS:
            # 子串匹配（不是正则）
            offset = 0
            while True:
                pos = text.find(pattern, offset)
                if pos == -1:
                    break
                offset = pos + 1  # 先推进，后面的 continue 才不会死循环

                # 只在句首算问题的词，位置不对就跳过（理由见词表第四列的说明）。
                if connective_only and not _is_connective_position(text, pos, pattern):
                    continue

                # 提取前后文（最多 100 字）
                start = max(0, pos - 50)
                end = min(len(text), pos + len(pattern) + 50)
                matched_text = text[start:end]
                hits.append(
                    AiStyleRuleHit(
                        pattern=pattern,
                        match_type="substring",
                        severity=severity,
                        suggestion=suggestion,
                        matched_text=matched_text,
                        offset=pos,
                    )
                )

        return hits
