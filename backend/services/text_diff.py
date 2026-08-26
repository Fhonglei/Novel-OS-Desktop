"""章节正文差异计算。

规格 7.5 与 18.1：diff 是**确定性任务**，必须用普通代码实现，不得做成
Agent；规格 25.1 不放宽项「所有 AI 修改先显示 diff」。规格 24.2 把
「diff 计算」列在单元测试层。

## 为什么放在后端而不是前端

用 Python 标准库 `difflib` 就够，前端做同样的事得新引一个 npm 依赖
（规格 9.10 要求精确锁版本，每引一个都要长期维护）。而且两个版本的正文
本来就在库里，服务端算完只回结构化结果，前端不必自己再持有一份算法。

## 为什么必须 autojunk=False

`SequenceMatcher` 默认开启 autojunk：序列长度超过 200 时，在第二个序列里
出现频率超过 1% 的元素被当作「垃圾」，不参与匹配。这个启发式是为源代码
行比对调的——那里重复元素多是空行和括号。按**字符**比对中文时，「的」
「了」「，」全部超过 1%。

实测样本是对白密集的中文正文（`'「你来了。」他说。' × 30`，270 字，
只把一处「你来了」改成「你终于来了」）：

    autojunk=True   → replace 2-270，删 268 字插 270 字
    autojunk=False  → insert 2-4，插 2 字

也就是说 autojunk 让 diff 变**粗**而不是变碎：两个字的插入被报成
「整段全变了」。用户看到整段标红，无法判断 AI 到底动了什么，
而这正是 diff 存在的意义。

注意这个退化只在重复度高的文本上出现——散文段落里改两个字，两种设置
结果相同（实测 222 字与 3375 字样本都只标 2 字）。但中文网文对白极其
规整，「他说」「她说」「你来了」高频重复正是常态，所以这不是理论风险。

代价是最坏情况的耗时：autojunk 本来就是为了压掉二次复杂度而存在的。
关掉它之后由 `CHAR_LEVEL_BUDGET` 兜住规模，见下。

## 两级比对

段落级先定位「哪几段变了」，只对配对上的改动段再做字符级比对。
直接对整章几千字做字符级比对是 O(n×m)，一次请求能跑到几百万次操作；
而实际要展示的信息只有「变了的那几段里具体哪几个字变了」。
"""

from __future__ import annotations

from difflib import SequenceMatcher

#: 单次字符级比对的规模上限（左右两段字符数之和）。
#:
#: 超过就退回整段替换，并在该行打上 `char_level_skipped`。
#:
#: 关掉 autojunk 后，高重复文本会走到二次复杂度。实测最坏样本
#: （`'的了一是' × n`，只改末尾四字）：
#:
#:     两侧各 2000 字 → 0.09 秒
#:     两侧各 4000 字 → 0.37 秒
#:     两侧各 8000 字 → 1.48 秒
#:
#: 8000 这个总量把最坏情况压在 0.4 秒以内。真实段落是 50–300 字，
#: 这条线基本只在「整章被当成一个段落」时才会碰到——而那种情况下
#: 逐字标红本身也没有可读性了。
CHAR_LEVEL_BUDGET = 8000

#: 段落配对的相似度下限。
#:
#: `SequenceMatcher` 的 replace 块只说「这 m 段被换成了那 n 段」，不说谁对谁。
#: 按位置配对后如果两段几乎无共同字符，逐字标红会把两段完全不同的话
#: 拆成一堆交错的红绿碎片，比整段「删掉旧的、加上新的」更难读。
#: 0.35 是经验阈值：中文改写常保留人名、地名与句式，同一段的改写基本在
#: 0.5 以上；完全不同的两段通常落在 0.2 以下。
PAIR_SIMILARITY_FLOOR = 0.35


class DiffSegment:
    """行内一小段。`op` 为 equal / insert / delete。"""

    __slots__ = ("op", "text")

    def __init__(self, op: str, text: str) -> None:
        self.op = op
        self.text = text

    def as_dict(self) -> dict[str, str]:
        return {"op": self.op, "text": self.text}


class DiffLine:
    """一段（一行）的比对结果。

    `left_line` / `right_line` 是 1 起的行号，与编辑器行号一致；
    纯新增的行没有左行号，纯删除的行没有右行号，所以两者都可为 None——
    用 0 或 -1 占位会让前端渲染出「第 0 段」这种不存在的位置。
    """

    __slots__ = ("op", "left_line", "right_line", "segments", "char_level_skipped")

    def __init__(
        self,
        op: str,
        left_line: int | None,
        right_line: int | None,
        segments: list[DiffSegment],
        char_level_skipped: bool = False,
    ) -> None:
        self.op = op
        self.left_line = left_line
        self.right_line = right_line
        self.segments = segments
        self.char_level_skipped = char_level_skipped

    def as_dict(self) -> dict[str, object]:
        return {
            "op": self.op,
            "left_line": self.left_line,
            "right_line": self.right_line,
            "segments": [segment.as_dict() for segment in self.segments],
            "char_level_skipped": self.char_level_skipped,
        }


