"""旧稿分章器：把一份 TXT / Markdown 旧文切成卷与章（规格 5.3、29.1 第 2 步 c）。

## 这个模块只做纯计算

输入是字节或字符串，输出是数据结构。不读库、不写库、不调模型——所以能
在「预览」与「确认写入」两处各跑一遍并得到同一个结果（写入端靠
`fingerprint` 比对这件事，见 `manuscript_import_service`）。

## 识别哪些标题

一行被认作标题，必须同时满足「长得像标题」与「短」：

- 章：`第十二章 标题`、`第12章`、`第一百零三章`、`第１２章`（全角数字）、
  `第十二回`、`Chapter 3: 标题`
- 卷：`第一卷 标题`、`第二部`、`第三集`、`卷一 标题`、`Volume 2` / `Book 2` / `Part 2`；
  同一行里「第一卷 第一章 标题」两者都认
- 特殊章：序章 / 序幕 / 序言 / 序 / 楔子 / 引子 / 引言 / 前言、尾声 / 终章 / 后序、
  番外（番外一、番外篇）/ 外传，以及作者的话一类（完本感言、上架感言、作者的话、
  写在前面、写在最后、后记、请假条）
- Markdown：`#` 标题里的内容按上面的规则认；若整份文件里一个带编号的标题都没有，
  才退回「最常出现的那一级 `#` 标题就是章」

「短」的判据是整行不超过 50 个字、且不含句号分号——正文里「第三章的时候他……」
这种句子会被长度与标点挡掉。代价是标题本身超过 50 字的会被当成正文，
预览里会表现为上一章「疑似过长」，用户能看见。

## 为什么不照标题里的章号入库

入库时的章节号一律按顺序从项目现有最大章号往后排（章节号在全书连续唯一，
`UNIQUE(project_id, chapter_number)`）。标题里识别到的章号只用来**诊断**：
跳号、重复、倒退都报出来，但不据此改动任何东西——旧稿里的章号错误是作者
自己的数据，替他「修正」只会让他对不上原文。
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from dataclasses import dataclass, field
from typing import Literal

from database.state_manager import count_chinese_words

# ============================================================================
# 编码
# ============================================================================

#: 单份文件的字节上限。20 MB 约六七百万汉字，远超任何一部网文单文件的体量。
#: 与知识库 `MAX_FILE_BYTES` 同一个数：解析用户文件是攻击面，要有上限。
MAX_MANUSCRIPT_BYTES = 20 * 1024 * 1024

#: 一次最多切出多少段。五千章已经是超长篇的量级，再多基本是标题误识别
#: （例如每一行都被当成了标题），这时应该让用户看原文而不是建五千个空章。
MAX_SEGMENTS = 5000


class ManuscriptFormatError(ValueError):
    """文件读不出来或切不出东西。信息是给用户看的中文（规格 23.1）。"""


@dataclass(frozen=True)
class DecodedManuscript:
    text: str
    #: 实际按哪种编码读的，原样告诉用户——猜错了他才知道是编码的问题。
    encoding: str
    notes: list[str] = field(default_factory=list)


def decode_manuscript(raw: bytes) -> DecodedManuscript:
    """把上传的字节解码成文本。

    顺序：BOM（UTF-8 / UTF-16）→ UTF-8 → GB18030。

    GB18030 是 GB2312 / GBK 的超集，中文 txt 里非 UTF-8 的几乎都是这一族，
    所以只试这一个兜底。多试几种编码会让「猜错却解码成功」的概率上升，
    而猜错的后果是几十章乱码被安静地写进卷章树。
    """
    if not raw:
        raise ManuscriptFormatError("这个文件是空的，没有可导入的内容。")
    if len(raw) > MAX_MANUSCRIPT_BYTES:
        raise ManuscriptFormatError(
            f"文件 {len(raw) / 1024 / 1024:.1f} MB，超过单份 "
            f"{MAX_MANUSCRIPT_BYTES // 1024 // 1024} MB 的上限。请拆成几份分别导入。"
        )

    notes: list[str] = []
    text: str | None = None
    encoding = ""

    if raw.startswith(b"\xef\xbb\xbf"):
        text, encoding = _strict(raw[3:], "utf-8"), "UTF-8（带 BOM）"
    elif raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        # Windows 记事本「另存为 Unicode」存的就是带 BOM 的 UTF-16。
        text, encoding = _strict(raw, "utf-16"), "UTF-16"
    else:
        if b"\x00" in raw:
            # 没有 UTF-16 的 BOM 却含 NUL 字节：基本是 Word、压缩包之类的二进制。
            raise ManuscriptFormatError(
                "这个文件看起来不是纯文本（含二进制内容），可能是 Word 文档或压缩包。"
                "请先在原软件里「另存为」TXT（UTF-8）或 Markdown，再导入。"
            )
        for candidate, label in (("utf-8", "UTF-8"), ("gb18030", "GBK / GB18030")):
            try:
                text, encoding = raw.decode(candidate), label
                break
            except UnicodeDecodeError:
                continue

    if text is None:
        raise ManuscriptFormatError(
            "这个文件既不是 UTF-8，也不是 GBK / GB18030 编码，无法读取。"
            "请用记事本或其他文本编辑器打开，另存为「UTF-8」编码后再导入。"
        )
    if encoding.startswith("GBK"):
        notes.append("文件不是 UTF-8，已按 GBK / GB18030 读取。若预览里是乱码，请另存为 UTF-8 再导入。")

    text = text.lstrip("﻿")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ManuscriptFormatError("这个文件只有空白字符，没有可导入的内容。")
    return DecodedManuscript(text=text, encoding=encoding, notes=notes)


def _strict(raw: bytes, codec: str) -> str:
    try:
        return raw.decode(codec)
    except UnicodeDecodeError as exc:
        raise ManuscriptFormatError(
            f"文件开头标着 {codec.upper()} 编码，但内容里有无法按这种编码读取的字节"
            f"（第 {exc.start} 字节附近）。文件可能已经损坏，或是被别的软件改过编码。"
            "请用文本编辑器打开确认内容正常后，另存为 UTF-8 再导入。"
        ) from exc


# ============================================================================
# 中文数字
# ============================================================================

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "壹": 1, "二": 2, "两": 2, "贰": 2, "三": 3, "叁": 3,
    "四": 4, "肆": 4, "五": 5, "伍": 5, "六": 6, "陆": 6, "七": 7, "柒": 7,
    "八": 8, "捌": 8, "九": 9, "玖": 9,
}
_CN_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}


def parse_chinese_number(raw: str) -> int | None:
    """「一百零三」→ 103，「十二」→ 12，「一零三」→ 103，「12」→ 12。认不出返回 None。

    两种写法都常见：带单位的（一百零三）与逐位的（一〇三）。没有任何单位字
    时按逐位读。
    """
    text = raw.strip()
    if not text:
        return None
    if text.isascii():
        return int(text) if text.isdigit() else None
    if any(ch.isascii() for ch in text):
        return None  # 「1百」这类混写不猜
    if not any(ch in _CN_UNITS or ch == "万" for ch in text):
        if all(ch in _CN_DIGITS for ch in text):
            return int("".join(str(_CN_DIGITS[ch]) for ch in text))
        return None

    total = section = number = 0
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            # 「十二」省略了前面的「一」。
            section += (number or (1 if unit == 10 else 0)) * unit
            number = 0
        elif ch == "万":
            total += (section + number) * 10_000
            section = number = 0
        else:
            return None
    return total + section + number


_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def _parse_roman(raw: str) -> int | None:
    text = raw.lower()
    if not text or any(ch not in _ROMAN for ch in text):
        return None
    total = 0
    for index, ch in enumerate(text):
        value = _ROMAN[ch]
        if index + 1 < len(text) and _ROMAN[text[index + 1]] > value:
            total -= value
        else:
            total += value
    return total


# ============================================================================
# 标题识别
# ============================================================================

SegmentKind = Literal["chapter", "prologue", "epilogue", "extra", "note", "preface", "heading"]

#: 这两类默认不导入：前言多是书名、简介、作者信息；作者的话不是故事正文。
#: 默认值只是预览里复选框的初始状态，用户可以改。
DEFAULT_EXCLUDED_KINDS: frozenset[str] = frozenset({"preface", "note"})

_NUM = r"[0-9零〇一二两三四五六七八九十百千万壹贰叁肆伍陆柒捌玖拾佰仟]+"
_SEP_CHARS = " \t　:：、.．·-—_|｜"

_CHAPTER_RE = re.compile(rf"^第\s*(?P<num>{_NUM})\s*[章回](?P<rest>.*)$")
_VOLUME_RE = re.compile(rf"^第\s*(?P<num>{_NUM})\s*[卷部集册](?P<rest>.*)$")
_VOLUME_ALT_RE = re.compile(rf"^卷\s*(?P<num>{_NUM})(?P<rest>(?:[{re.escape(_SEP_CHARS)}].*)?)$")
_EN_CHAPTER_RE = re.compile(r"^chapter\s*(?P<num>\d+|[ivxlcdm]+)\b(?P<rest>.*)$", re.IGNORECASE)
_EN_VOLUME_RE = re.compile(
    r"^(?:volume|vol\.|book|part)\s*(?P<num>\d+|[ivxlcdm]+)\b(?P<rest>.*)$", re.IGNORECASE
)

#: 特殊章的开头词 → 类别。长词在前：「序章」必须先于「序」匹配。
_SPECIAL_WORDS: list[tuple[str, SegmentKind]] = sorted(
    [
        ("序章", "prologue"), ("序幕", "prologue"), ("序言", "prologue"), ("序", "prologue"),
        ("楔子", "prologue"), ("引子", "prologue"), ("引言", "prologue"), ("前言", "prologue"),
        ("尾声", "epilogue"), ("终章", "epilogue"), ("后序", "epilogue"),
        ("番外篇", "extra"), ("番外", "extra"), ("外传", "extra"),
        ("完本感言", "note"), ("上架感言", "note"), ("作者的话", "note"),
        ("写在前面", "note"), ("写在最后", "note"), ("后记", "note"), ("请假条", "note"),
    ],
    key=lambda item: -len(item[0]),
)

_MD_HEADING_RE = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<inner>.*?)\s*#*\s*$")

#: 标题行的长度上限（字符）。见模块文档「短」的判据。
MAX_HEADING_CHARS = 50
#: 特殊章更短：「后记」「序」这些词开头的正文句子很常见。
MAX_SPECIAL_HEADING_CHARS = 30

#: 全角数字与字母 → 半角。逐字映射，长度不变。
_FULLWIDTH = str.maketrans(
    {chr(code): chr(code - 0xFEE0) for code in range(0xFF10, 0xFF1A)}
    | {chr(code): chr(code - 0xFEE0) for code in range(0xFF21, 0xFF3B)}
    | {chr(code): chr(code - 0xFEE0) for code in range(0xFF41, 0xFF5B)}
)

_DECORATION = "=＝*~～─━-—_#·•★☆◆◇"
_BRACKET_PAIRS = (("【", "】"), ("[", "]"), ("〔", "〕"), ("「", "」"), ("『", "』"))


@dataclass(frozen=True)
class _Hit:
    """一行识别出的标题。一行可能同时是卷和章（「第一卷 第一章 风起」）。"""

    kind: SegmentKind
    heading: str
    title: str
    number: int | None = None
    is_volume: bool = False


def _clean_heading_text(line: str) -> str:
    """去掉标题行两侧的空白、装饰线与成对括号。"""
    text = line.strip().strip("　\xa0﻿").strip()
    if text.startswith("**") and text.endswith("**") and len(text) > 4:
        text = text[2:-2].strip()
    stripped = text.lstrip(_DECORATION + " 　")
    if stripped != text:
        # 只在开头也有装饰时才剥结尾：「第一章 风起——」的破折号可能是标题的一部分。
        text = stripped.rstrip(_DECORATION + " 　")
    for left, right in _BRACKET_PAIRS:
        if text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
            break
    return text


def _title_part(rest: str) -> str:
    return rest.strip().lstrip(_SEP_CHARS).strip()


def _plausible(text: str, title: str, *, limit: int) -> bool:
    """「像标题」的否决条件：太长，或带句号分号（那是一句话）。"""
    if len(text) > limit:
        return False
    return not any(mark in title for mark in "。；;")


def _match_chapter(text: str) -> _Hit | None:
    normalized = text.translate(_FULLWIDTH)
    match = _CHAPTER_RE.match(normalized)
    if match is not None:
        rest = text[match.start("rest"):]
        if normalized[match.start("rest") - 1] == "回" and rest.startswith("合"):
            return None  # 「第一回合」是比赛术语，不是章回体标题
        title = _title_part(rest)
        if not _plausible(text, title, limit=MAX_HEADING_CHARS):
            return None
        return _Hit(
            kind="chapter",
            heading=text,
            title=title,
            number=parse_chinese_number(match.group("num")),
        )
    match = _EN_CHAPTER_RE.match(normalized)
    if match is not None:
        raw_num = match.group("num")
        number = int(raw_num) if raw_num.isdigit() else _parse_roman(raw_num)
        title = _title_part(text[match.start("rest"):])
        if number is None or not _plausible(text, title, limit=MAX_HEADING_CHARS):
            return None
        return _Hit(kind="chapter", heading=text, title=title, number=number)
    return None


def _match_special(text: str) -> _Hit | None:
    for word, kind in _SPECIAL_WORDS:
        if not text.startswith(word):
            continue
        rest = text[len(word):]
        number: int | None = None
        if kind == "extra":
            # 「番外一」「番外2」：编号紧跟在词后面。
            num_match = re.match(rf"^\s*(?P<num>{_NUM})", rest.translate(_FULLWIDTH))
            if num_match is not None:
                number = parse_chinese_number(num_match.group("num"))
                rest = rest[num_match.end():]
        if rest and rest[0] not in _SEP_CHARS + "　" and len(word) < 2:
            # 单字的「序」后面必须跟分隔符：「序列」「序号」是普通词。
            return None
        if rest and rest[0] not in _SEP_CHARS + "　" and number is None and kind != "extra":
            # 「楔子血夜」这种直接连写也常见，但「后记得……」「前言不搭后语」不是标题。
            # 这里用长度兜：连写时整行必须很短。
            if len(text) > 12:
                return None
        title = _title_part(rest)
        if not _plausible(text, title, limit=MAX_SPECIAL_HEADING_CHARS):
            return None
        return _Hit(kind=kind, heading=text, title=text, number=number)
    return None


def _match_volume(text: str) -> list[_Hit] | None:
    normalized = text.translate(_FULLWIDTH)
    for pattern in (_VOLUME_RE, _VOLUME_ALT_RE, _EN_VOLUME_RE):
        match = pattern.match(normalized)
        if match is None:
            continue
        raw_num = match.group("num")
        if pattern is _EN_VOLUME_RE:
            number = int(raw_num) if raw_num.isdigit() else _parse_roman(raw_num)
        else:
            number = parse_chinese_number(raw_num)
        rest = text[match.start("rest"):]
        rest_clean = _title_part(rest)
        # 「第一卷 第一章 风起」：卷与章写在同一行。
        chapter = _match_chapter(rest_clean) if rest_clean else None
        if chapter is not None:
            volume_heading = text[: match.start("rest")].strip()
            return [
                _Hit(kind="heading", heading=volume_heading, title="", number=number, is_volume=True),
                chapter,
            ]
        if number is None or not _plausible(text, rest_clean, limit=MAX_HEADING_CHARS):
            return None
        return [_Hit(kind="heading", heading=text, title=rest_clean, number=number, is_volume=True)]
    return None


def _classify(text: str) -> list[_Hit] | None:
    """把一行（已剥装饰）认成标题。认不出返回 None。"""
    if not text:
        return None
    volume = _match_volume(text)
    if volume is not None:
        return volume
    chapter = _match_chapter(text)
    if chapter is not None:
        return [chapter]
    special = _match_special(text)
    if special is not None:
        return [special]
    return None


# ============================================================================
# 切分
# ============================================================================


@dataclass(frozen=True)
class SplitIssue:
    code: str
    severity: Literal["warning", "info"]
    message: str


@dataclass
class VolumeSegment:
    index: int
    heading: str
    title: str
    number: int | None
    line: int


@dataclass
class ChapterSegment:
    index: int
    kind: SegmentKind
    #: 原文里的标题行（剥掉装饰后）。前言没有标题行，为 None。
    heading: str | None
    #: 入库用的标题（卷章树显示为「第 N 章 {title}」，所以不含章号）。
    title: str
    #: 标题里识别到的章号。只作诊断，不决定入库章号。
    detected_number: int | None
    volume_index: int | None
    #: 标题行在原文里的行号（从 1 起）；前言是正文第一行。
    line: int
    body: str
    word_count: int = 0
    issues: list[SplitIssue] = field(default_factory=list)

    @property
    def default_included(self) -> bool:
        return self.kind not in DEFAULT_EXCLUDED_KINDS


@dataclass
class SplitResult:
    chapters: list[ChapterSegment]
    volumes: list[VolumeSegment]
    issues: list[SplitIssue]
    #: 识别方式：带编号的标题 / Markdown 标题级别 / 没识别到。
    heading_style: Literal["numbered", "markdown", "none"]


#: 过短阈值（字）。低于它多半是标题误识别、请假条或只有一句话的占位。
SHORT_CHAPTER_WORDS = 200
#: 过长的下限（字）。实际阈值取 max(本值, 中位数 × 3)。
LONG_CHAPTER_FLOOR = 10_000
LONG_CHAPTER_MEDIAN_RATIO = 3

_KIND_LABELS = {
    "chapter": "章", "prologue": "序章", "epilogue": "尾声", "extra": "番外",
    "note": "作者的话", "preface": "前言", "heading": "章",
}


def _md_heading(line: str) -> tuple[int, str] | None:
    match = _MD_HEADING_RE.match(line.strip())
    if match is None:
        return None
    return len(match.group("hashes")), match.group("inner").strip()


def _looks_like_markdown(lines: list[str]) -> bool:
    return sum(1 for line in lines if _md_heading(line) is not None) >= 2


def _generic_markdown_levels(lines: list[str]) -> tuple[int | None, int | None]:
    """没有任何带编号标题时，决定哪一级 `#` 是章、哪一级是卷。

    章 = 出现次数最多的那一级（并列取更深的一级：`# 书名` 只出现一次，不是章）。
    卷 = 比章浅、且至少出现两次的最深一级。只出现一次的浅层标题多是书名，
    不当卷——否则一个 `# 书名` 会凭空多出一卷。
    """
    counts: dict[int, int] = {}
    for line in lines:
        heading = _md_heading(line)
        if heading is not None and heading[1]:
            counts[heading[0]] = counts.get(heading[0], 0) + 1
    if not counts:
        return None, None
    chapter_level = max(counts, key=lambda level: (counts[level], level))
    shallower = [level for level in counts if level < chapter_level and counts[level] >= 2]
    return chapter_level, (max(shallower) if shallower else None)


def split_manuscript(text: str, *, markdown: bool | None = None) -> SplitResult:
    """把全文切成卷与章。

    Args:
        markdown: 是否按 Markdown 解析。None 表示按内容判断（至少两行 `#` 标题）。
            无论是否 Markdown，`# 第一章` 这种带编号的标题都认；这个开关只决定
            「没有编号的 `## 标题`」算不算章。
    """
    lines = text.split("\n")
    if markdown is None:
        markdown = _looks_like_markdown(lines)

    hits_by_line: dict[int, list[_Hit]] = {}
    for number, line in enumerate(lines):
        md = _md_heading(line) if markdown else None
        candidate = md[1] if md is not None else line
        hits = _classify(_clean_heading_text(candidate))
        if hits is not None:
            hits_by_line[number] = hits

    heading_style: Literal["numbered", "markdown", "none"] = "numbered" if hits_by_line else "none"
    if not hits_by_line and markdown:
        chapter_level, volume_level = _generic_markdown_levels(lines)
        for number, line in enumerate(lines):
            md = _md_heading(line)
            if md is None or not md[1]:
                continue
            level, inner = md
            inner = _clean_heading_text(inner)
            if level == chapter_level:
                hits_by_line[number] = [_Hit(kind="heading", heading=inner, title=inner)]
            elif level == volume_level:
                hits_by_line[number] = [
                    _Hit(kind="heading", heading=inner, title=inner, is_volume=True)
                ]
        if hits_by_line:
            heading_style = "markdown"

    volumes: list[VolumeSegment] = []
    segments: list[ChapterSegment] = []
    issues: list[SplitIssue] = []

    current: dict = {"kind": "preface", "heading": None, "title": "前言（第一个标题之前的文字）",
                     "number": None, "volume": None, "line": 1, "body": []}

    def close() -> None:
        body = _trim_blank_lines(current["body"])
        if current["kind"] == "preface" and not body.strip():
            return
        segments.append(
            ChapterSegment(
                index=len(segments),
                kind=current["kind"],
                heading=current["heading"],
                title=current["title"],
                detected_number=current["number"],
                volume_index=current["volume"],
                line=current["line"],
                body=body,
                word_count=count_chinese_words(body),
            )
        )

    volume_index: int | None = None
    for number, line in enumerate(lines):
        hits = hits_by_line.get(number)
        if hits is None:
            current["body"].append(line)
            continue
        for hit in hits:
            close()
            if hit.is_volume:
                volume_index = len(volumes)
                volumes.append(
                    VolumeSegment(
                        index=volume_index,
                        heading=hit.heading,
                        title=hit.title or hit.heading,
                        number=hit.number,
                        line=number + 1,
                    )
                )
                current = {"kind": "preface", "heading": None,
                           "title": f"{hit.title or hit.heading}（卷首文字）",
                           "number": None, "volume": volume_index, "line": number + 2, "body": []}
            else:
                kind: SegmentKind = "chapter" if hit.kind == "heading" else hit.kind
                current = {"kind": kind, "heading": hit.heading,
                           "title": hit.title or hit.heading, "number": hit.number,
                           "volume": volume_index, "line": number + 1, "body": []}
    close()

    segments = _collapse_repeated_headings(segments, issues)
    if len(segments) > MAX_SEGMENTS:
        raise ManuscriptFormatError(
            f"切出了 {len(segments)} 段，超过单次 {MAX_SEGMENTS} 段的上限。"
            "多半是某种行被误认成了标题；请检查原文，或拆成几份分别导入。"
        )
    for index, segment in enumerate(segments):
        segment.index = index

    if not segments:
        raise ManuscriptFormatError("没有切出任何内容：文件里只有卷标题，没有正文。")

    if heading_style == "none":
        # 整份文件成了一段「前言」。改成一章，并把原因说清。
        only = segments[0]
        only.kind = "chapter"
        only.title = "未识别到章节标题的全文"
        issues.append(
            SplitIssue(
                code="no_headings",
                severity="warning",
                message=(
                    "没有识别到任何章节标题，整份文件会成为一章。能识别的标题形如"
                    "「第十二章 标题」「第12章」「Chapter 3」「序章」「楔子」「番外」，"
                    "或 Markdown 的 # 标题；标题要独占一行且不超过 50 字。"
                ),
            )
        )

    if heading_style != "none" and all(s.kind in DEFAULT_EXCLUDED_KINDS for s in segments):
        issues.append(
            SplitIssue(
                code="no_chapters",
                severity="warning",
                message="只识别到卷标题或作者的话，没有识别到章节标题。请确认原文的章节标题格式。",
            )
        )

    _check_numbering(segments, issues)
    _check_lengths(segments)
    _check_duplicates(segments)
    for segment in segments:
        if segment.kind == "preface":
            segment.issues.append(SplitIssue(
                "preface", "info",
                "这是标题之前的文字（多为书名、简介、作者信息或卷首语），默认不导入。",
            ))
        elif segment.kind == "note":
            segment.issues.append(SplitIssue(
                "author_note", "info", "看起来是作者的话，不是故事正文，默认不导入。",
            ))

    return SplitResult(chapters=segments, volumes=volumes, issues=issues, heading_style=heading_style)


def _trim_blank_lines(lines: list[str]) -> str:
    """去掉首尾空行，保留正文内部的格式（段首缩进、空行分段都不动）。"""
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(line.rstrip() for line in lines[start:end])


def _collapse_repeated_headings(
    segments: list[ChapterSegment], issues: list[SplitIssue]
) -> list[ChapterSegment]:
    """「第一章 风起」紧接着又一行「第一章 风起」：合并成一章。

    不少网站导出的 txt 把标题写两遍（一遍目录式、一遍正文式）。不合并的话
    每章前面都会多出一个只有标题的空章。
    """
    result: list[ChapterSegment] = []
    merged = 0
    for index, segment in enumerate(segments):
        following = segments[index + 1] if index + 1 < len(segments) else None
        if (
            segment.heading is not None
            and not segment.body.strip()
            and following is not None
            and following.heading == segment.heading
            and following.volume_index == segment.volume_index
        ):
            merged += 1
            continue
        result.append(segment)
    if merged:
        issues.append(SplitIssue(
            "repeated_heading", "info",
            f"有 {merged} 处标题紧接着重复写了两遍，已各自合并为一章。",
        ))
    return result


def _check_numbering(segments: list[ChapterSegment], issues: list[SplitIssue]) -> None:
    """章号跳号、重复、倒退。只看带编号的正文章，序章番外不参与。"""
    previous: ChapterSegment | None = None
    restarted = False
    for segment in segments:
        if segment.kind != "chapter" or segment.detected_number is None:
            continue
        current = segment.detected_number
        if previous is not None and previous.detected_number is not None:
            last = previous.detected_number
            crossed_volume = segment.volume_index != previous.volume_index
            if crossed_volume and current <= 1:
                restarted = True
            elif current == last:
                segment.issues.append(SplitIssue(
                    "number_duplicate", "warning",
                    f"章号重复：与上一章同为第 {current} 章（原文第 {previous.line} 行）。",
                ))
            elif current > last + 1:
                missing = current - last - 1
                segment.issues.append(SplitIssue(
                    "number_gap", "warning",
                    f"章号跳号：上一章是第 {last} 章，这一章是第 {current} 章，中间缺了 {missing} 章。",
                ))
            elif current < last:
                segment.issues.append(SplitIssue(
                    "number_backward", "warning",
                    f"章号倒退：上一章是第 {last} 章，这一章是第 {current} 章。",
                ))
        previous = segment
    if restarted:
        issues.append(SplitIssue(
            "number_restart", "info",
            "原文每卷的章号从 1 重新开始。导入后章节号按全书连续编排。",
        ))


def _check_lengths(segments: list[ChapterSegment]) -> None:
    story = [s.word_count for s in segments if s.kind == "chapter" and s.word_count > 0]
    median = statistics.median(story) if story else 0
    long_threshold = max(LONG_CHAPTER_FLOOR, int(median * LONG_CHAPTER_MEDIAN_RATIO))
    for segment in segments:
        if segment.kind in DEFAULT_EXCLUDED_KINDS:
            continue
        if not segment.body.strip():
            segment.issues.append(SplitIssue(
                "empty", "warning",
                "只有标题没有正文。导入后是一个空章节（保持「计划中」状态）。",
            ))
        elif segment.word_count < SHORT_CHAPTER_WORDS and segment.kind == "chapter":
            segment.issues.append(SplitIssue(
                "too_short", "warning",
                f"只有 {segment.word_count} 字，疑似过短：可能是标题误识别、请假条或占位章。",
            ))
        elif segment.word_count > long_threshold:
            segment.issues.append(SplitIssue(
                "too_long", "warning",
                f"{segment.word_count} 字，疑似过长（其余章中位数约 {int(median)} 字）："
                "可能有章节标题没被识别出来，中间几章被并进了这一章。",
            ))


def _check_duplicates(segments: list[ChapterSegment]) -> None:
    """正文完全相同的两段：多半是重复粘贴。"""
    seen: dict[str, ChapterSegment] = {}
    for segment in segments:
        body = segment.body.strip()
        if len(body) < 50:
            continue
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        earlier = seen.get(digest)
        if earlier is not None:
            segment.issues.append(SplitIssue(
                "duplicate_content", "warning",
                f"正文与第 {earlier.index + 1} 段（{earlier.title}）完全相同，可能重复粘贴了。",
            ))
        else:
            seen[digest] = segment


def fingerprint(result: SplitResult) -> str:
    """切分结果的指纹。预览与写入各算一次，对不上就拒绝写入。

    只算会落库的东西（类别、标题、归属卷、正文）。诊断文案改了措辞
    不该让用户的预览作废。
    """
    payload = {
        "volumes": [volume.title for volume in result.volumes],
        "chapters": [
            [segment.kind, segment.title, segment.volume_index, segment.body]
            for segment in result.chapters
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


def kind_label(kind: str) -> str:
    return _KIND_LABELS.get(kind, "章")


def excerpt(body: str, *, max_lines: int = 3, max_chars: int = 160) -> str:
    """每章开头几行，给预览看「切得对不对」。"""
    picked: list[str] = []
    for line in body.split("\n"):
        stripped = line.strip().strip("　")
        if stripped:
            picked.append(stripped)
        if len(picked) >= max_lines:
            break
    text = "\n".join(picked)
    return text if len(text) <= max_chars else text[:max_chars] + "……"
