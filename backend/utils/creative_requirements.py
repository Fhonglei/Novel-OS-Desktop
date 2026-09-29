"""把作品的创作参数渲染成给模型看的一段中文要求（规格 29.2）。

## 补的是什么

`genre`、`pov_mode`、`hook_required`、`scenes_per_chapter_min/max` 能在作品设置里
存、能改，但此前**不进生成链**：写手与章节规划拿到的输入与这些参数无关。用户
把「强制章末钩子」关掉、把视角改成第一人称，写出来的东西完全一样。

## 为什么是一段渲染好的文字，而不是把参数原样塞进 JSON

规划 Crew 拿的是整个 `intent_request` 的 `json.dumps`，参数进 payload 后模型会
看到一串 `"hook_required": true`、`"pov_mode": "third_limited"`——枚举值是给
程序看的，模型得猜它是什么意思。这里把每一项翻成一句能执行的要求。

## 只陈述用户的设定，不编写作规则

规格 29.4 的题材配置（`genre_profiles/*.yaml`：审校权重、节奏标准、必备要素）
不存在。这里只告诉模型「本作品是什么题材」，不替题材编一套写法——编出来的规则
会被模型当成作者的要求执行。没设（`default`）的项不写，不编默认值。

纯函数，不查库：写手在 `agents/` 下，受架构守卫约束。
"""

from __future__ import annotations

from typing import Any, Mapping

#: 与前端作品设置（`ProjectSettingsPanel.tsx` 的 GENRES）同一套取值。
#: 表外的自定义题材原样显示——用户写什么就是什么。
GENRE_LABELS: dict[str, str] = {
    "fantasy": "玄幻",
    "urban": "都市",
    "mystery": "悬疑",
    "scifi": "科幻",
}

POV_REQUIREMENTS: dict[str, str] = {
    "first": "第一人称：全程用「我」叙述，只写叙述者能看到、听到、想到的东西，不进入其他角色的内心。",
    "third_limited": "第三人称限制视角：用第三人称叙述，同一场景内只跟随一个视角人物，只写他能感知与所想；"
                     "其他角色的内心只能通过言行推断，不直接写出。",
    "third_omniscient": "第三人称全知视角：可以在场景间切换并写出多个角色的内心，但同一段内不要来回跳视角。",
}

#: 这几项之外的参数不在这里渲染：字数有自己的渲染（`prose_writer._length_requirement`），
#: 候选数、修订轮数、预算是编排参数，模型不需要知道。
CREATIVE_PARAM_KEYS: tuple[str, ...] = (
    "genre",
    "pov_mode",
    "hook_required",
    "scenes_per_chapter_min",
    "scenes_per_chapter_max",
)


def render_creative_requirements(params: Mapping[str, Any] | None) -> str:
    """渲染成若干条「- 」开头的要求；一项都没有时明说「未设置」。"""
    params = params or {}
    lines: list[str] = []

    genre = str(params.get("genre") or "").strip()
    if genre and genre != "default":
        lines.append(f"- 题材：{GENRE_LABELS.get(genre, genre)}。")

    pov = params.get("pov_mode")
    if pov in POV_REQUIREMENTS:
        lines.append(f"- 叙述视角：{POV_REQUIREMENTS[pov]}")

    low = params.get("scenes_per_chapter_min")
    high = params.get("scenes_per_chapter_max")
    if isinstance(low, int) and isinstance(high, int) and low > 0 and high >= low:
        count = f"{low} 个" if low == high else f"{low} 到 {high} 个"
        lines.append(f"- 场景数：本章安排 {count}场景。")

    hook = params.get("hook_required")
    if hook is True:
        lines.append("- 章末钩子：必须有。本章结尾要留下让读者想读下一章的悬念、反转或未决冲突，不要以总结或平稳收束结尾。")
    elif hook is False:
        lines.append("- 章末钩子：不强制。本章可以自然收束，不必为了悬念硬造转折。")

    if not lines:
        return "（作者没有设置题材、视角、场景数或章末钩子方面的要求。）"
    return "\n".join(lines)
