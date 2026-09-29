"""AI 味规则层：不依赖 StyleProfile 基线的确定性检查（规格 15.1）。

规格 15.1 把句长方差、段落长度方差、重复句式、排比滥用、总结句滥用列在
**规则层**——不需要基线、不需要模型。此前这些指标只存在于 StyleProfile
比对里，没有基线时一项都不跑，而大多数项目是没有基线的。

## 这里每条规则都在对抗误报

这些信号会变成 Finding，进修订循环，其中的 major 还会被
`quality_gate_revision` 的 `ai_style_blockers == 0` 数进去——**任何一条**
ai_style 的 major 都会让章节无法以 QUALITY_MET 达标。所以：

- 统计型信号一律 minor，只有「正常人写作几乎不可能出现」的极端形态才给
  major（逐字重复同一分句 5 次以上、套路句式密度达到每千字 3 处以上）。
- 所有 finding_kind 都是 flat（平庸类，不是缺陷）。
- 阈值来自离线校准（数字写在每条常量的注释里）：人类样本是鲁迅《呐喊》
  《彷徨》18 篇、萧红《呼兰河传》第一章、郁达夫《春风沉醉的晚上》，
  共约 10 万字；模型样本是 `scripts/e2e` 真实模型整章产物 4 章（写手
  prompt 禁了 AI 腔，文字质量接近人类，**同样不许命中**），以及本地 7B
  模型直出的 6 章 AI 腔（其中 4 章写到后半陷入复读）。全量校准语料不入库；
  测试语料在 `tests/support/ai_style_corpus/`：《故乡》全文（公有领域）、
  一章真实模型整章、一章手写网文反例、一段手写 AI 腔正例。
- 拿不准的指标没有上：四字成语密度（没有成语词典，`style_profile_distiller`
  里那个「连续四个汉字」的计数并不是成语）、句内排比（人类样本里唯一的
  命中来自萧红的刻意复沓，而没有模型样本能证明它区分得开）。

本模块是纯字符串处理，不碰模型、不碰数据库（架构守卫约束 `agents/`）。
"""

from __future__ import annotations

import re
from collections import Counter
from statistics import fmean, pstdev
from typing import Any

from schemas.writing import AiStyleSignal, FindingSeverity

_HAN = re.compile(r"[一-鿿]")

#: 句末标点。刻意不含省略号：对白里「我……」是停顿不是句末，算成句末会
#: 把一句话切成几个一两字的碎片，句长分布被人为拉散。与
#: `style_profile_distiller._sentences` 的口径一致。
_SENTENCE_END = frozenset("。！？!?")
#: 句末标点后面可以跟着的收尾符号，归入同一句。
_SENTENCE_TAIL = frozenset("。！？!?”」』\"'）)")
#: 句首要跳过的符号：开引号、破折号、省略号、括号、空白。
_LEADING_JUNK = re.compile(r"^[「『“\"'（(—…\s　]+")
#: 分句分隔符，用于逐字重复检测。
_CLAUSE_SPLIT = re.compile(r"[，,。！？!?；;：:…\n「」『』“”\"—]+")


def _han_count(text: str) -> int:
    return len(_HAN.findall(text))


def _cv(values: list[int]) -> float:
    """变异系数（总体标准差 / 均值）。与量纲无关，才能跨长短章比较。"""
    if len(values) < 2:
        return 0.0
    mean = fmean(values)
    return pstdev(values) / mean if mean else 0.0


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """按句末标点与换行切句，返回含汉字的句子区间（左闭右开）。"""
    spans: list[tuple[int, int]] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _SENTENCE_END or ch == "\n":
            end = i + 1
            if ch != "\n":
                while end < n and text[end] in _SENTENCE_TAIL:
                    end += 1
            if _han_count(text[start:end]):
                spans.append((start, end))
            start = end
            i = end
            continue
        i += 1
    if start < n and _han_count(text[start:]):
        spans.append((start, n))
    return spans


def paragraph_spans(text: str) -> list[tuple[int, int]]:
    """按换行切段（单换行与空行都算），返回含汉字的段落区间。

    网文常见单换行分段，只认空行会把整章当成一段。
    """
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"[^\n]+", text):
        if _han_count(match.group()):
            spans.append((match.start(), match.end()))
    return spans


