"""token 估算。

规格依据：
- 第 11.3 节：ContextPacket 的每个 section 有 token_count，整体有 total_tokens。
- 第 11.4 节：每个能力槽位可单独配置上下文预算上限，超预算时裁剪。
- 第 3.4 节：模型上下文长度不足时，Context Builder 必须压缩上下文或阻止任务。

## 为什么是估算而不是精确计数

精确的 token 数只有模型自己的 tokenizer 知道，而本项目拿不到它：

1. **不能加 tokenizer 依赖。** CrewAI 的依赖树里确实有 `tokenizers`，
   但用它需要下载具体模型的词表文件 —— 那是联网行为，且要求先知道用哪个
   模型。规格最高原则 15 禁止硬编码模型，所以「先知道模型再算 token」
   在 Context Builder 这一层根本不成立。
2. **不能调 Provider 的计数接口。** Anthropic 有
   `POST /v1/messages/count_tokens`，但它要联网、要 API Key、有延迟。
   裁剪是个循环过程（丢一段、重算、再判断），把网络调用放进这个循环
   会让一次上下文组装变成几十次 HTTP 请求。测试也会因此依赖真实 Key，
   违反规格 24.1。
3. **精确值对裁剪决策的边际价值很低。** 裁剪只需要判断「是否超预算」
   与「丢掉这段能省多少」。差几个百分点不改变丢哪一段的结论。

## 因此：刻意高估

估算偏高的后果是多裁一点上下文（少注入一条低权重 Lorebook）。
估算偏低的后果是溢出模型窗口，请求直接失败，用户拿到一个
看不懂的上游报错 —— 后者严重得多。

所以本模块的所有系数都往高的方向取，并有测试断言这个方向。

## 可替换

`TokenEstimator` 是协议。Phase 7 若要在正式生成路径上换成精确计数
（例如启动生成前调一次 `count_tokens` 校准），实现这个协议注入即可，
Context Builder 不用改。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Protocol, runtime_checkable

#: 估算器版本。写进 ContextPacket 的 builder_version，
#: 让「为什么同一段文本这次算出来不一样」可追溯。
#: 改动任何系数都必须同时改这个值。
ESTIMATOR_VERSION = "heuristic-1"

# ============================================================================
# 系数
#
# 这些数字是保守上界，不是实测均值。取值理由见各自注释。
# ============================================================================

#: CJK 表意文字：每字符按 1 个 token 算。
#:
#: 主流 BPE 词表对常用汉字大多是 1 token，部分常用二字词会合并成 1 个
#: token（那样实际更少），生僻字可能拆成 2 到 3 个 byte-level token
#: （那样实际更多）。取 1.0 是个折中偏保守的选择：小说正文以常用字为主，
#: 但人名、法宝名、自造术语里生僻字不少。
CJK_TOKENS_PER_CHAR = 1.0

#: 拉丁字母与数字：约 4 个字符 1 个 token，这里取 3.5 以偏高。
#:
#: 英文的经验值是 ~4 字符/token，但上下文里的 ASCII 大多是标识符
#: （asset_id、字段名、JSON 结构），碎片化程度高于自然英文，
#: 实际 token 更多。
LATIN_CHARS_PER_TOKEN = 3.5

#: 其他字符（标点、符号、emoji、假名、韩文…）：每字符 1 个 token。
#:
#: emoji 在 byte-level BPE 下常是 2 到 4 个 token，但小说正文里极少见，
#: 不为它把整体系数抬高；标点在多数词表里是 1 token 或与相邻词合并。
OTHER_TOKENS_PER_CHAR = 1.0

#: 每段文本的固定开销：换行、分隔符、消息结构。
#:
#: 一段内容进入 prompt 时会带上标题、分隔线之类的包装。
#: 给每段留固定余量，避免「很多小段」的情况下总量被低估。
PER_SECTION_OVERHEAD = 8

_CJK_RANGES = (
    (0x4E00, 0x9FFF),    # CJK 统一表意文字
    (0x3400, 0x4DBF),    # 扩展 A
    (0x20000, 0x2A6DF),  # 扩展 B
    (0xF900, 0xFAFF),    # 兼容表意文字
    (0x3000, 0x303F),    # CJK 符号与标点（。、「」等）
    (0xFF00, 0xFFEF),    # 全角字符
)

_LATIN_PATTERN = re.compile(r"[A-Za-z0-9]")


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)


@runtime_checkable
class TokenEstimator(Protocol):
    """token 估算协议。

    Context Builder 只依赖这个协议，不依赖具体实现 ——
    这样换成精确计数时不用改 Builder。
    """

    @property
    def version(self) -> str:
        """估算器版本标识，写进 ContextPacket 的 builder_version。"""
        ...

    def estimate(self, text: str) -> int:
        """估算一段文本的 token 数。必须是确定性的：同样输入同样输出。"""
        ...


class HeuristicTokenEstimator:
    """按字符类别加权的估算器。

    确定性、无外部依赖、无网络。所有系数刻意偏高，见模块文档。
    """

    def __init__(
        self,
        *,
        cjk_per_char: float = CJK_TOKENS_PER_CHAR,
        latin_chars_per_token: float = LATIN_CHARS_PER_TOKEN,
        other_per_char: float = OTHER_TOKENS_PER_CHAR,
        section_overhead: int = PER_SECTION_OVERHEAD,
    ) -> None:
        if latin_chars_per_token <= 0:
            raise ValueError("latin_chars_per_token 必须为正数。")
        self._cjk_per_char = cjk_per_char
        self._latin_chars_per_token = latin_chars_per_token
        self._other_per_char = other_per_char
        self._section_overhead = section_overhead

    @property
    def version(self) -> str:
        return ESTIMATOR_VERSION

    def estimate(self, text: str) -> int:
        """估算 token 数。

        空串返回 0 —— 不加固定开销。没有内容的 section 不该占预算，
        否则「过滤掉空 section」和「保留空 section」会得到不同的总量。
        """
        if not text:
            return 0

        cjk = 0
        latin = 0
        other = 0

        for char in text:
            if char.isspace():
                # 空白不单独计费：它几乎总是与相邻 token 合并。
                # 但也不完全忽略 —— 大量连续空白会被计入 other，
                # 见下方对制表符与连续换行的处理。
                if char in ("\n", "\t"):
                    other += 1
                continue
            if _is_cjk(char):
                cjk += 1
            elif _LATIN_PATTERN.match(char):
                latin += 1
            else:
                other += 1

        estimate = (
            cjk * self._cjk_per_char
            + latin / self._latin_chars_per_token
            + other * self._other_per_char
        )

        # 向上取整而非四舍五入：预算判定要偏保守。
        return int(estimate) + (1 if estimate % 1 else 0) + self._section_overhead

    def estimate_without_overhead(self, text: str) -> int:
        """不含每段固定开销的估算。

        用于在一段内部做尾部截断时反推「保留多少字符能落在目标 token 内」
        —— 那时开销已经算过一次，不该重复计入。
        """
        if not text:
            return 0
        return max(0, self.estimate(text) - self._section_overhead)

    def truncate_to_budget(self, text: str, max_tokens: int) -> tuple[str, int]:
        """把文本尾部截断到不超过 max_tokens，返回 (截断后文本, 估算 token)。

        **保留尾部而非开头。** 规格 11.2 第 9 项写的是
        「滚动摘要 + 最近 N 章原文**尾部**」—— 越靠近当前章的内容越相关，
        所以砍掉的应该是最早的部分。

        实现用二分而不是逐字符累加：估算函数对整串调用一次是 O(n)，
        逐字符累加会退化成 O(n²)，在几万字的正文上明显变慢。
        """
        if max_tokens <= 0:
            return "", 0
        if self.estimate(text) <= max_tokens:
            return text, self.estimate(text)

        # 二分找「保留最后 k 个字符」的最大可行 k。
        low, high = 0, len(text)
        best_k = 0
        while low <= high:
            mid = (low + high) // 2
            if self.estimate(text[len(text) - mid :]) <= max_tokens:
                best_k = mid
                low = mid + 1
            else:
                high = mid - 1

        if best_k == 0:
            return "", 0

        kept = text[len(text) - best_k :]
        return kept, self.estimate(kept)


#: 默认估算器。Context Builder 不传时用它。
DEFAULT_ESTIMATOR = HeuristicTokenEstimator()


def estimate_tokens(text: str) -> int:
    """便捷函数：用默认估算器估算。"""
    return DEFAULT_ESTIMATOR.estimate(text)


def describe_char_mix(text: str) -> dict[str, int]:
    """统计字符类别分布。

    仅用于排查「为什么这段的估算这么高」，不参与业务逻辑。
    **不返回原文**，只返回计数 —— 规格 19.3 禁止日志出现完整正文。
    """
    counts = {"cjk": 0, "latin": 0, "other": 0, "whitespace": 0}
    for char in text:
        if char.isspace():
            counts["whitespace"] += 1
        elif _is_cjk(char):
            counts["cjk"] += 1
        elif _LATIN_PATTERN.match(char):
            counts["latin"] += 1
        else:
            counts["other"] += 1
    counts["total_chars"] = len(text)
    counts["categories"] = len(
        [k for k in ("cjk", "latin", "other") if counts[k] > 0]
    )
    return counts


def normalize_for_hash(text: str) -> str:
    """哈希前的文本归一化。

    统一换行符与 Unicode 形态，让同一份内容在不同来源（用户粘贴、
    文件导入、数据库往返）下算出同一个 content_hash。

    不做大小写折叠、不去空白：那些是有意义的内容差异。
    """
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", unified)