class DiffResult:
    """整章比对结果。"""

    __slots__ = (
        "lines", "lines_added", "lines_removed", "lines_changed",
        "chars_inserted", "chars_deleted", "identical",
    )

    def __init__(self, lines: list[DiffLine]) -> None:
        self.lines = lines
        self.lines_added = sum(1 for line in lines if line.op == "insert")
        self.lines_removed = sum(1 for line in lines if line.op == "delete")
        self.lines_changed = sum(1 for line in lines if line.op == "replace")
        self.chars_inserted = sum(
            len(segment.text)
            for line in lines for segment in line.segments if segment.op == "insert"
        )
        self.chars_deleted = sum(
            len(segment.text)
            for line in lines for segment in line.segments if segment.op == "delete"
        )
        #: 「完全一致」单独给一个布尔量，不让前端拿三个计数去反推。
        #: 前端要显示的文案是「两个版本完全相同」，而不是「0 增 0 删 0 改」——
        #: 后者要用户自己做减法才知道结论。
        self.identical = not any(line.op != "equal" for line in lines)

    def as_dict(self) -> dict[str, object]:
        return {
            "lines": [line.as_dict() for line in self.lines],
            "lines_added": self.lines_added,
            "lines_removed": self.lines_removed,
            "lines_changed": self.lines_changed,
            "chars_inserted": self.chars_inserted,
            "chars_deleted": self.chars_deleted,
            "identical": self.identical,
        }


def _split_paragraphs(text: str) -> list[str]:
    """按换行切段。

    刻意不做「合并连续空行」「去首尾空白」之类的规整：diff 的用途是让用户
    确认「AI 到底改了什么」，任何预处理都会让展示出来的差异与实际存进
    数据库的正文不一致。空行本身也是排版的一部分。
    """
    if text == "":
        return []
    return text.split("\n")


def _char_segments(left: str, right: str) -> list[DiffSegment]:
    """字符级比对，输出 equal / delete / insert 三类段。

    合并相邻同类段：`SequenceMatcher` 可能把一处改动拆成多个相邻 opcode，
    逐个输出会让前端渲染出一串紧挨着的独立标记，视觉上像改了很多处。
    """
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    segments: list[DiffSegment] = []

    def push(op: str, text: str) -> None:
        if text == "":
            return
        if segments and segments[-1].op == op:
            segments[-1].text += text
            return
        segments.append(DiffSegment(op, text))

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            push("equal", left[i1:i2])
        elif tag == "delete":
            push("delete", left[i1:i2])
        elif tag == "insert":
            push("insert", right[j1:j2])
        else:
            # replace：先删后插。顺序固定为「删在前、插在后」，
            # 这样前端渲染出的「旧字删除线 + 新字下划线」阅读顺序稳定。
            push("delete", left[i1:i2])
            push("insert", right[j1:j2])
    return segments


def _pair_line(left_line: int, right_line: int, left: str, right: str) -> DiffLine:
    """一对改动段。够相似就逐字比，否则整段删+整段插。"""
    if len(left) + len(right) > CHAR_LEVEL_BUDGET:
        return DiffLine(
            "replace", left_line, right_line,
            [DiffSegment("delete", left), DiffSegment("insert", right)],
            char_level_skipped=True,
        )
    if SequenceMatcher(None, left, right, autojunk=False).ratio() < PAIR_SIMILARITY_FLOOR:
        return DiffLine(
            "replace", left_line, right_line,
            [DiffSegment("delete", left), DiffSegment("insert", right)],
        )
    return DiffLine("replace", left_line, right_line, _char_segments(left, right))


def diff_text(left_text: str, right_text: str) -> DiffResult:
    """两版正文的差异。左为旧版，右为新版。"""
    left_paragraphs = _split_paragraphs(left_text)
    right_paragraphs = _split_paragraphs(right_text)
    matcher = SequenceMatcher(None, left_paragraphs, right_paragraphs, autojunk=False)
    lines: list[DiffLine] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                text = left_paragraphs[i1 + offset]
                lines.append(DiffLine(
                    "equal", i1 + offset + 1, j1 + offset + 1,
                    [DiffSegment("equal", text)],
                ))
        elif tag == "delete":
            for index in range(i1, i2):
                lines.append(DiffLine(
                    "delete", index + 1, None,
                    [DiffSegment("delete", left_paragraphs[index])],
                ))
        elif tag == "insert":
            for index in range(j1, j2):
                lines.append(DiffLine(
                    "insert", None, index + 1,
                    [DiffSegment("insert", right_paragraphs[index])],
                ))
        else:
            # replace：m 段换成 n 段。按位置配对前 min(m, n) 段，
            # 多出来的那一侧作纯删除或纯新增。
            #
            # 按位置配对是有意的取舍：更聪明的做法是在两侧之间做相似度
            # 最优匹配，但那会让「改了第 2 段」在某些内容下被判成
            # 「删了第 2 段、加了第 3 段」——位置错乱比少一点精度更难理解。
            paired = min(i2 - i1, j2 - j1)
            for offset in range(paired):
                lines.append(_pair_line(
                    i1 + offset + 1, j1 + offset + 1,
                    left_paragraphs[i1 + offset], right_paragraphs[j1 + offset],
                ))
            for index in range(i1 + paired, i2):
                lines.append(DiffLine(
                    "delete", index + 1, None,
                    [DiffSegment("delete", left_paragraphs[index])],
                ))
            for index in range(j1 + paired, j2):
                lines.append(DiffLine(
                    "insert", None, index + 1,
                    [DiffSegment("insert", right_paragraphs[index])],
                ))

    return DiffResult(lines)


__all__ = [
    "CHAR_LEVEL_BUDGET",
    "PAIR_SIMILARITY_FLOOR",
    "DiffLine",
    "DiffResult",
    "DiffSegment",
    "diff_text",
]