def _opening(sentence: str, width: int = 2) -> str:
    """句首的前 `width` 个汉字；不足 `width` 个返回空串（不参与比较）。"""
    stripped = _LEADING_JUNK.sub("", sentence)
    head = "".join(_HAN.findall(stripped[: width + 2]))[:width]
    return head if len(head) == width else ""


def _excerpt(text: str, start: int, end: int, limit: int = 40) -> str:
    snippet = text[start:end].strip()
    return snippet if len(snippet) <= limit else snippet[:limit] + "……"


# ============================================================================
# 规则 1：句长过于均匀
# ============================================================================

#: 少于这么多句不判。句数少时变异系数的抽样误差大（标准误约 CV/√(2n)），
#: 40 句时约 ±0.07，再少就不可信了。一章三千字通常有 120~180 句。
MIN_SENTENCES_FOR_UNIFORMITY = 40

#: 句长变异系数低于此值才报。
#:
#: 校准：人类样本 20 篇最低 0.61（《一件小事》），真实模型整章 4 章最低
#: 0.55；7B 模型陷入复读的两章是 0.23、0.29，一章未复读的 AI 腔是 0.44。
#: 取 0.40 是刻意留出与人类最低值 0.2 的距离——代价是 0.44 那种「均匀但
#: 还没到复读」的 AI 腔抓不到。抓它需要把阈值抬到离人类样本 0.1 以内，
#: 而误报会阻止达标，不值。
SENTENCE_CV_MAX = 0.40


def _check_sentence_uniformity(text: str) -> list[AiStyleSignal]:
    spans = sentence_spans(text)
    if len(spans) < MIN_SENTENCES_FOR_UNIFORMITY:
        return []
    lengths = [_han_count(text[s:e]) for s, e in spans]
    cv = _cv(lengths)
    if cv >= SENTENCE_CV_MAX:
        return []
    mean = fmean(lengths)
    # 给出最长的一段「连续句长都落在均值 ±25% 内」的区间，让用户有地方下手。
    lo, hi = mean * 0.75, mean * 1.25
    best = (0, 0)
    run_start = None
    for idx, length in enumerate([*lengths, -1]):
        if lo <= length <= hi:
            if run_start is None:
                run_start = idx
        elif run_start is not None:
            if idx - run_start > best[1] - best[0]:
                best = (run_start, idx)
            run_start = None
    span_start = span_end = None
    if best[1] - best[0] >= 5:
        span_start, span_end = spans[best[0]][0], spans[best[1] - 1][1]
    return [AiStyleSignal(
        rule_id="uniform_sentence_length",
        layer="rule",
        issue_type="句式重复",
        severity=FindingSeverity.MINOR,
        description=(
            f"句长过于均匀：{len(lengths)} 句的句长变异系数只有 {cv:.2f}"
            f"（平均每句 {mean:.1f} 字），读起来节奏单调，是 AI 行文的常见特征。"
        ),
        evidence=(
            f"变异系数 {cv:.2f} < 阈值 {SENTENCE_CV_MAX}；"
            + (f"其中连续 {best[1] - best[0]} 句长度都在均值 ±25% 内："
               f"「{_excerpt(text, span_start, span_end)}」" if span_start is not None else "")
        ),
        suggestion=(
            "打散句长：在动作、反应处用两三个字的短句收住，描写与心理处允许一口气"
            "写长；不要每句都是「主语 + 动作 + 修饰」的同一长度。"
        ),
        span_start=span_start,
        span_end=span_end,
        metrics={"sentence_cv": round(cv, 4), "sentence_count": float(len(lengths)),
                 "threshold": SENTENCE_CV_MAX},
    )]


# ============================================================================
# 规则 2：段落长度过于均匀
# ============================================================================

#: 少于这么多段不判。短章或大段叙述的章节段数少，变异系数没有意义。
MIN_PARAGRAPHS_FOR_UNIFORMITY = 15

