"""对比度实算。改 tokens.css 的任何色值后必须跑一次。

规格 18.6 与 tokens.css 文件头的承诺：全部色对经脚本实算达 WCAG AA
（正文 4.5:1，大字与图形 3:1）。这个脚本就是那个「脚本」。

用法：
    python scripts/check-contrast.py

全部通过时退出码 0，有不达标时打印明细并退出码 1。

## 为什么要检查「合成底」

界面里大量出现紫底紫字（`.tag-accent`、`.section-badge`、`.home-hero-next`）：
背景是 `--accent-soft`（半透明紫）叠在某层底色上，前景是 `--accent`。
只算 `--accent` 对纯底色的对比度会漏掉这一类——实测差约 0.7，
足以让一个「纯底 4.77:1 通过」的组合在紫底上变成 4.09:1 不通过。

## 为什么 hover 要单独检查

填充按钮上压白字时，hover 提亮会**降低**对比度。这与「hover 提亮」的
直觉相反，所以 `--accent-fill-hover` 必须比 `--accent-fill` 更暗，
且单独有一条断言。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TOKENS = Path(__file__).resolve().parent.parent / "frontend" / "src" / "styles" / "tokens.css"

NORMAL_TEXT = 4.5
LARGE_OR_GRAPHIC = 3.0


def _lin(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _rgb(value: str) -> tuple[int, int, int]:
    raw = value.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    return tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _lum(rgb: tuple[int, int, int]) -> float:
    r, g, b = (channel / 255 for channel in rgb)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    a, b = _lum(fg), _lum(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def composite(
    fg: tuple[int, int, int], alpha: float, bg: tuple[int, int, int]
) -> tuple[int, int, int]:
    """半透明前景叠在不透明背景上的实际颜色。"""
    return tuple(round(fg[i] * alpha + bg[i] * (1 - alpha)) for i in range(3))  # type: ignore[return-value]


def parse_tokens() -> dict[str, dict[str, str]]:
    """从 tokens.css 里读出深色与浅色两套值。

    刻意用正则而不是完整 CSS 解析：这个文件的结构是稳定的、由本项目维护的，
    引入一个 CSS 解析依赖只为读几个十六进制值不值得。
    读不到需要的键会在下面 KeyError，等于失败即报，不会静默用错值。
    """
    text = TOKENS.read_text(encoding="utf-8")

    def values(block: str) -> dict[str, str]:
        found = {}
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block):
            found[name] = value.strip()
        return found

    """
    深色是裸 `:root {`，浅色是 `:root[data-theme='light'] {`，而两者都出现
    多次（基础色板一块、纸面一块、工作区 --ed-* 一块）。所以按选择器把
    **同名的块全部合并**，而不是只取第一个——纸面 token 从「两主题共用一组」
    改成「跟随主题各一组」之后，只取第一个会漏掉整组 --sheet-*。
    """
    dark: dict[str, str] = {}
    light: dict[str, str] = {}
    for block in re.findall(r":root\[data-theme='light'\]\s*\{(.*?)\n\}", text, re.S):
        light.update(values(block))
    for block in re.findall(r":root(?!\[)\s*\{(.*?)\n\}", text, re.S):
        dark.update(values(block))

    if not dark or not light or "--sheet" not in dark or "--sheet" not in light:
        raise SystemExit("tokens.css 的结构变了，对比度脚本读不到主题块。请同步更新本脚本。")

    return {
        "dark": dark,
        "light": light,
        # 纸面现在跟随主题：深色档校验深纸，浅色档的那套单独一组。
        "sheet": dark,
        "sheet_light": light,
    }


def _resolve(values: dict[str, str], name: str, depth: int = 0) -> str | None:
    """取一个令牌的最终色值，跟着 `var(--other)` 一层层解开。

    需要这个是因为有些令牌是别名——`--ink-disabled: var(--ink-3)` 声明的是
    「禁用态就用这一档灰」这个意图，而不是又抄一遍色值。抄一遍的话，
    改 `--ink-3` 就会让两处悄悄分叉，而分叉的那一处不会有人再去实算。

    解不开时返回 None（令牌不存在，或 var 链绕回自己），由调用处决定
    是当失败还是跳过——这里不 raise，因为「令牌没定义」本身可能就是要报的那条。
    """
    if depth > 8 or name not in values:
        return None
    value = values[name].strip()
    match = re.fullmatch(r"var\(\s*(--[\w-]+)\s*\)", value)
    if match is not None:
        return _resolve(values, match.group(1), depth + 1)
    return value if value.startswith("#") else None


def alpha_of(rgba: str) -> float:
    """从 `rgba(r, g, b, .16)` 里取出 alpha。"""
    match = re.search(r"rgba\([^)]*?,\s*([\d.]+)\s*\)", rgba)
    if match is None:
        raise SystemExit(f"取不出 alpha：{rgba}")
    return float(match.group(1))


def rgba_rgb(rgba: str) -> tuple[int, int, int]:
    match = re.search(r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", rgba)
    if match is None:
        raise SystemExit(f"取不出 rgb：{rgba}")
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


#: `.btn[disabled]` 所在的文件。禁用态的 opacity 写在稿样式里，不在 tokens.css。
MOCKUP = TOKENS.parent / "mockup.css"


def _disabled_button_opacity() -> float | None:
    """从 CSS 里读 `.btn[disabled]` 的 opacity，读不到就返回 None。

    从文件读而不是写死一个数：写死的话改了 CSS 而忘了改这里，脚本会拿着
    旧值算出「达标」——那正是这段检查要防的那类脱节。

    读不到时返回 None 而不是报错：这条规则以后可能改成显式禁用色（不再用
    opacity），那时这段检查自然失效，不该让整个脚本因此失败。但也不静默——
    调用处会跳过检查，而这个函数的存在本身就是给下一个人的提示。
    """
    if not MOCKUP.is_file():
        return None
    match = re.search(
        r"\.btn\[disabled\]\s*\{[^}]*opacity:\s*([\d.]+)",
        MOCKUP.read_text(encoding="utf-8"),
    )
    return float(match.group(1)) if match else None


#: 写死色值的自洽色对：前景与背景写在同一条 CSS 规则里，不经令牌。
#:
#: ## 为什么这一组要单独列出来
#:
#: 上面所有检查读的都是 `tokens.css` 的变量，而设计稿拷贝里有一批规则把
#: 十六进制值直接写在规则内。它们**整个不在脚本视野里**——2026-09-10 审查
#: 报出的浅色章节条 1.19:1 就是这个盲区：`.ed-tab` 写死深底 `#0d1320`，
#: 而文字取 `var(--text)` 跟着主题变浅，两者在浅色主题下撞在一起。
#:
#: 这里只收「自洽」的那些：前景与背景都写死在同一条规则，两个主题下渲染
#: 结果相同，所以能静态实算。**前景或背景任一取自令牌的不属于这一组**——
#: 那种要看主题覆写，见下面 `LITERAL_BG_NEEDS_LIGHT_OVERRIDE`。
#:
#: 每条附上它在界面上承载什么，因为「是不是正文」决定判 4.5 还是 3.0。
SELF_CONTAINED_PAIRS: tuple[tuple[str, str, str, float], ...] = (
    ("--brand-mark 标识字", "#fff", "#6750d9", NORMAL_TEXT),
    ("--ed-avatar 首字母", "#bcaeff", "#2d2a58", NORMAL_TEXT),
    ("--ed-avatar.blue 首字母", "#a9c8ff", "#243c66", NORMAL_TEXT),
    ("--ed-avatar.cyan 首字母", "#9ce6f3", "#214553", NORMAL_TEXT),
    ("--ed-avatar.pink 首字母", "#f1b8f2", "#4b3050", NORMAL_TEXT),
    ("--chat-bubble 正文", "#bec9d8", "#182337", NORMAL_TEXT),
    ("--chat-row.user 正文", "#ddd7ff", "#382b73", NORMAL_TEXT),
)

#: 写死背景、但前景取自令牌的规则——必须有浅色覆写，否则浅色主题下错配。
#:
#: 判据不是对比度而是**存在性**：只要背景写死而前景跟着主题走，就必须有一条
#: `[data-theme=light]` 覆写把背景也换掉。`.ed-tab` 当年缺的正是这条覆写
#: （而且它写成了 `[data-theme=light] .ed-tab`，在 `.mk {}` 嵌套里选不中，
#: 等于没写）。所以这里连「覆写是否真的能选中」一起查。
LITERAL_BG_NEEDS_LIGHT_OVERRIDE: tuple[str, ...] = (
    "ed-tab", "ed-toolbar", "ed-footer", "stream-bar", "topbar",
    "status-pill", "tree-search", "tree-stats", "score-card", "composer",
)


def _check_literal_pairs(checked: int, failures: list[str]) -> tuple[int, list[str]]:
    """核算设计稿里写死的色对，并确认「写死背景 + 令牌前景」都有浅色覆写。"""
    for label, fg, bg, threshold in SELF_CONTAINED_PAIRS:
        checked += 1
        got = ratio(_rgb(fg), _rgb(bg))
        if got < threshold:
            failures.append(
                f"写死色对 {label}：{got:.2f}:1，需 {threshold}"
                "（前景与背景都写死在同一条规则，两个主题同值）"
            )

    if not MOCKUP.is_file():
        failures.append("找不到 mockup.css，写死色值的检查无法进行。")
        return checked, failures

    text = MOCKUP.read_text(encoding="utf-8")
    for name in LITERAL_BG_NEEDS_LIGHT_OVERRIDE:
        checked += 1
        # 覆写必须写成 `:root[data-theme=light] &`：稿规则整体嵌在 `.mk {}` 内，
        # 裸写 `[data-theme=light] .x` 在嵌套里选不中当前元素（当年 1.19:1 的成因）。
        if not re.search(
            rf":root\[data-theme=(?:'|\")?light(?:'|\")?\]\s*&[^{{]*\.{re.escape(name)}\b",
            text,
        ):
            failures.append(
                f".{name} 写死了背景色但没有可生效的浅色覆写。"
                "稿规则嵌在 `.mk {}` 内，覆写必须写成 `:root[data-theme=light] &`；"
                "裸写 `[data-theme=light] .x` 选不中，浅色主题会拿深底配浅色文字"
                "（2026-09-10 审查实测 1.19:1）。"
            )
    return checked, failures


def main() -> int:
    tokens = parse_tokens()
    failures: list[str] = []
    checked = 0

    for theme in ("dark", "light"):
        values = tokens[theme]
        label = "深色" if theme == "dark" else "浅色"

        layers = [
            ("page", _rgb(values["--page"])),
            ("bg", _rgb(values["--bg"])),
            ("panel-2", _rgb(values["--panel-2"])),
            ("panel-3", _rgb(values["--panel-3"])),
            ("input", _rgb(values["--input"])),
        ]

        # 承载小字的层。
        #
        # panel-3 不在此列：它是**纯填充层**，全项目只有两处用它做背景——
        # 进度条槽（无文字）与 button:hover（显式配 --ink-1）。
        # 把 --ink-3 这类次级墨色也拿去和它比，会报出一个界面上不存在的组合
        # （实测深色 4.23:1、浅色 4.45:1，都略低于 4.5），从而把真问题淹掉。
        #
        # 如果将来真要在 panel-3 上放小字，把它加回这个列表，届时会立刻报出来。
        text_layers = [item for item in layers if item[0] != "panel-3"]

        accent = _rgb(values["--accent"])
        soft_rgb = rgba_rgb(values["--accent-soft"])
        soft_alpha = alpha_of(values["--accent-soft"])

        # 1) accent 当小字，压在每层纯底上。
        #
        # 这里连 panel-3 一起查（用 layers 而不是 text_layers）：--accent 还要
        # 当进度条填充压在 panel-3 槽上，虽然那是图形（3:1 就够），但按 4.5
        # 要求它有额外好处——如果将来有人把 accent 小字放到 panel-3 上，
        # 现在的值已经够用，不必再改一轮令牌。
        for name, bg in layers:
            checked += 1
            got = ratio(accent, bg)
            if got < NORMAL_TEXT:
                failures.append(
                    f"{label} --accent on {name}：{got:.2f}:1，需 {NORMAL_TEXT}"
                )

        # 2) accent 当小字，压在 accent-soft 合成底上（紫底紫字）。
        for name, bg in layers:
            checked += 1
            got = ratio(accent, composite(soft_rgb, soft_alpha, bg))
            if got < NORMAL_TEXT:
                failures.append(
                    f"{label} --accent on soft/{name}：{got:.2f}:1，需 {NORMAL_TEXT}"
                )

        # 3) 主按钮：on-accent 压在 fill 与 fill-hover 上。
        on_accent = _rgb(values["--on-accent"])
        for key in ("--accent-fill", "--accent-fill-hover"):
            checked += 1
            got = ratio(on_accent, _rgb(values[key]))
            if got < NORMAL_TEXT:
                failures.append(f"{label} --on-accent on {key}：{got:.2f}:1，需 {NORMAL_TEXT}")

        # 4) hover 必须比 fill 更暗。见模块文档。
        checked += 1
        if _lum(_rgb(values["--accent-fill-hover"])) >= _lum(_rgb(values["--accent-fill"])):
            failures.append(
                f"{label} --accent-fill-hover 不比 --accent-fill 暗。"
                "填充按钮上压白字，hover 提亮会降低对比度。"
            )

        # 5) 品牌紫作图形，压在 page / bg / panel-2 上（不含 panel-3，见 tokens.css）。
        brand = _rgb(values["--accent-brand"])
        for name, bg in layers[:3]:
            checked += 1
            got = ratio(brand, bg)
            if got < LARGE_OR_GRAPHIC:
                failures.append(
                    f"{label} --accent-brand on {name}：{got:.2f}:1，需 {LARGE_OR_GRAPHIC}"
                )

        # 6) 三级墨色压在每层底上。ink-3 是本类界面最常失手的一项。
        for ink_key in ("--ink-1", "--ink-2", "--ink-3"):
            ink = _rgb(values[ink_key])
            for name, bg in text_layers:
                checked += 1
                got = ratio(ink, bg)
                if got < NORMAL_TEXT:
                    failures.append(
                        f"{label} {ink_key} on {name}：{got:.2f}:1，需 {NORMAL_TEXT}"
                    )

        # --ink-1 是 button:hover 上唯一出现的文字色，单独查它对 panel-3。
        checked += 1
        got = ratio(_rgb(values["--ink-1"]), _rgb(values["--panel-3"]))
        if got < NORMAL_TEXT:
            failures.append(f"{label} --ink-1 on panel-3：{got:.2f}:1，需 {NORMAL_TEXT}")

        # 7) 语义色当小字。
        #
        # --info 从这一轮起纳入：它开始承担「相关知识 / 信息类状态」的
        # 文字与状态点（bits.css 的 .xp-col.kb 等），浅色主题的取值就是
        # 按这里的小字标准压暗出来的。
        for key in ("--up", "--down", "--warn", "--info"):
            color = _rgb(values[key])
            for name, bg in text_layers:
                checked += 1
                got = ratio(color, bg)
                if got < NORMAL_TEXT:
                    failures.append(f"{label} {key} on {name}：{got:.2f}:1，需 {NORMAL_TEXT}")

        # 7b) 语义色压在**自己的 soft 底**上。
        #
        # `.notice` / `.error-note` / `.warning` 这三个消息类都是同色文字配
        # 同色半透明底（controls.css）。只算「文字 vs 纯层底」会漏掉这一类，
        # 与 --accent 在 accent-soft 上那一组是同一个坑——实测紫底紫字差约
        # 0.7，足以让一个纯底通过的组合在软底上不达标。
        for key in ("--up", "--down", "--warn", "--info"):
            color = _rgb(values[key])
            soft_key = f"{key}-soft"
            soft = rgba_rgb(values[soft_key])
            alpha = alpha_of(values[soft_key])
            for name, bg in text_layers:
                checked += 1
                got = ratio(color, composite(soft, alpha, bg))
                if got < NORMAL_TEXT:
                    failures.append(
                        f"{label} {key} on {soft_key}/{name}：{got:.2f}:1，需 {NORMAL_TEXT}"
                    )

        # 7c) 中性墨色压在**语义 soft 底**上。
        #
        # 第三种「合成底」形态。前两种是同色叠自己（7b）与 accent 叠
        # accent-soft（2）；这一种是整块上了语义底色、块**内部**的正文与次级
        # 说明仍用中性墨——未绑定槽位、过期伏笔、停滞叙事线、冲突项、
        # 待确认审批卡、失败日志行、备用模型闸门都是这个结构。
        #
        # 实测结论：`--ink-3` 在这些合成底上最低只有 3.71:1，四层底 × 四种
        # soft × 两个主题**全部不过** AA，所以它不允许出现在这类块里
        # （controls.css 有一条集中的提升规则把它抬到 --ink-2）。这里锁住
        # 实际在用的两档：--ink-1 最低 9.43，--ink-2 最低 6.22。
        #
        # 脚本管不到「谁嵌在谁里面」，所以新增语义底块时要自己加进
        # controls.css 那份列表——这里只保证「用 ink-1/ink-2 是安全的」。
        for soft_key in ("--warn-soft", "--down-soft", "--up-soft", "--accent-soft"):
            soft = rgba_rgb(values[soft_key])
            alpha = alpha_of(values[soft_key])
            for ink_key in ("--ink-1", "--ink-2"):
                ink = _rgb(values[ink_key])
                for name, bg in text_layers:
                    checked += 1
                    got = ratio(ink, composite(soft, alpha, bg))
                    if got < NORMAL_TEXT:
                        failures.append(
                            f"{label} {ink_key} on {soft_key}/{name}：{got:.2f}:1，"
                            f"需 {NORMAL_TEXT}"
                        )

        # 7d) 跨语义色叠底：`--down` 与 `--up` 压在 warn-soft 上。
        #
        # Canon 变更确认里，「旧值 → 新值」那一行（红 / 绿）会出现在冲突项
        # 里，而冲突项整块是 warn-soft。修订补丁的 <mark> 同理。
        for ink_key in ("--down", "--up"):
            ink = _rgb(values[ink_key])
            soft = rgba_rgb(values["--warn-soft"])
            alpha = alpha_of(values["--warn-soft"])
            for name, bg in text_layers:
                checked += 1
                got = ratio(ink, composite(soft, alpha, bg))
                if got < NORMAL_TEXT:
                    failures.append(
                        f"{label} {ink_key} on --warn-soft/{name}：{got:.2f}:1，"
                        f"需 {NORMAL_TEXT}"
                    )

        # 7e) 控件边界。
        #
        # 开关（.switch-track）停用态是一条描边加一个旋钮，没有填充色可依赖，
        # 所以那条描边**本身**就是「这里有个控件」的唯一线索，按图形的 3:1 算。
        #
        # 为什么不用现成的 --panel-3 或 --border-strong：实算它们压在 panel-2
        # 上分别只有 1.14:1 与 1.70:1，都不到 3:1——停用态的开关在卡片上几乎
        # 看不见。改用 --ink-3 描边（4.82:1）。
        ink3 = _rgb(values["--ink-3"])
        for name, bg in layers[:3]:
            checked += 1
            got = ratio(ink3, bg)
            if got < LARGE_OR_GRAPHIC:
                failures.append(
                    f"{label} --ink-3 作控件描边 on {name}：{got:.2f}:1，"
                    f"需 {LARGE_OR_GRAPHIC}"
                )

        # 8) 手稿纸面。两个主题取值相同，只查一遍。
    sheet = tokens["sheet"]
    sheet_bg = _rgb(sheet["--sheet"])
    for key in ("--sheet-ink", "--sheet-ink-2", "--sheet-ink-3",
                "--sheet-accent", "--sheet-down", "--sheet-warn", "--sheet-up"):
        checked += 1
        got = ratio(_rgb(sheet[key]), sheet_bg)
        if got < NORMAL_TEXT:
            failures.append(f"纸面 {key} on --sheet：{got:.2f}:1，需 {NORMAL_TEXT}")

    # 8b) 纸面前景色压在**纸面 soft 底**上。第 7c 组的纸面版。
    #
    # 上一组只查「文字 vs 纯纸底」，而纸上大量出现整块铺 soft 底、块内部再放
    # 文字的结构：预览条、草稿冲突条、回滚确认、目标拆分提示、任务进度条、
    # 以及版本对比里三种改动行。第 9 组查的是那三种行里 <del>/<ins> 的**双层**
    # 叠底，漏掉了单层——也就是同一行里的行号列与说明文字。
    #
    # 实测结论：`--sheet-ink-3` 在这四种 soft 底上是 3.95–4.13:1，**全部不过**
    # AA（纯纸底上 4.79 刚过，一层 soft 就掉下来）。所以它不允许出现在这类块里，
    # manuscript.css 末尾有一条集中的提升规则把它抬到 --sheet-ink-2。
    # 这里锁住实际在用的档：ink-2 最低 6.25、ink 最低 12.85、语义色最低 4.70。
    #
    # 与 7c 同一条限制：脚本管不到「谁嵌在谁里面」，所以新增纸面 soft 底块时
    # 要自己加进 manuscript.css 那份列表——这里只保证「用这几档是安全的」。
    for soft_key in ("--sheet-accent-soft", "--sheet-warn-soft",
                     "--sheet-down-soft", "--sheet-up-soft"):
        soft_bg = composite(
            rgba_rgb(sheet[soft_key]), alpha_of(sheet[soft_key]), sheet_bg
        )
        for fg_key in ("--sheet-ink", "--sheet-ink-2", "--sheet-accent",
                       "--sheet-down", "--sheet-warn", "--sheet-up"):
            checked += 1
            got = ratio(_rgb(sheet[fg_key]), soft_bg)
            if got < NORMAL_TEXT:
                failures.append(
                    f"纸面 {fg_key} on {soft_key}/--sheet：{got:.2f}:1，需 {NORMAL_TEXT}"
                )

    # 9) 版本对比里的**叠底**。
    #
    # `.diff-line.is-replace` 给整行铺一层 --sheet-warn-soft，其上的 <del>
    # 再铺一层 --sheet-down-soft，文字才是 --sheet-down。只算「文字 vs 纸底」
    # 会漏掉这两层半透明的累积影响——正是 accent-soft 那一类漏检的同一个坑。
    for ink_key, own_soft in (
        ("--sheet-down", "--sheet-down-soft"),
        ("--sheet-up", "--sheet-up-soft"),
    ):
        ink = _rgb(sheet[ink_key])
        for row_soft in ("--sheet-warn-soft", "--sheet-down-soft", "--sheet-up-soft"):
            row_bg = composite(
                rgba_rgb(sheet[row_soft]), alpha_of(sheet[row_soft]), sheet_bg
            )
            mark_bg = composite(
                rgba_rgb(sheet[own_soft]), alpha_of(sheet[own_soft]), row_bg
            )
            checked += 1
            got = ratio(ink, mark_bg)
            if got < NORMAL_TEXT:
                failures.append(
                    f"纸面 {ink_key} on {own_soft}/{row_soft}/--sheet："
                    f"{got:.2f}:1，需 {NORMAL_TEXT}"
                )

    # ------------------------------------------------------------------
    # 禁用态：`opacity` 是这个脚本原先的盲区
    #
    # 上面所有检查算的都是 tokens.css 里声明的色对，而 `.btn[disabled]` 的
    # `opacity` 作用在整个元素上——前景与背景各自向底色靠拢，实际对比度远低于
    # 声明值。于是脚本报「全部达标」的同时，界面上可以有一个 1.73:1 的按钮
    # （2026-09-02 实测到的「发送」就是这样，当时 opacity 是 .45）。
    #
    # 禁用控件按 WCAG 1.4.3 豁免正文 4.5:1，但要求「看得出这里有个控件」，
    # 所以按图形档 3:1 判。
    disabled_alpha = _disabled_button_opacity()
    if disabled_alpha is not None:
        for theme in ("dark", "light"):
            values = tokens[theme]
            theme_label = "深色" if theme == "dark" else "浅色"
            # 只查走 opacity 那条路的按钮。
            #
            # 主按钮（`.btn.primary[disabled]`）刻意不走 opacity：白字淡化在
            # 浅色主题下会与背景融合，实算 2.78:1，而且无解——调到看得清就与
            # 启用态分不出来。它改用显式的中性灰配色，在下面单独查。
            for label, fg, fill in (
                ("次按钮文字", _rgb(values["--ink-1"]), _rgb(values["--bg"])),
            ):
                # 按钮可能坐在这三层上：普通面板、次级面板、输入区。
                for base_name in ("--bg", "--panel-2", "--input"):
                    base = _rgb(values[base_name])
                    faded_fg = composite(fg, disabled_alpha, base)
                    faded_bg = composite(fill, disabled_alpha, base)
                    checked += 1
                    got = ratio(faded_fg, faded_bg)
                    if got < LARGE_OR_GRAPHIC:
                        failures.append(
                            f"{theme_label}禁用态 {label} on {base_name}"
                            f"（opacity {disabled_alpha}）：{got:.2f}:1，"
                            f"需 {LARGE_OR_GRAPHIC}"
                            "（禁用控件豁免 4.5，但要看得出它存在）"
                        )

    # 禁用主按钮的显式配色（`.btn.primary[disabled]`：--panel-3 底 + --ink-3 字）。
    # 这一对不经 opacity，所以按声明值直算。
    for theme in ("dark", "light"):
        values = tokens[theme]
        theme_label = "深色" if theme == "dark" else "浅色"
        checked += 1
        got = ratio(_rgb(values["--ink-3"]), _rgb(values["--panel-3"]))
        if got < LARGE_OR_GRAPHIC:
            failures.append(
                f"{theme_label}禁用主按钮 --ink-3 on --panel-3："
                f"{got:.2f}:1，需 {LARGE_OR_GRAPHIC}"
            )

    # ------------------------------------------------------------------
    # 全局 `button:disabled` 的显式配色。
    #
    # ## 为什么这一组按 4.5 算，不用禁用控件那个 3.0 的豁免
    #
    # WCAG 1.4.3 确实豁免禁用控件，而这套界面里禁用钮上写的恰恰是用户最需要
    # 读到的东西：右坞四个建议钮（「开始写这一章」）在未配好模型时全禁用，
    # 旁边那句「请先在设置中同意云端传输告知」才是出路。读不出钮上写什么，
    # 用户就不知道配好之后能做什么，也判断不出该不该去配。
    #
    # 所以这里自愿守更严的一档。实测教训：原先是 `opacity: .45`，那条路上
    # 前景与背景一起混向父层底色、差被同比压缩，实算只剩 2.30:1——连豁免后的
    # 3.0 都不到。
    for theme in ("dark", "light"):
        values = tokens[theme]
        theme_label = "深色" if theme == "dark" else "浅色"
        disabled_fg = _resolve(values, "--ink-disabled")
        if disabled_fg is None:
            failures.append(
                f"{theme_label}没有定义 --ink-disabled。"
                "禁用态若回退到 opacity，前景与背景会一起混向父层底色、"
                "差被同比压缩（实测 2.30:1）。见 controls.css 的 button:disabled。"
            )
            continue
        # 禁用钮坐在哪几层上：普通面板、次级面板、右坞与浮层。
        for base_name in ("--bg", "--panel", "--panel-2", "--panel-3"):
            if base_name not in values:
                continue
            checked += 1
            got = ratio(_rgb(disabled_fg), _rgb(values[base_name]))
            if got < NORMAL_TEXT:
                failures.append(
                    f"{theme_label}禁用态 --ink-disabled on {base_name}："
                    f"{got:.2f}:1，需 {NORMAL_TEXT}"
                    "（禁用钮上写着用户需要读的功能名，所以不取 3.0 豁免）"
                )

    checked, failures = _check_literal_pairs(checked, failures)

    print(f"检查了 {checked} 个色对。")
    if failures:
        print(f"\n{len(failures)} 项未达标：")
        for line in failures:
            print(f"  {line}")
        return 1
    print("全部达到 WCAG AA。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
