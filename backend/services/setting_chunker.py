"""把一份设定文档切成「一次抽取一块」的若干块。纯函数，不碰数据库与磁盘。

规格依据：5.2（设定整理链路）、23.1（中文错误说清怎么做）、
最高原则 12、13、17（抽取产物只能是待确认提案）。

## 为什么不复用 `knowledge_chunker.plan_chunks`

两者的切分目标完全相反，共用一个会同时做坏两件事：

* 知识库切块是为了**过 embedding 的输入上限**（512 token 档位下目标只有
  几百字符），块小无害，只影响检索粒度。
* 设定抽取切块是为了**让一次模型调用看到一个完整的语义单元**。块小会
  直接产出错误的设定：一份文明档案被切成两半，模型对着后半段抽出一条
  只有「死亡观、宗教、科技路线」的「人类」，对着前半段又抽出一条只有
  「起源星球、生物结构」的「人类」——用户拿到两条同名残缺提案，
  得自己合并。而合并是这条链路本来要替他省掉的事。

所以这里的切分单位是**标题小节**，不是字符窗口。

## 为什么按标题层级递归，而不是固定切某一级

实测用户的设定文档（四份，59KB–258KB）层级分布差异很大：一份是
`##` 十节、一份是 `##` 三十余节、还有一份在 `###` 上才展开。固定切 `##`
会让其中一份的每块过大、另一份过碎。

递归的规则是：**一节连同它的正文能装下就整块给出，装不下才往下一级拆**。
这样层级深浅由文档自己决定，不由我们猜。

## 为什么每块都带标题面包屑

`### 1.1 宇宙的六纪` 单独喂给模型，「六纪」是什么范畴的东西就丢了——
它的上一级是 `## 一、宇宙物理规则`。面包屑把这条路径原样带上，
模型才知道自己在读什么。

不把父级正文也带上：那会让父节的内容在每个子块里重复出现一次，
同一条设定被抽出 N 遍。

## 硬上限与目标值分开

目标值是「最好不超过」，硬上限是「绝不超过」。一节在两者之间时**保持完整**
不再拆——理由见上面那段：宁可一次调用多送两千字，也不要产出残缺的同名提案。
只有超过硬上限的节才会被继续拆，拆不动了（无子标题）才按段落硬切。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: 目标块大小（字符）。超过它会尝试往下一级标题拆。
#:
#: 3000 字符是对着用户四份真实设定文档量出来的：按 `##` 切开后，
#: 单节的中位数在 2000 字符上下。取 3000 让绝大多数小节保持完整，
#: 又不至于把一个上万字的长节整块送出去。
DEFAULT_TARGET_CHARS = 3000

#: 硬上限（字符）。超过它必须拆，即使拆点不理想。
#:
#: 取目标值的两倍。这个倍数不是任意的：它是「宁可多送两千字，
#: 也不要把一个完整档案切两半」这个取舍的量化——两倍以内保持完整，
#: 超过两倍说明这一节确实是个复合结构，拆开反而更准。
DEFAULT_HARD_CHARS = DEFAULT_TARGET_CHARS * 2

#: 一块最少要有多少字符才值得调一次模型。
#:
#: 低于它的块直接并入下一块。索引表、只有一行的过渡节、`---` 分隔符
#: 各自成块的话，每块都要花一次模型调用去换一个「这里没有设定」。
MIN_CHUNK_CHARS = 80

#: ATX 标题行。只认 `#` 开头这一种。
#:
#: 不支持 Setext（`===` / `---` 下划线式标题）：`---` 在设定文档里被大量
#: 用作分隔线（用户四份文档全都在用），把它当标题下划线会把上一段正文
#: 的最后一行误判成标题，切点就全错了。
_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")

#: 段落硬切时的句末标点。与 `knowledge_chunker._SENTENCE_END` 同一套口径。
_SENTENCE_END = re.compile(r"[。！？；…\n]")


@dataclass(frozen=True)
class SettingChunk:
    """一个待抽取的块。

    ## 为什么这里带文本副本，而 `knowledge_chunker.Chunk` 只带偏移量

    知识库的块要落库，几百块各存一份文本会让库里有两份全文（迁移 016
    写了这条理由）。设定抽取的块是**一次性的**：算出来、送去抽取、丢掉。
    带上文本省掉调用方在每处都要重算一次切片，而且面包屑本来就不是
    原文的连续片段——它拼在文本前面，没有对应的偏移量可存。

    落库时存的是偏移量（见迁移 020 的 `setting_import_chunks`），
    文本每次从源文重算。
    """

    seq: int
    #: 标题路径，从最外层到本块所属的那一级。文档开头没有标题的部分是空列表。
    heading_path: tuple[str, ...]
    start: int
    end: int
    #: 送给模型的文本：面包屑 + 原文片段。
    text: str
    #: 这一块是不是因为超硬上限、又没有更深的标题，只能按段落硬切出来的。
    #:
    #: 逐块带出来而不是只给总数：硬切块的抽取结果更可能残缺（一份档案被切
    #: 两半），界面要标出**具体哪几块**让用户优先复核。曾经想按「同一面包屑
    #: 出现多次」反推，那是在猜一件本模块内部已经确知的事，而且遇到
    #: 「两个同名小节」就会误判。
    was_force_split: bool = False

    @property
    def char_count(self) -> int:
        return self.end - self.start

    @property
    def label(self) -> str:
        """给用户看的一行标识。

        面包屑用 ` › ` 连接而不是 `/`：设定标题里出现 `/` 的概率不低
        （用户文档里就有「边界清晰 / 中速 / 不可复制」这样的写法），
        用 `/` 拼出来会看不出哪一层是标题、哪一层是标题里的内容。
        """
        if not self.heading_path:
            return "（文档开头，标题之前）"
        return " › ".join(self.heading_path)


@dataclass(frozen=True)
class SettingChunkPlan:
    """切分结果与它依据的参数。

    参数一起返回，是为了让界面能解释「为什么切成了这么多块」。用户看到
    「33 块 = 33 次模型调用」时的第一个问题一定是「能不能少点」，
    而回答那个问题需要知道目标值是多少。
    """

    chunks: list[SettingChunk] = field(default_factory=list)
    target_chars: int = DEFAULT_TARGET_CHARS
    hard_chars: int = DEFAULT_HARD_CHARS
    #: 有多少块是因为超过硬上限、又没有更深的标题，只能按段落硬切的。
    #: 界面上要提示这几块的抽取结果更可能残缺。
    force_split_count: int = 0


@dataclass
class _Section:
    """标题树的一个节点。构造期用，不对外。"""

    level: int
    title: str
    #: 本节正文（不含子节）在全文中的区间。
    body_start: int
    body_end: int
    #: 本节整体（含子节）在全文中的区间。
    span_start: int
    span_end: int
    children: list["_Section"] = field(default_factory=list)


def plan_setting_chunks(
    text: str,
    *,
    target_chars: int = DEFAULT_TARGET_CHARS,
    hard_chars: int | None = None,
) -> SettingChunkPlan:
    """把一份设定文档切成若干待抽取块。

    Args:
        text: 文档全文（已统一换行）。
        target_chars: 目标块大小，超过它会尝试往下一级标题拆。
        hard_chars: 硬上限，`None` 时取 `target_chars` 的两倍。

    返回的块按文档顺序排列，`seq` 从 0 起连续。
    """
    target = max(int(target_chars), MIN_CHUNK_CHARS)
    hard = max(int(hard_chars), target) if hard_chars is not None else target * 2

    if not text.strip():
        return SettingChunkPlan(target_chars=target, hard_chars=hard)

    preamble, roots = _parse_sections(text)

    pieces: list[tuple[tuple[str, ...], int, int, bool]] = []
    if preamble is not None:
        # 文档开头那段没有标题，但它常常是全文最重要的部分——用户四份文档
        # 里有两份把「三条不可动摇的地基」「三变量」写在第一个标题之前。
        # 当成噪音跳过会漏掉全书的地基设定。
        pieces.extend(_split_range(text, (), preamble[0], preamble[1], target, hard))
    for root in roots:
        pieces.extend(_emit(text, root, (), target, hard))

    merged = _merge_tiny(pieces)

    chunks: list[SettingChunk] = []
    forced = 0
    for seq, (path, start, end, was_forced) in enumerate(merged):
        if was_forced:
            forced += 1
        chunks.append(SettingChunk(
            seq=seq,
            heading_path=path,
            start=start,
            end=end,
            text=_compose(text, path, start, end),
            was_force_split=was_forced,
        ))
    return SettingChunkPlan(
        chunks=chunks,
        target_chars=target,
        hard_chars=hard,
        force_split_count=forced,
    )


def _compose(text: str, path: tuple[str, ...], start: int, end: int) -> str:
    """拼出送给模型的文本：面包屑一行，然后原文。

    面包屑写成「所属层级：A › B」而不是伪造成 markdown 标题：伪造标题会
    让模型把它当成原文的一部分，可能抽出一条名为「一、宇宙物理规则」的设定。
    加一句自然语言前缀，它就只是上下文说明。
    """
    body = text[start:end]
    if not path:
        return body
    return f"所属层级：{' › '.join(path)}\n\n{body}"


def _parse_sections(
    text: str,
) -> tuple[tuple[int, int] | None, list[_Section]]:
    """把全文解析成标题树。返回 (开头无标题段的区间, 顶层节点列表)。"""
    headings: list[tuple[int, int, int, str]] = []  # (level, line_start, body_start, title)
    offset = 0
    in_fence = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        # 代码围栏里的 `#` 不是标题。设定文档里出现代码块的概率不高，
        # 但一旦出现（例如贴了一段 YAML 模板），把注释行当标题会把切点
        # 挪到围栏中间，切出语法都不完整的块。
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            offset += len(line)
            continue
        if not in_fence:
            match = _HEADING.match(line.rstrip("\n"))
            if match is not None:
                headings.append((
                    len(match.group(1)),
                    offset,
                    offset + len(line),
                    match.group(2).strip(),
                ))
        offset += len(line)

    if not headings:
        return (0, len(text)), []

    first_start = headings[0][1]
    preamble = (0, first_start) if text[:first_start].strip() else None

    roots: list[_Section] = []
    stack: list[_Section] = []
    for index, (level, line_start, body_start, title) in enumerate(headings):
        span_end = headings[index + 1][1] if index + 1 < len(headings) else len(text)
        # 本节正文到下一个**任意级别**标题为止；子节的内容归子节。
        body_end = span_end
        for later_level, later_start, _, _ in headings[index + 1:]:
            body_end = later_start
            break
        node = _Section(
            level=level,
            title=title,
            body_start=body_start,
            body_end=body_end,
            span_start=line_start,
            span_end=span_end,
        )
        # 出栈到父级。同级或更浅的都不是父级。
        while stack and stack[-1].level >= level:
            stack.pop()
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        stack.append(node)

    # 每个节点的 span_end 要覆盖它全部子孙。上面按「下一个标题」算的
    # span_end 只覆盖到第一个子节，不修正的话父节的区间是空的。
    for root in roots:
        _fix_spans(root, len(text))
    return preamble, roots


def _fix_spans(node: _Section, document_end: int) -> int:
    """自底向上把 span_end 修正为覆盖全部子孙。返回本节的真实 end。"""
    end = node.body_end
    for child in node.children:
        end = max(end, _fix_spans(child, document_end))
    node.span_end = max(node.span_end, end)
    return node.span_end


def _emit(
    text: str,
    node: _Section,
    parent_path: tuple[str, ...],
    target: int,
    hard: int,
) -> list[tuple[tuple[str, ...], int, int, bool]]:
    """产出一个节点对应的块。装得下就整块，装不下才往下拆。"""
    path = parent_path + (node.title,)
    size = node.span_end - node.span_start

    # 目标值与硬上限之间：保持完整。见模块文档最后一段。
    if size <= hard or not node.children:
        if size <= hard:
            return [(path, node.span_start, node.span_end, False)]
        # 超硬上限又没有子标题：只能按段落硬切。
        return _split_range(text, path, node.span_start, node.span_end, target, hard)

    # 超硬上限且有子标题：本节自己的正文（标题行 + 子节之前那段）单独一块，
    # 然后逐个子节递归。
    pieces: list[tuple[tuple[str, ...], int, int, bool]] = []
    own_end = node.children[0].span_start
    if text[node.span_start:own_end].strip():
        pieces.append((path, node.span_start, own_end, False))
    for child in node.children:
        pieces.extend(_emit(text, child, path, target, hard))
    return pieces


def _split_range(
    text: str,
    path: tuple[str, ...],
    start: int,
    end: int,
    target: int,
    hard: int,
) -> list[tuple[tuple[str, ...], int, int, bool]]:
    """按段落把一段区间硬切成若干块。

    整段装得下时原样返回一块，`was_forced` 为 False——这条路径也服务
    「文档开头无标题段」，那种情况多数一块就够，不该被记成硬切。
    """
    if end - start <= hard:
        return [(path, start, end, False)]

    pieces: list[tuple[tuple[str, ...], int, int, bool]] = []
    cursor = start
    while cursor < end:
        stop = min(cursor + target, end)
        if stop < end:
            stop = _find_break(text, cursor, stop)
        pieces.append((path, cursor, stop, True))
        if stop >= end:
            break
        # 不重叠。知识库切块要重叠是因为检索命中依赖块内语义完整；
        # 抽取重叠会让同一段设定被抽两次，产出重复提案。
        cursor = max(cursor + 1, stop)
    return pieces


def _find_break(text: str, start: int, hard_end: int) -> int:
    """在区间后半段里找尽量靠后的语义断点。段落空行 → 句末标点 → 硬切。"""
    floor = start + (hard_end - start) // 2

    paragraph = text.rfind("\n\n", floor, hard_end)
    if paragraph != -1:
        return paragraph + 2

    best = -1
    for match in _SENTENCE_END.finditer(text, floor, hard_end):
        best = match.end()
    if best != -1:
        return best
    return hard_end


def _merge_tiny(
    pieces: list[tuple[tuple[str, ...], int, int, bool]],
) -> list[tuple[tuple[str, ...], int, int, bool]]:
    """把过小的块并进下一块。

    并进**下一块**而不是上一块：过小的块通常是标题加一行引子
    （「## 索引」、「## 一、宇宙物理规则」后面紧跟子标题），
    它的内容属于后面那部分。并进上一块会把一节的开头接到上一节的尾巴上。

    ## 面包屑跟着内容走，不取最浅的那条

    起初这里取被并块里层级最浅的路径，理由是「合并后跨了两节，用更深的
    会声称整块都属于子节」。那条推理错了，而且错得有代价：小块按定义不到
    `MIN_CHUNK_CHARS` 字符，合并后**九成以上的内容来自后一块**，取浅路径
    等于用一个 7 个字符的文档标题去命名一份三千字的文明档案。
    表现是界面上一整列「文明档案」，看不出哪块是「01 人类」——
    而用户要靠这一列判断哪块抽错了。

    所以取**接纳方**的路径：它才是这一块内容的实际归属。最后一块无处可并
    只能回并上一块时同理，保留上一块（内容主体）的路径。
    """
    if not pieces:
        return []

    merged: list[tuple[tuple[str, ...], int, int, bool]] = []
    pending: tuple[tuple[str, ...], int, int, bool] | None = None
    for piece in pieces:
        path, start, end, forced = piece
        if pending is not None:
            # path 保持不动 —— 它是接纳方（内容主体）的路径。见 docstring。
            _, p_start, _, p_forced = pending
            start = p_start
            forced = forced or p_forced
            pending = None
        if end - start < MIN_CHUNK_CHARS:
            pending = (path, start, end, forced)
            continue
        merged.append((path, start, end, forced))

    # 最后一块过小时没有「下一块」可并，只能并回上一块。
    if pending is not None:
        if merged:
            path, start, _, forced = merged[-1]
            merged[-1] = (path, start, pending[2], forced or pending[3])
        else:
            merged.append(pending)
    return merged


__all__ = [
    "DEFAULT_HARD_CHARS",
    "DEFAULT_TARGET_CHARS",
    "MIN_CHUNK_CHARS",
    "SettingChunk",
    "SettingChunkPlan",
    "plan_setting_chunks",
]