#: 段长变异系数低于此值才报。
#:
#: 校准：人类样本最低 0.61（《一件小事》，21 段），真实模型整章最低 0.51；
#: 7B 模型复读那章 0.24。网文「一句一段」的写法看似均匀，实际段长仍在
#: 5~80 字间跳动，手写的这类反例在 0.6 以上（见测试）。
PARAGRAPH_CV_MAX = 0.30


def _check_paragraph_uniformity(text: str) -> list[AiStyleSignal]:
    spans = paragraph_spans(text)
    if len(spans) < MIN_PARAGRAPHS_FOR_UNIFORMITY:
        return []
    lengths = [_han_count(text[s:e]) for s, e in spans]
    cv = _cv(lengths)
    if cv >= PARAGRAPH_CV_MAX:
        return []
    mean = fmean(lengths)
    return [AiStyleSignal(
        rule_id="uniform_paragraph_length",
        layer="rule",
        issue_type="句式重复",
        severity=FindingSeverity.MINOR,
        description=(
            f"段落长度过于均匀：{len(lengths)} 段的段长变异系数只有 {cv:.2f}"
            f"（平均每段 {mean:.1f} 字），段落像按模板切出来的。"
        ),
        evidence=f"变异系数 {cv:.2f} < 阈值 {PARAGRAPH_CV_MAX}。",
        suggestion=(
            "按叙事节奏分段：关键动作、转折、一句狠话单独成段，铺陈与回忆允许成大段；"
            "不要每段都是三四句、同样长短。"
        ),
        metrics={"paragraph_cv": round(cv, 4), "paragraph_count": float(len(lengths)),
                 "threshold": PARAGRAPH_CV_MAX},
    )]


# ============================================================================
# 规则 3：同一分句逐字重复
# ============================================================================

#: 参与比较的分句最少汉字数。短分句（「他没说话」「好」「我真傻」）在人类
#: 写作里重复是常态，甚至是刻意的复沓（《祝福》里祥林嫂反复说的那几句）。
MIN_REPEATED_CLAUSE_HAN = 8

#: 同一分句出现这么多次报 minor。
#:
#: 校准：人类样本 20 篇里，≥8 字分句的最高重复次数是 2（《祝福》《孤独者》
#: 《风波》等都有刻意呼应的两次）；真实模型整章 0 处；7B 模型复读的三章
#: 分别是 185、105、32 次。3 次是「人类样本从未出现」的第一个值。
REPEATED_CLAUSE_MINOR = 3
#: 达到这么多次报 major。逐字重复一个 8 字以上的分句 5 次，在正常写作里
#: 找不到理由，基本只有模型复读（degeneration）会产出——这是生成失败，
#: 不该以「达标」交出去。
REPEATED_CLAUSE_MAJOR = 5
#: 一章最多报几条，复读时不同分句成批重复，全报会淹没其他 Finding。
MAX_REPEATED_CLAUSE_SIGNALS = 3


def _check_repeated_clauses(text: str) -> list[AiStyleSignal]:
    occurrences: dict[str, list[tuple[int, int]]] = {}
    pos = 0
    for part in _CLAUSE_SPLIT.split(text):
        start = text.find(part, pos) if part else pos
        if start == -1:
            start = pos
        end = start + len(part)
        pos = end
        key = "".join(_HAN.findall(part))
        if len(key) >= MIN_REPEATED_CLAUSE_HAN:
            occurrences.setdefault(key, []).append((start, end))
    repeated = sorted(
        ((key, spans) for key, spans in occurrences.items() if len(spans) >= REPEATED_CLAUSE_MINOR),
        key=lambda item: (-len(item[1]), item[1][0][0]),
    )
    signals: list[AiStyleSignal] = []
    for key, spans in repeated[:MAX_REPEATED_CLAUSE_SIGNALS]:
        count = len(spans)
        severity = FindingSeverity.MAJOR if count >= REPEATED_CLAUSE_MAJOR else FindingSeverity.MINOR
        # 定位到第二次出现：第一次是正常的，从第二次开始才是多余的。
        second = spans[1]
        signals.append(AiStyleSignal(
            rule_id="repeated_clause",
            layer="rule",
            issue_type="句式重复",
            severity=severity,
            description=f"同一分句逐字重复了 {count} 次：「{key[:30]}」。",
            evidence="出现位置（字符偏移）：" + "、".join(str(s) for s, _ in spans[:10])
                     + ("……" if count > 10 else ""),
            suggestion=(
                "保留第一次，删掉或改写其余重复；如果是刻意的呼应，控制在两次以内，"
                "并让第二次在措辞上有变化。"
                + ("重复这么多次通常是生成时陷入了复读，建议重写这一段。"
                   if severity is FindingSeverity.MAJOR else "")
            ),
            span_start=second[0],
            span_end=second[1],
            metrics={"count": float(count), "threshold": float(REPEATED_CLAUSE_MINOR)},
        ))
    return signals


