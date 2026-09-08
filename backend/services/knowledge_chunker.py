"""知识库文件的解析与切分。纯函数，不碰数据库、不碰磁盘。

规格依据：25.2（上传落盘位置）、23.1（错误说明发生了什么与怎么做）、
最高原则 14（向量库是可重建索引）、17（外部资料不自动进小说记忆）。

## 为什么单独一个模块

切分规则要能被逐条测试：一块超限时切成几块、块边界落在哪、CRLF 与 BOM 怎么
处理、超长无标点段落怎么办。这些都不需要数据库或文件系统，混进 service 里就
只能通过端点间接测。

## 单块必须能过 embedding 的输入上限

这是本模块存在的**主要**理由。一块超限时上游返回 413，而 413 在这条链上会
表现为「这份资料检索不到东西」——用户看到的是索引建好了、条数也对，
只有那一块悄悄是空的。

所以切分必须拿到上限并据此判断。上限来自
`EmbeddingModelView.max_input_tokens`（复用模型配置里的 context_window，
由用户填写）。**用户没填时不猜**：给一个保守的默认值并在返回里说明用的是
默认值，而不是假装知道。

## token 数是估算的，并且刻意估高

切分发生在调用之前，此刻拿不到上游的真实 token 数。所以按字符估算：

* 纯中文最坏情况约 1 字 = 1.43 token（cl100k 的中文表现，见模型验真那一节
  实测的 token/字 数据）。
* 取 1.6 作系数是**故意留余量**：估低会让一块实际超限（真 413），
  估高只是块切得比必要的小一点。这两种错误的代价完全不对称。

估算函数不引入 tiktoken：那要求本地有对应词表，而用户配的 embedding 模型
可能是任何词表。一个明确保守的字符系数比一个「看起来精确但用错词表」的
计算更可靠。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: 支持的扩展名 → 是否零新依赖。
#:
#: 只做 .txt 与 .md 是刻意的：两者用标准库就能读。docx / pdf / xlsx 各自需要
#: 新依赖（python-docx / pdfminer.six / openpyxl），要按规格 9.10 精确锁版本
#: 并说明选型理由，属独立一步。
SUPPORTED_FORMATS: tuple[str, ...] = ("txt", "md")

#: 单份文件的字节上限。20 MB 纯文本约等于一千万汉字，远超任何参考资料的
#: 合理体积；再大基本只有两种情况：用户传错了文件，或者有人在探边界。
#: 与归档服务的 MAX_MEMBER_BYTES 是同一类防线（解析用户文件是攻击面）。
MAX_FILE_BYTES = 20 * 1024 * 1024

#: 用户没填 max_input_tokens 时的保守默认。
#:
#: 512 是 embedding 模型里最小的常见上限档位。取最小值意味着：即使用户绑的
#: 是一个上限很小的模型，也不会因为我们猜大了而 413。代价是块偏多，
#: 而块多只影响检索粒度，不影响正确性。
DEFAULT_MAX_INPUT_TOKENS = 512

#: 每 token 折算多少字符（保守取小）。见模块文档「刻意估高」。
_CHARS_PER_TOKEN = 1 / 1.6

#: 切块目标利用率。不顶着上限切：上游对 token 的算法与我们的估算必然有差异，
#: 留 20% 余量比事后处理 413 便宜。
_TARGET_RATIO = 0.8

#: 相邻块的重叠字符数。
#:
#: 有重叠是因为切点会切断语义：一句话被切在两块中间时，两块各自都不完整，
#: 检索这句话就都命中不了。重叠让边界附近的内容在两块里都完整出现一次。
_OVERLAP_CHARS = 60


@dataclass(frozen=True)
class Chunk:
    """一个切块。只有偏移量，不带文本副本。

    偏移量口径是**纯字符串字符偏移量**，取文本时 `text[start:end]`。
    与 `revision_patches` 一致（A 块定过这条口径，那是选 CodeMirror 6 而不是
    Tiptap 的决定因素）。不引入第二种偏移量语义。
    """

    seq: int
    start: int
    end: int
    estimated_tokens: int

    @property
    def char_count(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ParsedDocument:
    """解析结果。"""

    text: str
    #: 去空白后的字符数。导入资料的体积，不是章节字数——章节走规格 29.3，还要排除标点。
    char_count: int
    #: 面向用户的说明。解析做了什么处理（去 BOM、统一换行）要说出来。
    notes: list[str]


class KnowledgeParseError(ValueError):
    """解析失败。消息是面向用户的中文（规格 23.1）。"""


def normalize_extension(filename: str) -> str:
    """取小写扩展名，不带点。没有扩展名时返回空串。"""
    _, _, ext = filename.rpartition(".")
    return ext.lower() if ext and ext != filename else ""


def parse_text_file(raw: bytes, *, filename: str) -> ParsedDocument:
    """把 .txt / .md 的字节解析成文本。

    Raises:
        KnowledgeParseError: 扩展名不支持、超过体积上限、或者解码不出来。
    """
    ext = normalize_extension(filename)
    if ext not in SUPPORTED_FORMATS:
        raise KnowledgeParseError(
            f"暂不支持 .{ext or '（无扩展名）'} 格式。"
            f"当前可导入：{'、'.join('.' + item for item in SUPPORTED_FORMATS)}。"
            "docx / pdf 需要新增解析依赖，属于后续一步。"
        )
    if len(raw) > MAX_FILE_BYTES:
        raise KnowledgeParseError(
            f"文件 {len(raw) / 1024 / 1024:.1f} MB，超过单份 "
            f"{MAX_FILE_BYTES // 1024 // 1024} MB 的上限。"
            "请拆成多份再导入。"
        )
    if not raw:
        raise KnowledgeParseError("这个文件是空的，没有可导入的内容。")

    notes: list[str] = []
    text, encoding = _decode(raw)
    if encoding != "utf-8":
        # 说出来而不是静默转码：如果猜错了编码，用户看到的是一堆乱码，
        # 而知道我们按哪种编码读的，他才能判断是不是猜错了。
        notes.append(f"按 {encoding} 解码（文件不是 UTF-8）。")

    if text.startswith("﻿"):
        text = text.lstrip("﻿")
        notes.append("已去掉文件开头的 BOM 标记。")

    # 统一换行。不统一的话 CRLF 会让每个换行多占一个字符，
    # 而偏移量是按字符算的——切块边界会与用户在编辑器里看到的位置差开。
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        notes.append("已把 CRLF 换行统一为 LF。")

    stripped = "".join(text.split())
    if not stripped:
        raise KnowledgeParseError("这个文件只有空白字符，没有可导入的内容。")

    return ParsedDocument(text=text, char_count=len(stripped), notes=notes)


def _decode(raw: bytes) -> tuple[str, str]:
    """按 UTF-8 优先、GB18030 兜底解码。

    只试这两个：项目面向中文写作，实际会遇到的非 UTF-8 文件几乎都是
    GB2312/GBK 系，而 GB18030 是那一族的超集。试一长串编码会让「猜错」
    的概率上升，而猜错的结果是一份乱码资料被安静地建进索引。
    """
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise KnowledgeParseError(
        "这个文件不是 UTF-8 也不是 GB18030 编码，无法读取。"
        "请用文本编辑器另存为 UTF-8 之后再导入。"
    )


def estimate_tokens(text: str) -> int:
    """按字符保守估算 token 数。见模块文档「刻意估高」。"""
    return int(len(text) * 1.6 + 0.999) if text else 0


@dataclass(frozen=True)
class ChunkPlan:
    """切分结果与它依据的参数。

    参数一起返回是为了让 UI 能解释「为什么切成了这么多块」——
    只给块数的话，用户没法判断是资料太长还是模型上限太小。
    """

    chunks: list[Chunk]
    max_input_tokens: int
    #: 上限是用户填的还是我们兜底的。兜底时 UI 要明示。
    limit_is_default: bool
    target_chars: int


def plan_chunks(text: str, *, max_input_tokens: int | None) -> ChunkPlan:
    """把全文切成不超过 embedding 输入上限的若干块。

    Args:
        text: 解析后的全文。
        max_input_tokens: 模型声明的最大输入 token 数。`None` 表示用户没填，
            此时用 `DEFAULT_MAX_INPUT_TOKENS` 并在结果里标出来。

    切分优先在段落边界（空行）断开，其次在句末标点，最后才硬切。
    硬切是兜底而不是常态：一段没有任何标点的两万字，仍然必须被切开，
    否则那一块必然 413。
    """
    limit_is_default = max_input_tokens is None or max_input_tokens <= 0
    limit = DEFAULT_MAX_INPUT_TOKENS if limit_is_default else int(max_input_tokens or 0)

    # 目标字符数：上限 × 利用率 × 每 token 折算字符。至少 1，避免 limit 极小时死循环。
    target_chars = max(1, int(limit * _TARGET_RATIO * _CHARS_PER_TOKEN))

    chunks: list[Chunk] = []
    if not text:
        return ChunkPlan(chunks, limit, limit_is_default, target_chars)

    cursor = 0
    seq = 0
    length = len(text)
    while cursor < length:
        end = min(cursor + target_chars, length)
        if end < length:
            end = _find_break(text, cursor, end)
        piece = text[cursor:end]
        chunks.append(Chunk(
            seq=seq,
            start=cursor,
            end=end,
            estimated_tokens=estimate_tokens(piece),
        ))
        seq += 1
        if end >= length:
            break
        # 重叠往回退一点，但不能退到上一块的起点之前，否则会原地打转。
        cursor = max(cursor + 1, end - _OVERLAP_CHARS)
    return ChunkPlan(chunks, limit, limit_is_default, target_chars)


#: 句末标点。中文优先——本项目面向中文写作，按英文句点找断点会在
#: 「第 3.5 章」这类地方误断。
_SENTENCE_END = re.compile(r"[。！？；…\n]")


def _find_break(text: str, start: int, hard_end: int) -> int:
    """在 `[start, hard_end]` 内找一个尽量靠后的语义断点。

    三级回退：段落空行 → 句末标点 → 硬切在 hard_end。
    只在后半段里找：断点太靠前会让块远小于目标，块数翻倍。
    """
    floor = start + (hard_end - start) // 2

    paragraph = text.rfind("\n\n", floor, hard_end)
    if paragraph != -1:
        return paragraph + 2

    best = -1
    for match in _SENTENCE_END.finditer(text, floor, hard_end):
        best = match.end()
    if best != -1:
        return best

    # 找不到任何断点就硬切。这不是失败——一段没有标点的长文本也必须能进索引。
    return hard_end
