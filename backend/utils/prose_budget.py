"""整章正文的输出额度：按目标字数换算成要申请的 Token 数。

写手与生成前预检共用这一份口径（规格 29.2 目标字数、3.3 模型输出上限）。
两处各算一遍的话，迟早会出现「预检放行、写的时候被拦」或者反过来。

## 为什么不再写死 8192

写死的 8192 与用户配的模型没有任何关系。模型上限填了 32000 也只申请 8192，
开着思考的模型把额度花在思考上，正文截在半路，整次作废——这是真实模型验收
一直卡住的那一步。额度应该跟着「这一章要写多长」走，模型上限只当天花板。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

#: 每个汉字（`[一-鿿]`，即目标字数的计数口径）折合多少正文 Token。
#:
#: ## 来源：现有估算器实测，不是拍的
#:
#: 目标字数只数汉字，不含标点、空格与换行；而模型输出的 Token 里这些都要算。
#: 用 `utils.tokens.HeuristicTokenEstimator`（全库的保守估算口径）测
#: `prompts/prose_writer/v1.md` 的正例正文（304 个汉字、14 段，对白偏多）：
#: `estimate_without_overhead` 得 391，即每汉字 1.286 Token。向上取到 1.3。
#: `test_prose_budget.py` 钉住「系数不低于该样本的实测值」，估算器或样本一改
#: 就会红，系数不会悄悄变成拍脑袋的数字。
TOKENS_PER_HAN_CHAR = 1.3

#: 正文余量：系数来自一段样本，换一种标点密度（长对白、省略号多）会偏高一些。
#: 宁可多申请一点（多出来的不计费），不要因为少一成额度把结尾截掉。
BODY_TOKEN_MARGIN = 0.15

#: 思考预留。开思考的模型会把思考 Token 计入同一个输出上限，2026-10-08 那轮
#: 验收里思考把 8192 的额度整份吃掉、正文一个字没写。所以预留取原来的整份额度：
#: 即使思考与原先一样多，正文也还有完整的空间。思考强度由作者在模型配置里定
#: （原则 15、16），代码不替作者关思考，只在额度上让出这一份。
THINKING_TOKEN_RESERVE = 8192

#: 没有目标字数时的偏好值，与改造前的行为一致。
DEFAULT_PROSE_TOKENS = 8192


@dataclass(frozen=True)
class ProseTokenBudget:
    """一次整章写作的额度测算结果。"""

    #: 目标上限字数（目标 ×（1+容差）），没有目标字数时为 None。
    upper_words: int | None
    #: 正文本身估计需要的 Token（含余量，不含思考预留）。
    body_tokens: int
    #: 交给 `_output_tokens` 的偏好值：正文 + 思考预留。
    preferred_tokens: int


def tokens_for_words(words: int) -> int:
    """把汉字数换算成正文 Token（含余量），向上取整。"""
    return math.ceil(max(0, words) * TOKENS_PER_HAN_CHAR * (1 + BODY_TOKEN_MARGIN))


def upper_word_limit(target_words: int | None, tolerance: float | None) -> int | None:
    """目标上限字数；与写手终验的区间上界同一算法（`int(target * (1 + tolerance))`）。"""
    if not target_words or target_words <= 0:
        return None
    ratio = tolerance if tolerance is not None and 0 <= tolerance < 1 else 0.0
    return int(target_words * (1 + ratio))


def prose_token_budget(target_words: int | None, tolerance: float | None) -> ProseTokenBudget:
    """按目标字数测算整章额度。没有目标字数时保持改造前的 8192。"""
    upper = upper_word_limit(target_words, tolerance)
    if upper is None:
        return ProseTokenBudget(upper_words=None, body_tokens=DEFAULT_PROSE_TOKENS,
                                preferred_tokens=DEFAULT_PROSE_TOKENS)
    body = tokens_for_words(upper)
    return ProseTokenBudget(upper_words=upper, body_tokens=body,
                            preferred_tokens=body + THINKING_TOKEN_RESERVE)


def ceiling_shortfall_message(
    budget: ProseTokenBudget, target_words: int | None, model_ceiling: int | None
) -> str | None:
    """模型声明的上限连正文都放不下时的中文说明；放得下或未声明上限返回 None。

    只拿正文本身比，不含思考预留：上限够正文、不够正文加预留时照常发请求
    （作者可能已经关了思考），只在调用处记一条日志。未声明上限时不猜
    （那一列可空，猜一个数与写死无异），同样返回 None。
    """
    if budget.upper_words is None or not model_ceiling or model_ceiling <= 0:
        return None
    if model_ceiling >= budget.body_tokens:
        return None
    return (
        f"本章目标 {target_words} 字（上限 {budget.upper_words} 字），正文估计需要约 "
        f"{budget.body_tokens} 个输出 Token，而写手绑定的模型声明的输出上限只有 "
        f"{model_ceiling}，整章一次写不完，已在发请求之前停止。可以给正文写手换一个"
        "输出上限更高的模型，或调低本章的目标字数后重试。"
    )