# ============================================================================
# 规则 4：连续多句同一开头
# ============================================================================

#: 连续这么多句句首两个汉字相同才报。
#:
#: 校准：人类样本最长的同开头连续句是 3 句（《风波》连续三句以「七斤」
#: 开头）；真实模型整章里有一处「听不见 X。听不见 Y。听不见 Z。」三连，
#: 那是刻意的排比、写得好，不能报。4 句是两类样本都没出现的第一个值。
#: 只看两个汉字而不看三个：三个字的阈值抓不到「她开始……她开心……」这种
#: 换了动词但骨架相同的复读。
REPEATED_OPENING_RUN = 4
MAX_REPEATED_OPENING_SIGNALS = 3


def _check_repeated_openings(text: str) -> list[AiStyleSignal]:
    spans = sentence_spans(text)
    openings = [_opening(text[s:e]) for s, e in spans]
    signals: list[AiStyleSignal] = []
    i = 0
    while i < len(openings):
        j = i
        while j + 1 < len(openings) and openings[i] and openings[j + 1] == openings[i]:
            j += 1
        run = j - i + 1
        if openings[i] and run >= REPEATED_OPENING_RUN:
            start, end = spans[i][0], spans[j][1]
            signals.append(AiStyleSignal(
                rule_id="repeated_opening",
                layer="rule",
                issue_type="句式重复",
                severity=FindingSeverity.MINOR,
                description=f"连续 {run} 句都以「{openings[i]}」开头，句式单调。",
                evidence=f"「{_excerpt(text, start, end, 60)}」",
                suggestion=(
                    "换掉其中几句的开头：把主语省掉、用动作或环境起句、或把两句并成一句；"
                    "刻意的排比保留三句以内。"
                ),
                span_start=start,
                span_end=end,
                metrics={"run": float(run), "threshold": float(REPEATED_OPENING_RUN)},
            ))
            if len(signals) >= MAX_REPEATED_OPENING_SIGNALS:
                break
        i = j + 1
    return signals


# ============================================================================
# 规则 5：套路句式密度
# ============================================================================

