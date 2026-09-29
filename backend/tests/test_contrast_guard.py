"""对比度守卫：让 `scripts/check-contrast.py` 真的会被跑到。

## 为什么这条守卫必须存在

脚本本身早就写好了，覆盖 200 多个色对，实算 WCAG AA。但它一直是**手动跑**的：
`docs/history/ui-implementation-handoff.md:120` 写着「改任何色值后必须跑」，
`docs/history/ui-redesign-mapping.md:310` 也写着，`CLAUDE.md` 的交付纪律也在说这件事。

反复写「必须跑」正说明它不会自动被跑。代价是实测出来的：2026-09-10 的 UI 审查
在浅色主题下量到章节条文本对比度 **1.19:1**——底几乎和字一个颜色。那个缺陷从进
主干到被发现，中间所有 pytest 与 vitest 全绿，因为没有任何自动化在调这个脚本。

所以按 CLAUDE.md 那句「用测试守住，比 code review 可靠」，把脚本挂进 pytest。
它跑得很快（纯算术，无 IO 之外的开销），没有理由不每次都跑。

## 为什么 import 而不是 subprocess

同进程 import 能直接拿到失败明细并原样报出来，`pytest -x` 定位一步到位；
子进程只能拿到退出码和一段 stdout，还要再解析。脚本本身没有副作用（只读 CSS），
import 是安全的。

文件名带连字符（`check-contrast.py`），不是合法的模块名，所以用
`importlib.util.spec_from_file_location` 按路径加载，而不是 `import`。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check-contrast.py"


def _load_script() -> ModuleType:
    """按路径加载 `check-contrast.py`。"""
    spec = importlib.util.spec_from_file_location("check_contrast_script", SCRIPT)
    if spec is None or spec.loader is None:
        pytest.fail(f"无法加载对比度脚本：{SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    # 注册进 sys.modules：脚本内部若有 dataclass / 类型解析会回查自身模块。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_contrast_script_exists() -> None:
    """脚本本身必须在。

    单独一条而不是并进下面：脚本被移动或改名时，这里给出的信息比
    「main() 返回 1」清楚得多。
    """
    assert SCRIPT.is_file(), (
        f"找不到对比度脚本：{SCRIPT}\n"
        "它被移动或改名了。规格 18.6 与 tokens.css 文件头都承诺「全部色对经脚本实算」，"
        "这条守卫是那句承诺的执行者，不要连同脚本一起删。"
    )


def test_all_color_pairs_meet_wcag_aa(capsys: pytest.CaptureFixture[str]) -> None:
    """全部色对达 WCAG AA。

    失败时把脚本自己打印的明细一并带出来——那份明细已经写清了「哪个色对、
    实测多少、需要多少」，重述一遍只会丢信息。
    """
    module = _load_script()
    exit_code = module.main()
    output = capsys.readouterr().out

    assert exit_code == 0, (
        "对比度未全部达到 WCAG AA。明细：\n\n"
        f"{output}\n"
        "不要通过放宽阈值或从检查清单里删条目来让它变绿——那两个数字"
        "（正文 4.5:1、大字与图形 3:1）来自 WCAG，不是本项目可以商量的。"
        "改色值后重跑：python scripts/check-contrast.py"
    )


def test_literal_color_pairs_are_covered() -> None:
    """写死色值的盲区检查必须还在。

    ## 为什么单独钉这一条

    脚本原先只读 `tokens.css` 的变量对，而设计稿拷贝里有一批规则把十六进制值
    直接写在规则内——那些**整个不在视野里**。1.19:1 那个缺陷正是如此：
    `.ed-tab` 写死深底 `#0d1320`，文字取 `var(--text)` 跟着主题变浅，
    浅色下两者撞在一起。

    补上的检查有两组，都容易在后续重构里被顺手删掉（看起来像「多余的硬编码
    清单」），所以这里钉住它们的存在与非空。
    """
    module = _load_script()

    assert getattr(module, "SELF_CONTAINED_PAIRS", ()), (
        "SELF_CONTAINED_PAIRS 空了或被删。\n"
        "这一组核算「前景与背景都写死在同一条 CSS 规则」的色对，它们不经令牌，"
        "所以上面按 tokens.css 变量做的检查一个都覆盖不到。"
    )
    assert getattr(module, "LITERAL_BG_NEEDS_LIGHT_OVERRIDE", ()), (
        "LITERAL_BG_NEEDS_LIGHT_OVERRIDE 空了或被删。\n"
        "这一组守的是「写死背景 + 令牌前景」必须有可生效的浅色覆写。"
        "判据是存在性而非比值：缺覆写时浅色主题会拿深底配浅色文字。"
    )


def test_light_override_must_be_nesting_aware() -> None:
    """浅色覆写的写法必须能在 `.mk {}` 嵌套里选中。

    ## 这一条守的是一个反直觉的坑

    稿规则整体嵌在 `.mk { … }` 内。在嵌套里写 `[data-theme=light] .ed-tab`
    展开成「`.mk` 后代里同时是 `[data-theme=light]` 后代的 `.ed-tab`」——
    而 `data-theme` 挂在 `:root` 上，是 `.mk` 的**祖先**，选不中。

    也就是说：覆写写了，看着合理，但一行都没生效。这正是 1.19:1 的直接成因。
    正确写法是 `:root[data-theme=light] &`，显式把当前嵌套位置代入。

    这条测试直接验证守卫**能抓到**退化写法：把正则拿来对一段退化样本匹配，
    匹配不上才算守卫有效。不这么验，守卫可能因为正则写错而永远为真。
    """
    module = _load_script()
    import re

    names = module.LITERAL_BG_NEEDS_LIGHT_OVERRIDE
    assert "ed-tab" in names, (
        "`.ed-tab` 不在 LITERAL_BG_NEEDS_LIGHT_OVERRIDE 里。"
        "它是 1.19:1 那个实测缺陷的原始位置，是这份清单存在的理由，不要移除。"
    )

    pattern = (
        r":root\[data-theme=(?:'|\")?light(?:'|\")?\]\s*&[^{]*\.ed-tab\b"
    )
    # 退化写法：缺 `:root` 与 `&`，在嵌套里选不中。守卫必须**匹配不上**。
    assert re.search(pattern, "[data-theme=light] .ed-tab{background:#f7f7f8}") is None, (
        "守卫的正则把退化写法也当成合格覆写了。\n"
        "`[data-theme=light] .ed-tab` 在 `.mk {}` 嵌套里选不中——data-theme 挂在 "
        ":root 上，是 .mk 的祖先。放过这种写法，等于这条守卫不存在。"
    )
    # 正确写法必须匹配得上，否则守卫会对合规代码误报。
    assert re.search(pattern, ":root[data-theme=light] & .ed-tab{background:#f7f7f8}"), (
        "守卫的正则连正确写法都匹配不上，会对合规代码误报。"
    )