#: 高频 AI 套路句式。**单独出现一次都不算问题**——人类作者也写「仿佛……
#: 一般」「不是……而是……」——问题在于密度。所以这里只计数，按整章密度判。
#:
#: 刻意**没收**的：「深吸一口气」「不由得/不禁」「缓缓」「心中一凛」——
#: 它们在人类网文里同样高频（鲁迅样本里「不由得」一篇就有 3 次），计进来
#: 会把密度的基线抬高，阈值就只能放宽，反而抓不住真的 AI 腔。
#: 「这一刻，」归总结腔那条规则，不在这里重复计数。
#:
#: 正则里的间隔一律有上界且排除句末标点与逗号，防止跨句误配。
TEMPLATE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("一股……涌上心头", re.compile(
        r"一股[^。！？!?\n，,]{0,8}?(涌上|涌入|涌遍|涌来|涌出|涌起|袭上|袭来|升起|油然而生|直冲|窜上|蔓延)"
        r"|(心中|心头|心底|心里|胸中|胸口)[^。！？!?\n，,]{0,2}?(涌起|升起|泛起|涌上|腾起)(一股|一阵|一丝)")),
    ("嘴角勾起弧度", re.compile(
        r"嘴角[^。！？!?\n，,]{0,6}?(勾起|扬起|上扬|浮现|泛起|噙着|挂着|掀起|划过)[^。！？!?\n，,]{0,10}?(弧度|笑意|笑容)")),
    ("眼中闪过一丝", re.compile(
        r"(眼中|眼底|眸中|眸底|眼里|眼眸|眸子里|目光中|目光里|眼神中|眼神里)[^。！？!?\n，,]{0,3}?"
        r"(闪过|掠过|划过|浮现|泛起|涌起|透出|闪烁着)(一丝|一抹|一道|几分)")),
    ("带着一丝", re.compile(r"(带着|带了|透着|夹杂着|夹着)(一丝|几分|些许)")),
    ("闪烁着光芒", re.compile(r"闪烁着[^。！？!?\n，,]{0,6}?的?光芒")),
    # 「仿佛」后允许插几个字（「空气仿佛在这一刻凝固了」），没有比喻词时
    # 必须紧挨着：「时间还早，他停滞了一下」不能配上。
    ("空气仿佛凝固", re.compile(
        r"(空气|时间|气氛|整个世界|世界)((仿佛|似乎|好像|像是)[^。！？!?\n，,]{0,6}?|都|也)?(凝固|静止|停滞)"
        r"|(整个)?世界(仿佛|似乎|好像)?都?安静了?下来")),
    ("情绪套话", re.compile(r"五味杂陈|百感交集|思绪万千|久久不能平静|心潮澎湃|一股暖流|难以言喻|不易察觉")),
    # 要求带比喻词：「她向我诉说着往事」是正常叙述，「墙壁仿佛在诉说着历史」才是套话。
    ("仿佛在诉说着", re.compile(r"(仿佛|似乎|像是|好像)[^。！？!?\n，,]{0,10}?诉说着")),
    ("仿佛……一般", re.compile(r"仿佛[^。！？!?\n]{1,20}?(一般|一样|似的)")),
    ("不是……而是……", re.compile(r"不是[^。！？!?\n]{1,20}?[，,]\s*而是")),
]

#: 命中数与密度**同时**满足才报。只看次数，长章天然吃亏；只看密度，
#: 两三百字的短文出现一次就超标。
#:
#: 校准：人类样本 20 篇，按上表计数最高的是《药》3 处（全是「仿佛……
#: 一般」），密度 0.7/千字；真实模型整章 4 章全部 0 处。手写的「正常
#: 网文」反例刻意放了两三处（「深吸一口气」不计），密度约 1/千字。
TEMPLATE_MINOR_COUNT = 5
TEMPLATE_MINOR_DENSITY = 1.5  # 每千字
#: major：一章三千字里十处以上，每三百字就有一个套话——这已经不是偶尔用，
#: 是整章靠套话撑着。人类样本的最高密度（0.7）不到这个值的四分之一。
TEMPLATE_MAJOR_COUNT = 10
TEMPLATE_MAJOR_DENSITY = 3.0
MAX_TEMPLATE_EXAMPLES = 6


def _check_template_density(text: str) -> list[AiStyleSignal]:
    han = _han_count(text)
    if not han:
        return []
    hits: list[tuple[int, int, str]] = []
    for label, pattern in TEMPLATE_PATTERNS:
        for match in pattern.finditer(text):
            hits.append((match.start(), match.end(), label))
    # 同一段文字被两个模板同时命中时只算一次，否则密度被重复计数虚高。
    hits.sort()
    deduped: list[tuple[int, int, str]] = []
    for hit in hits:
        if deduped and hit[0] < deduped[-1][1]:
            continue
        deduped.append(hit)
    count = len(deduped)
    density = count * 1000 / han
    if count < TEMPLATE_MINOR_COUNT or density < TEMPLATE_MINOR_DENSITY:
        return []
    severity = (
        FindingSeverity.MAJOR
        if count >= TEMPLATE_MAJOR_COUNT and density >= TEMPLATE_MAJOR_DENSITY
        else FindingSeverity.MINOR
    )
    by_label = Counter(label for _, _, label in deduped)
    examples = "；".join(
        f"「{text[s:e]}」（第 {s} 字）" for s, e, _ in deduped[:MAX_TEMPLATE_EXAMPLES]
    )
    first = deduped[0]
    return [AiStyleSignal(
        rule_id="template_phrase_density",
        layer="rule",
        issue_type="套话",
        severity=severity,
        description=(
            f"套路句式过密：全章 {count} 处，约每千字 {density:.1f} 处"
            f"（{'、'.join(f'{k}×{v}' for k, v in by_label.most_common())}）。"
        ),
        evidence=examples,
        suggestion=(
            "逐处换成本场景独有的具体细节：情绪写成动作和生理反应（手、呼吸、视线落在哪），"
            "「眼中闪过一丝」「嘴角勾起弧度」直接删掉或改成对方看得见的动作；"
            "同一种比喻全章只留一次。"
        ),
        span_start=first[0],
        span_end=first[1],
        metrics={"count": float(count), "per_1000_han": round(density, 3),
                 "minor_count": float(TEMPLATE_MINOR_COUNT),
                 "minor_density": TEMPLATE_MINOR_DENSITY},
    )]


# ============================================================================
# 规则 6：段末总结腔
# ============================================================================

#: 段落最后一句符合这些形态才算「总结句」。刻意收得很窄：
#:
#: - 起句的「这一刻，」「或许，」「原来，」——要求后面带逗号，是抒情收束
#:   的腔调；不带逗号的「原来他早就走了」是正常叙述。
#: - 「终于明白」「才真正明白」「终于懂得」——顿悟式收尾。
#: - 「这就是……的意义/答案/代价」——点题。
#:
#: 校准时试过更宽的写法（含「才明白」「这就是」），鲁迅《狂人日记》
#: 命中 2 段（「今天才明白」「这就是吃人的家伙」），真实模型整章命中
#: 1 段（「这就是那方印。」）——全是正常叙述，所以收窄到现在这样。
_SUMMARY_SENTENCE = re.compile(
    r"^[「『“\"]?(这一刻|那一刻|此刻|此时此刻|或许|也许|原来|从那天起|从这一刻起)[，,]"
    r"|终于明白|终于懂得|终于知道|才真正明白|才终于明白|终于意识到"
    r"|这(就是|便是)[^。！？!?\n]{0,12}(意义|答案|命运|成长|代价|宿命|真谛)"
)

#: 命中段数与占比同时满足才报。人类样本（按收窄后的写法）最高 0 段。
#: 一章偶尔一两处点题是正常的，三处以上且占比超 5% 就成了每段都要升华。
SUMMARY_MIN_COUNT = 3
SUMMARY_MIN_RATIO = 0.05


def _check_summary_endings(text: str) -> list[AiStyleSignal]:
    paragraphs = paragraph_spans(text)
    if not paragraphs:
        return []
    matched: list[tuple[int, int]] = []
    for p_start, p_end in paragraphs:
        sentences = sentence_spans(text[p_start:p_end])
        if not sentences:
            continue
        s, e = sentences[-1]
        last = text[p_start + s:p_start + e].strip()
        if _SUMMARY_SENTENCE.search(last):
            matched.append((p_start + s, p_start + e))
    ratio = len(matched) / len(paragraphs)
    if len(matched) < SUMMARY_MIN_COUNT or ratio < SUMMARY_MIN_RATIO:
        return []
    examples = "；".join(f"「{_excerpt(text, s, e)}」" for s, e in matched[:4])
    return [AiStyleSignal(
        rule_id="summary_endings",
        layer="rule",
        issue_type="总结腔",
        severity=FindingSeverity.MINOR,
        description=(
            f"段末总结句过多：{len(paragraphs)} 段里有 {len(matched)} 段以"
            "「这一刻，」「终于明白」一类的升华句收尾。"
        ),
        evidence=examples,
        suggestion=(
            "删掉段末的升华句，让段落停在最后一个具体动作或画面上；"
            "角色领悟了什么，用他接下来做的事来表现，不要替读者总结。"
        ),
        span_start=matched[0][0],
        span_end=matched[0][1],
        metrics={"count": float(len(matched)), "ratio": round(ratio, 4),
                 "min_count": float(SUMMARY_MIN_COUNT)},
    )]


# ============================================================================
# 入口
# ============================================================================

_RULES = (
    _check_sentence_uniformity,
    _check_paragraph_uniformity,
    _check_repeated_clauses,
    _check_repeated_openings,
    _check_template_density,
    _check_summary_endings,
)


def scan_rule_signals(text: str) -> list[AiStyleSignal]:
    """跑全部规则层统计检查。空文本返回空列表。"""
    if not text or not text.strip():
        return []
    signals: list[AiStyleSignal] = []
    for rule in _RULES:
        signals.extend(rule(text))
    return signals


# ============================================================================
# 统计层：StyleProfile 偏离转成整改项
# ============================================================================

#: 偏离度达到容差的这么多倍才转成 Finding。
#:
#: 校准：用鲁迅四篇蒸馏基线，再比对他本人的另外 14 篇——每篇都有 1~6 项
#: 超出容差（同一作者、同一时期），最大倍数 2.8（《白光》的 p10 句长）。
#: 也就是说「超出容差」本身在正常写作里天天发生，直接转成 Finding 会让
#: 每章都挂一条。7B 模型样本的最大倍数在 5 到 400 之间。取 4 倍。
PROFILE_DEVIATION_FACTOR = 4.0

#: 不转成 Finding 的指标：对白占比由本章写的是什么场景决定（吵架戏与
#: 独处戏天然不同），不是文风。仍然留在报告的 stats_summary 里。
PROFILE_EXCLUDED_METRICS = frozenset({"syntax.dialogue_ratio"})

#: 指标的中文名。用户看到的是这里，不是字段名。
PROFILE_METRIC_LABELS: dict[str, str] = {
    "sentence_length.mean": "平均句长",
    "sentence_length.variance": "句长方差",
    "sentence_length.p10": "短句长度（p10）",
    "sentence_length.p50": "句长中位数",
    "sentence_length.p90": "长句长度（p90）",
    "paragraph_length.mean": "平均段长",
    "paragraph_length.variance": "段长方差",
    "vocabulary.richness": "用字丰富度",
    "vocabulary.idiom_density": "四字格密度",
    "vocabulary.modifier_density": "程度副词密度",
    "syntax.parallel_freq": "多分句句子占比",
    "syntax.summary_sentence_freq": "总结句占比",
    "syntax.rhetorical_freq": "问句占比",
    "emotion.direct_naming_ratio": "直接情绪词密度",
    "emotion.show_vs_tell": "展示/讲述比",
}


def profile_deviation_signals(metrics: dict[str, Any]) -> list[AiStyleSignal]:
    """把 `compare_style_profile` 的逐指标结果转成至多一条整改项。

    合并成一条而不是每项一条：这些指标高度相关（句长均值、中位数、p90
    会一起动），分开报会让同一个问题数出三四条 Finding。
    """
    severe: list[tuple[str, dict[str, Any], float]] = []
    for name, item in metrics.items():
        if name in PROFILE_EXCLUDED_METRICS or item.get("within_tolerance", True):
            continue
        tolerance = float(item.get("tolerance") or 0.0)
        deviation = float(item.get("deviation") or 0.0)
        if tolerance <= 0:
            continue
        factor = deviation / tolerance
        if factor >= PROFILE_DEVIATION_FACTOR:
            severe.append((name, item, factor))
    if not severe:
        return []
    severe.sort(key=lambda entry: -entry[2])
    parts = [
        f"{PROFILE_METRIC_LABELS.get(name, name)}：本章 {float(item['actual']):.3g}，"
        f"基线 {float(item['baseline']):.3g}"
        for name, item, _ in severe[:5]
    ]
    return [AiStyleSignal(
        rule_id="style_profile_deviation",
        layer="stats",
        issue_type="风格偏离",
        severity=FindingSeverity.MINOR,
        description=(
            f"与作者 StyleProfile 明显偏离：{len(severe)} 项统计超出容差 "
            f"{PROFILE_DEVIATION_FACTOR:g} 倍以上。"
        ),
        evidence="；".join(parts),
        suggestion=(
            "对照作者样章调整本章：句长与段长向基线靠拢，"
            "偏离最大的一项优先处理；如果本章是刻意换风格，可以忽略这条。"
        ),
        metrics={name: round(factor, 3) for name, _, factor in severe[:10]},
    )]

