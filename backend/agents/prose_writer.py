"""正文写手 Agent（规格 8.1 第 9 步）。

prose_writer Agent 根据章节蓝图、节奏计划、伏笔计划与约束，生成章节正文初稿。

输入：
- context_packet：已确认的设定与正文上下文
- chapter_blueprint：章节蓝图（Planning Crew 产出）
- pacing_plan：节奏计划（pacing_controller 产出）
- foreshadow_plan：伏笔计划（foreshadow_tracker 产出）
- character_constraints：角色约束（character_keeper 产出）
- worldbuilding_constraints：世界观约束（worldbuilding_keeper 产出）

输出：
- ProseDraft：正文初稿（content + word_count + paragraph_count）。字数与段数一律由
  本地按 content 统计，模型自报的数字从未被采用。

## 两种输出模式（2026-10-26 起）

按生效版本在 meta.yaml 里声明的 `output`（`json` / `plain_text`）决定，新建版本从
来源继承；没有声明的旧版本，才看本次渲染的模板里有没有 Schema：

- 纯文本（v2 起的默认）：模型只输出正文本身，请求不带 `response_schema`，本地组装
  `ProseDraft`。整章正文塞进 JSON 字符串有三个代价：截断即整次作废（半个 JSON
  解析不了）、有的服务商拒绝 JSON Schema、转义让输出 Token 白白变多。
- JSON（v1）：模板里渲染了 `output_schema` 时沿用原解析路径。作者可能在 Prompt
  编辑器里固定了 v1 或基于 v1 建了自己的版本，那些版本不能因为改造而坏掉。

纯文本路径在截断时从断点续写（`MAX_CONTINUATIONS` 次为限），JSON 路径不续写：
半截 JSON 没有可靠的断点。

Prompt 必须强调：
1. 严格遵循蓝图的场景列表与关键节拍
2. 实现 reader_pull 的钩子（opening_hook + ending_hook）
3. 埋伏笔（plant）与回收伏笔（payoff）
4. 遵守角色与世界观约束
5. 文笔要求（`shared/style_reminder.md`）与风格档案 / 创作基线

## 为什么第 5 条必须存在

在它接进来之前，写手收到的唯一「风格」输入是采样温度 0.9：prompt 的 7 条
规则全是结构合规（遵蓝图、覆节拍、埋伏笔、别违约束），句子层指导为零。
后果不是「偶尔写得平」，而是**结构必然合规、文笔完全随模型默认分布**——
而模型的默认分布正是「AI 味」的定义。

`style_profile` 与 `craft_reference` 此前只用于事后检测与阈值判定
（`AiStyleDetectorAgent`、`CraftReferenceService.*_threshold`），生成端看不到。
于是「爽点间隔 2400 字」这类要求只能在成文后被审出来，无法在写的时候被遵守，
而修订循环只能定点改，改不动整章的语感。
"""

from __future__ import annotations

from utils.json_text import fence_body
import json
import logging
import re
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
    reasoning_split_note,
)
from schemas.writing import ProseDraft
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync
from utils.prose_budget import (
    ProseTokenBudget,
    ceiling_shortfall_message,
    prose_token_budget,
    tokens_for_words,
)

logger = logging.getLogger(__name__)

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()

#: 一次整章最多从断点续写几次。每次续写都是一次完整计费调用，且上下文随已写
#: 正文变长；两次之后还写不完，多半是模型上限或思考设置不适合整章，继续续写
#: 只是在烧钱，应当让作者换模型或调目标字数。
MAX_CONTINUATIONS = 2

#: 续写时为「收尾」留的最少字数。前文已接近目标上限时，剩余字数可能是 0，
#: 但被截断的正文仍缺结尾场景与章末钩子；按 0 申请额度会让续写必然再被截断。
MIN_CONTINUATION_WORDS = 600

#: 截断续写的指令。不复用 `v1_continue.md`：那份是编辑器光标续写用的，要求 JSON
#: 且明确禁止收尾，而这里恰恰要写完全章。放在模块常量而不是 v*.md：
#: Prompt 编辑器按 v*.md 收集版本，单独一份文件会被当成可选的整章模板。
CONTINUE_INSTRUCTION = (
    "上面的正文因输出长度上限在断点处被截断。请从断点接着写完本章，不重复前文，"
    "按蓝图完成剩余场景与章末钩子。从断点之后写起，只输出正文本身，不加标题、说明、"
    "代码块或任何包装。"
)

#: 句末标点。只有一段时按它截断；「」』紧跟在句号后面时整体保留。
_SENTENCE_END = "。！？…」』"

#: 去重时最多比对多长的前后缀。续写偶尔会把前文最后一两段再抄一遍，
#: 超过这个长度的重复已经不是「接得不齐」，而是模型没理解续写，不再替它修。
_OVERLAP_LIMIT = 2000


def _trim_edges(text: str) -> str:
    """只去掉首尾的换行与半角空格。

    **不能用 `.strip()`**：`\\u3000` 是 Unicode 空白，会把首段的全角缩进一起删掉
    （章节 DTO 曾因 `str_strip_whitespace` 每次保存删一次，见 `test_prose_whitespace.py`）。
    """
    return text.strip("\r\n ")


def _clean_plain_text(text: str) -> str:
    """纯文本响应的外壳清理：首尾空行、代码块围栏、整段 JSON 包装。

    整段 `{"content": ...}` 只认这一种形状并取 `content`：模型习惯性按旧格式输出时
    不该让整章作废。顶层是 JSON 对象却没有可用的 `content` 时明确报错——
    把一段 JSON 当正文交付，字数闸门可能恰好放行。
    """
    cleaned = _trim_edges(text)
    if cleaned.startswith("```"):
        cleaned = _trim_edges("\n".join(fence_body(cleaned.splitlines())))
    # 正文不会以 { 开头；以它开头又解析不了的是半截 JSON，不能当正文交付——
    # 没设目标字数时字数闸门不生效，一个「{"」就会作为整章进入审稿。
    if cleaned.startswith("{"):
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型返回的是不完整的 JSON（{error.msg}），不是正文。本模板要求只输出正文本身。"
            ) from error
        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型返回了 JSON 而不是正文。本模板要求只输出正文本身。")
        content = payload.get("content")
        if not isinstance(content, str) or not _trim_edges(content):
            raise AgentOutputFormatError(
                "模型返回了 JSON 对象而不是正文，且对象里没有可用的 content。"
                "本模板要求只输出正文本身。"
            )
        return _trim_edges(content)
    return cleaned


def _keep_complete_part(text: str) -> str:
    """截断的正文只保留完整的部分。

    多段时去掉最后一个不完整段落（截断点后面那段一定没写完）；只有一段时截到
    最后一个句末标点。都找不到就返回空串——半句话接不上，续写会从一个错位的
    断点开始。原文恰好以换行结尾说明最后一段已经写完，整段保留。
    """
    if text.endswith("\n"):
        return _trim_edges(text)
    body = _trim_edges(text)
    cut = body.rfind("\n")
    if cut > 0:
        return _trim_edges(body[:cut])
    last = max(body.rfind(mark) for mark in _SENTENCE_END)
    if last < 0:
        return ""
    end = last + 1
    # 句号后紧跟的闭引号属于同一句（「……。」），一起保留。
    while end < len(body) and body[end] in "」』":
        end += 1
    return body[:end]


def _paragraph_separator(text: str) -> str:
    """沿用前文的段落分隔：有空行分段就用空行，否则单换行。"""
    return "\n\n" if "\n\n" in text else "\n"


def _drop_repeated_head(previous: str, continuation: str) -> str:
    """续写开头若重复了前文末尾，去掉重复部分。

    从长到短找最长的「前文后缀 = 续写前缀」；只认 8 字以上的重复，
    更短的重合（一个「他」、一个句号）是正常行文。先原样比，再忽略续写开头的
    缩进比一次（模型重抄上一段时常会补上或丢掉全角缩进）。没有重复时
    续写原样保留，包括它自己的首段缩进。
    """
    head = continuation.lstrip("\r\n")
    limit = min(len(previous), len(head), _OVERLAP_LIMIT)
    for size in range(limit, 7, -1):
        if previous.endswith(head[:size]):
            return _trim_edges(head[size:])
    stripped_prev = previous.rstrip()
    stripped_head = head.lstrip(" 　")
    limit = min(len(stripped_prev), len(stripped_head), _OVERLAP_LIMIT)
    for size in range(limit, 7, -1):
        if stripped_prev.endswith(stripped_head[:size]):
            return _trim_edges(stripped_head[size:])
    return _trim_edges(continuation)


def _bridge_executor() -> Any:
    """模块级单例桥执行器，惰性创建。"""
    return ensure_single_thread_executor(
        lambda: _BRIDGE_EXECUTOR,
        _set_bridge_executor,
        _BRIDGE_LOCK,
        thread_name_prefix="prose_writer-bridge",
    )


def _set_bridge_executor(executor: Any) -> None:
    global _BRIDGE_EXECUTOR
    _BRIDGE_EXECUTOR = executor


def _length_requirement(
    target_words: int | None, tolerance: float | None
) -> str:
    """把目标字数渲染成给模型看的篇幅要求。

    目标字数缺失时**不编一个数字**：写「约 3000 字」会把一个未配置的项目
    伪装成已配置，用户改了设置也看不出没生效。这种情况下明说没有硬性要求，
    让模型按蓝图的场景量自行决定——那是它唯一能依据的东西。

    容差直接摊开成区间：只给「±20%」要模型自己算，而算错的代价是整章重写。
    """
    if not target_words or target_words <= 0:
        return (
            "本章没有设定目标字数，按 `chapter_blueprint.scene_list` 的场景量"
            "自行决定篇幅，把每个场景写完整即可。"
        )

    if tolerance and tolerance > 0:
        low = int(target_words * (1 - tolerance))
        high = int(target_words * (1 + tolerance))
        return (
            f"本章目标 {target_words} 字（中文字符数，不含标点与空格），"
            f"可接受区间 {low} 到 {high} 字。低于目标一半会被判为「正文没写完」"
            "并阻断提交，所以务必把蓝图里的场景全部写完。"
        )

    return (
        f"本章目标 {target_words} 字（中文字符数，不含标点与空格）。"
        "低于目标一半会被判为「正文没写完」并阻断提交。"
    )


#: 未配置时给模型的措辞。与 `_length_requirement` 同一个道理：**明说没有**，
#: 不编一个看起来合理的默认档案——编了会让未配置的项目伪装成已配置，
#: 用户改了设置也看不出没生效。
_NOT_CONFIGURED = "未配置。"


def _render_style_profile(profile: dict[str, Any] | None) -> str:
    """把 StyleProfile 渲染成给模型看的文本。

    不直接 `json.dumps` 整个档案：那份 JSON 里绝大多数字段是 0（默认值），
    真正被蒸馏出来的只有几项，裸 JSON 会让「统计出来的 0」与「没统计」
    看起来一样，模型只能猜。这里只摊开有意义的项，并把小数换算成模型
    能直接执行的说法（比例 → 百分比、均值 → 「大约多少字」）。
    """
    if not profile:
        return _NOT_CONFIGURED

    lines: list[str] = []
    sample = profile.get("sample_word_count") or 0
    source = profile.get("source_type") or "preset"
    lines.append(f"- 样本来源：{source}，样本量约 {sample} 字。")

    sentence = profile.get("sentence_length") or {}
    if sentence.get("mean"):
        detail = f"- 句长：均值约 {sentence['mean']:.0f} 字"
        # p10/p90 决定「起伏有多大」，比方差直观：模型能直接照着写长短句。
        if sentence.get("p10") and sentence.get("p90"):
            detail += f"，短句约 {sentence['p10']:.0f} 字，长句约 {sentence['p90']:.0f} 字"
        lines.append(detail + "。请贴近这个分布，不要写成匀速的中长句。")

    paragraph = profile.get("paragraph_length") or {}
    if paragraph.get("mean"):
        lines.append(f"- 段落长度：均值约 {paragraph['mean']:.0f} 字。")

    syntax = profile.get("syntax") or {}
    if syntax.get("dialogue_ratio"):
        lines.append(f"- 对白占比：约 {syntax['dialogue_ratio'] * 100:.0f}%。")

    vocabulary = profile.get("vocabulary") or {}
    if vocabulary.get("modifier_density"):
        lines.append(
            f"- 修饰语密度：约 {vocabulary['modifier_density'] * 100:.0f}%。"
            "高于这个值就是形容词堆砌。"
        )

    emotion = profile.get("emotion") or {}
    if emotion.get("direct_naming_ratio") is not None and emotion.get("direct_naming_ratio"):
        # 这一项直接对应 style_reminder 第 7 条（不要用总结句代替场景），
        # 所以要把「这个数越低越好」说出来，否则模型会把它当成配额去凑。
        lines.append(
            f"- 直接命名情绪的比例：约 {emotion['direct_naming_ratio'] * 100:.0f}%。"
            "这是本作品既有的水平，不要超过它——超过意味着你在用「他很愤怒」"
            "这类总结句代替场景。"
        )

    if len(lines) == 1:
        # 只剩样本来源那一行，说明档案存在但没有任何可用统计。
        # 明说这件事，好过给一份看起来有内容的空档案。
        return (
            f"{lines[0]}\n- 该档案没有可用的统计项（可能样本量过小），"
            "请按通用文风要求写。"
        )
    return "\n".join(lines)


def _render_author_preferences(preferences: list[dict[str, Any]] | None) -> str:
    """把作者偏好渲染成逐条要求。取数与筛选在 `services.author_preferences`。

    每条写成「偏好 → 怎么做」：只给观察到的模式、不给动作，模型只能自己猜
    该怎么执行。没有偏好时明说没有，不编几条「常见偏好」凑数。
    """
    if not preferences:
        return "（作者没有录入写作偏好。）"
    lines: list[str] = []
    for item in preferences:
        pattern = str(item.get("observed_pattern") or "").strip()
        if not pattern:
            continue
        action = str(item.get("suggested_action") or "").strip()
        lines.append(f"- {pattern}" + (f"——{action}" if action else ""))
    return "\n".join(lines) if lines else "（作者没有录入写作偏好。）"


def _render_recurring_phrases(phrases: list[str] | None) -> str:
    """近几章反复出现的短语（`services.phrase_repetition` 数出来的）。

    没有时明说没有：空着不写，模型分不清是「查过了没有」还是「没查」。
    """
    items = [str(p).strip() for p in (phrases or []) if str(p).strip()]
    if not items:
        return "（最近几章没有跨章反复出现的短语。）"
    return "\n".join(f"- {item}" for item in items)


def _render_craft_reference(craft: dict[str, Any] | None) -> str:
    """把 CraftReference 渲染成给模型看的文本。

    同样不裸 dump：CraftReference 的字段全部允许留空，未填项在 JSON 里是
    null，一份只填了两项的基线会被 20 个 null 淹掉。

    刻意不渲染 `CraftReference.genre`：题材是规格 29.2 的普通配置项，
    「不是 Agent 决策」，而它进 prompt 的合法通道是 29.4 的
    `genre_profiles/*.yaml`（`style_hints`、`common_pitfalls`，注入审校）。
    把裸题材串直接递给写手是绕开那条通道，且会踩
    `test_creation_params.py::test_agents_do_not_reference_creation_params_as_decision_fields`
    ——那条守卫按字段名扫 agents/，与 CraftReference 的同名字段无法区分。
    """
    if not craft:
        return _NOT_CONFIGURED

    lines: list[str] = []
    if craft.get("core_appeal"):
        lines.append(
            f"- 核心爽点：{craft['core_appeal']}。本章至少要有一处正面提供它。"
        )

    pacing = craft.get("pacing") or {}
    if pacing.get("payoff_interval_words"):
        lines.append(
            f"- 爽点间隔：约每 {pacing['payoff_interval_words']} 字兑现一次。"
            "本章长度超过这个数值时，中途必须安排兑现，不要全章铺垫到最后一句。"
        )
    conflict = pacing.get("conflict_mix") or {}
    mix_parts = [
        f"人物冲突 {conflict['character'] * 100:.0f}%" if conflict.get("character") else "",
        f"环境冲突 {conflict['environment'] * 100:.0f}%" if conflict.get("environment") else "",
        f"内心冲突 {conflict['self_conflict'] * 100:.0f}%" if conflict.get("self_conflict") else "",
    ]
    mix_text = "、".join(part for part in mix_parts if part)
    if mix_text:
        lines.append(f"- 冲突配比：{mix_text}。")

    arc = craft.get("protagonist_arc") or {}
    if arc.get("wants"):
        lines.append(f"- 主角诉求：{arc['wants']}。")
    if arc.get("obstacle"):
        lines.append(f"- 主要阻碍：{arc['obstacle']}。")
    if arc.get("cost_per_volume"):
        lines.append(
            f"- 每卷代价：{arc['cost_per_volume']}。代价要在正文里被看见——"
            "主角一路顺利是最容易失去读者的写法。"
        )

    golden = craft.get("golden_finger") or {}
    if golden.get("what"):
        detail = f"- 金手指：{golden['what']}"
        if golden.get("limits"):
            detail += f"；限制：{golden['limits']}（限制必须在正文里生效，不能只写在设定里）"
        lines.append(detail + "。")

    hard = craft.get("hard_constraints") or []
    if hard:
        lines.append("- 硬约束：" + "；".join(str(item) for item in hard) + "。")

    if not lines:
        return "已创建但所有字段为空，按通用文风要求写。"
    return "\n".join(lines)


class ProseWriterAgent(BaseAgent[ProseDraft]):
    """正文写手 Agent。

    根据蓝图、节奏、伏笔、约束生成章节正文初稿。
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_id: str,
        model_config_id: str | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        max_cost: float | None = None,
        model_max_output_tokens: int | None = None,
        max_attempts: int = 3,
    ) -> None:
        super().__init__(
            agent_id="prose_writer",
            # 与 draft_revisor 同一处修正：`creative_writing` 不是合法槽位，
            # 库里 `agents.prose_writer.capability_slot` 是 `creative_longform`。
            # 详细理由见 draft_revisor.py 同一行的注释。
            capability_slot="creative_longform",
            output_schema=ProseDraft,
            model_id=model_id,
            model_config_id=model_config_id,
            price_input_per_1m=price_input_per_1m,
            price_output_per_1m=price_output_per_1m,
            max_cost=max_cost,
            model_max_output_tokens=model_max_output_tokens,
            max_attempts=max_attempts,
        )
        self._provider = provider
        #: 渲染进模板的 Schema 文本。它是否出现在本次渲染结果里，就是「这份模板
        #: 要不要 JSON」的判据（见 `_detect_output_mode`）。
        self._schema_text = json.dumps(
            self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
        )
        self._json_mode = False
        self._continued = False

    def write_prose(
        self,
        *,
        context_packet: str,
        chapter_blueprint: dict[str, Any],
        pacing_plan: dict[str, Any],
        foreshadow_plan: dict[str, Any],
        character_constraints: list[dict[str, Any]],
        worldbuilding_constraints: list[dict[str, Any]],
        chapter_target_words: int | None = None,
        chapter_word_tolerance: float | None = None,
        style_profile: dict[str, Any] | None = None,
        craft_reference: dict[str, Any] | None = None,
        creative_requirements: str | None = None,
        author_preferences: list[dict[str, Any]] | None = None,
        recurring_phrases: list[str] | None = None,
        job_id: str | None = None,
        node_name: str | None = None,
    ):
        """执行正文写作，返回 Envelope[ProseDraft]。

        `chapter_target_words` 是用户设的单章目标字数（规格 29.2）。它此前没
        传进来，写手因此对篇幅毫无概念，却在章节详情接口里按这个数字被判
        「严重超短 = 写手没写完」（规格 29.3）。由外部传入而不是查库：
        本目录受架构守卫，不得访问数据库。

        `style_profile` 与 `craft_reference` 同理由外部传入（架构守卫禁止本
        目录访问数据库），由 `ProseWriterAdapter` 从工作流 state 取。
        两者都可以为 None——用户没配置时如实告诉模型「未配置」，不编默认值。
        """
        context = {
            "context_packet": context_packet,
            "chapter_blueprint": json.dumps(chapter_blueprint, ensure_ascii=False, indent=2),
            "pacing_plan": json.dumps(pacing_plan, ensure_ascii=False, indent=2),
            "foreshadow_plan": json.dumps(foreshadow_plan, ensure_ascii=False, indent=2),
            "character_constraints": json.dumps(
                character_constraints, ensure_ascii=False, indent=2
            ),
            "worldbuilding_constraints": json.dumps(
                worldbuilding_constraints, ensure_ascii=False, indent=2
            ),
            # v1 模板用它（JSON 路径）；v2 不引用，未引用的键加载器直接忽略。
            "output_schema": self._schema_text,
            "length_requirement": _length_requirement(
                chapter_target_words, chapter_word_tolerance
            ),
            # 数字同时供本地终验，不能只留在自然语言提示里。
            "chapter_target_words": chapter_target_words,
            "chapter_word_tolerance": chapter_word_tolerance,
            # 题材 / 视角 / 场景数 / 章末钩子，已由编排层渲染好（规格 29.2）。
            # None 时同样明说未设置，不编默认值。
            "creative_requirements": creative_requirements
            or "（作者没有设置题材、视角、场景数或章末钩子方面的要求。）",
            "author_preferences": _render_author_preferences(author_preferences),
            "recurring_phrases": _render_recurring_phrases(recurring_phrases),
            # 渲染成文本而不是 json.dumps：理由见两个 _render_* 函数的说明。
            "style_profile": _render_style_profile(style_profile),
            "craft_reference": _render_craft_reference(craft_reference),
        }
        scenes = chapter_blueprint.get("scene_list") or []
        if chapter_target_words and scenes:
            context["length_requirement"] += f"本章共有{len(scenes)}场，平均每场约{round(chapter_target_words / len(scenes))}字；展开每场动作、阻力、对白与结果，不要把整章压成梗概。"
        return self.run(context, job_id=job_id, node_name=node_name)

    def run(self, context, *, job_id=None, node_name=None):
        self._target_words = context.get("chapter_target_words")
        self._word_tolerance = context.get("chapter_word_tolerance")
        return super().run(context, job_id=job_id, node_name=node_name)

    # ---------- 输出模式与额度 ----------

    def _build_prompt_for_retry(self, base_prompt: str, retry_count: int, errors: list[str]) -> str:
        # 模式在每次 run 的第一次尝试定下，之后的重试沿用：meta.yaml 与 .md 都是现读的，
        # 长跑中改配置不能让同一次 run 的两次尝试判出不同的模式。
        if retry_count == 0:
            self._detect_output_mode(base_prompt)
        return super()._build_prompt_for_retry(base_prompt, retry_count, errors)

    def _detect_output_mode(self, base_prompt: str) -> None:
        """meta.yaml 里该版本声明的 `output` 优先；没声明的旧版本按渲染结果里有没有 Schema 判。

        回退分支留给声明字段出现之前、作者基于 v1 新建的版本：它们的模板仍渲染 Schema，
        判成 JSON 是对的。声明了不认识的值时不猜，`_execute` 里明确失败。
        """
        from prompt_versions import OUTPUT_MODES, version_output

        self._mode_error = None
        declared = version_output(self.prompt_version, load_prompt_metadata(self.agent_id))
        if declared is None:
            self._json_mode = self._schema_text in base_prompt
        elif declared in OUTPUT_MODES:
            self._json_mode = declared == "json"
        else:
            self._json_mode = False
            self._mode_error = (
                f"正文写手 Prompt 版本 {self.prompt_version} 声明的输出形式「{declared}」无法识别，"
                f"只支持 {'、'.join(sorted(OUTPUT_MODES))}。请在 Prompt 编辑器里检查该版本。"
            )

    def _strict_output_reminder(self, base_prompt: str) -> str:
        if self._json_mode:
            return super()._strict_output_reminder(base_prompt)
        return (
            "只输出正文本身：不要 JSON、不要标题、不要说明文字、不要代码块。"
            "按篇幅要求把蓝图里的场景全部写完。"
        )

    def _worth_retrying(self, error: Exception) -> bool:
        # 续写过就不再整章重来：续写的每一轮都已计费，整章重写要把这些钱再花一遍，
        # 而失败原因（上限、思考设置、字数）换个提示多半也不会变。让作者决定。
        if self._continued:
            return False
        return BaseAgent._worth_retrying(error)

    def _budget(self) -> ProseTokenBudget:
        return prose_token_budget(getattr(self, "_target_words", None),
                                  getattr(self, "_word_tolerance", None))

    def _check_ceiling(self, budget: ProseTokenBudget) -> None:
        """模型上限连正文都放不下时，在发请求之前失败（不重试）。"""
        shortfall = ceiling_shortfall_message(
            budget, getattr(self, "_target_words", None), self.model_max_output_tokens)
        if shortfall is not None:
            # INVALID_REQUEST 不在本层重试白名单里：换个提示也放不下。
            raise ProviderError(ProviderErrorType.INVALID_REQUEST, shortfall)
        ceiling = self.model_max_output_tokens
        if ceiling and ceiling < budget.preferred_tokens:
            logger.info(
                "正文写手：模型输出上限 %s 够正文估计的 %s，但不够再加思考预留（共 %s），"
                "照常发请求；若模型开着思考，正文可能被截断后续写。",
                ceiling, budget.body_tokens, budget.preferred_tokens,
            )

    def _complete(self, messages: list[dict[str, Any]], max_tokens: int) -> CompletionResponse:
        """发一次纯文本请求。流式截断带着已生成正文时，转成与非流式同形的截断响应。"""
        try:
            return run_coroutine_sync(
                self._provider.complete(
                    CompletionRequest(
                        model_name=self.model_id.split("/", 1)[-1],
                        system_prompt=None,
                        messages=messages,
                        max_output_tokens=self._output_tokens(max_tokens),
                        temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    )
                ),
                _bridge_executor,
            )
        except ProviderError as error:
            if error.finish_reason == "length" and error.partial_text and error.usage is not None:
                return CompletionResponse(
                    text=error.partial_text, model_name=self.model_id, usage=error.usage,
                    raw_meta={"finish_reason": "length"},
                )
            raise

    # ---------- 执行 ----------

    def _execute(self, prompt: str, retry_count: int):
        self._continued = False
        if getattr(self, "_mode_error", None):
            # 配置错，换个提示也修不好：INVALID_REQUEST 不在重试白名单里。
            raise ProviderError(ProviderErrorType.INVALID_REQUEST, self._mode_error)
        budget = self._budget()
        self._check_ceiling(budget)
        if self._json_mode:
            return self._execute_json(prompt, budget)
        return self._execute_plain(prompt, budget)

    def _execute_plain(self, prompt: str, budget: ProseTokenBudget):
        """纯文本路径：先记账，再清理外壳；截断时从断点续写。"""
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        response = self._complete(messages, budget.preferred_tokens)
        # 先记账再解析（架构守卫强制）：清理或校验失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)
        spent = response.usage
        truncated = response.raw_meta.get("finish_reason") == "length"
        try:
            text = self._usable_text(response.text or "", truncated, response.usage)
        except AgentOutputFormatError as error:
            # 与 JSON 路径同一判据：输出用满了额度，换个提示重来多半还是用满。
            error.retryable = error.retryable and (
                response.usage.output_tokens < self._output_tokens(budget.preferred_tokens))
            raise

        rounds = 0
        while truncated:
            if rounds >= MAX_CONTINUATIONS:
                raise self._exhausted(rounds, text, response.usage)
            over = self._over_budget()
            if over is not None:
                # 用量已在 _charge 里累计，异常不再带 usage，免得 run() 重复记账。
                raise ProviderError(
                    ProviderErrorType.INVALID_REQUEST,
                    f"正文在第 {rounds + 1} 段被输出上限截断，续写前已超出成本上限，未再续写。",
                    finish_reason="length",
                )
            self._continued = True
            rounds += 1
            response = self._complete(
                [*messages, {"role": "assistant", "content": text},
                 {"role": "user", "content": CONTINUE_INSTRUCTION}],
                self._continuation_tokens(budget, text),
            )
            self._charge(response.usage)
            spent = _add_usage(spent, response.usage)
            truncated = response.raw_meta.get("finish_reason") == "length"
            piece = (_keep_complete_part(response.text or "") if truncated
                     else _clean_plain_text(response.text or ""))
            piece = _drop_repeated_head(text, piece)
            if piece:
                text = text + _paragraph_separator(text) + piece

        return AgentExecutionResult(output=self._assemble(text), usage=spent)

    def _usable_text(self, raw: str, truncated: bool, usage: TokenUsage) -> str:
        """第一次响应里能用的正文。截断时只留完整部分，一个完整句子都没有就失败。"""
        if not truncated:
            text = _clean_plain_text(raw)
            if not text:
                raise ProviderError(ProviderErrorType.EMPTY_RESPONSE,
                                    "模型返回了空正文。" + reasoning_split_note(usage))
            return text
        # 原样交给 _keep_complete_part：它要看原文是否以换行结尾来判断末段写没写完。
        kept = _keep_complete_part(raw.lstrip("\r\n "))
        if kept.startswith("{") or kept.startswith("```"):
            # 模型没照纯文本模板写、又被截断：半截 JSON 或代码块没有可靠的断点。
            kept = ""
        if not kept:
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "正文在第一个完整句子之前就被输出上限截断，没有可以续写的断点。"
                + reasoning_split_note(usage)
                + "可以调大写手模型的输出上限，或在模型配置里降低思考。",
                finish_reason="length",
            )
        return kept

    def _continuation_tokens(self, budget: ProseTokenBudget, text: str) -> int:
        """每次续写按剩余所需申请额度；没有目标字数时沿用整章偏好值。"""
        if budget.upper_words is None:
            return budget.preferred_tokens
        written = _han_count(text)
        remaining = max(budget.upper_words - written, MIN_CONTINUATION_WORDS)
        return tokens_for_words(remaining) + (budget.preferred_tokens - budget.body_tokens)

    def _exhausted(self, rounds: int, text: str, usage: TokenUsage) -> ProviderError:
        return ProviderError(
            ProviderErrorType.INVALID_RESPONSE,
            f"正文续写 {rounds} 次后仍被输出上限截断（已写 {_han_count(text)} 个汉字），"
            "本次没有交付正文，已产生的用量已记账。"
            + reasoning_split_note(usage)
            + "可以给写手换一个输出上限更高的模型、在模型配置里降低思考，或调低本章目标字数。",
            finish_reason="length",
        )

    def _assemble(self, text: str) -> ProseDraft:
        """本地组装 ProseDraft：字数、段数从正文统计，再按目标区间终验。

        拼接过的整章同样要过这道终验。续写过的不重试由 `_worth_retrying` 负责。
        """
        draft = ProseDraft(content=text, word_count=_han_count(text),
                           paragraph_count=_paragraph_count(text))
        self._check_range(draft, retryable=True)
        return draft

    def _check_range(self, draft: ProseDraft, *, retryable: bool) -> None:
        """字数终验：低于下限作废重写，高于上限照常交付。

        两边不对称是刻意的（2026-10-26）。偏短通常是把整章压成梗概，只有重写能改；
        偏长是写多了，作者删比整章重写便宜得多，而重写一次要再付全部输出额度。
        规格 29.3 本就把 too_long 定为 minor：章节详情的字数报告会照常标出，不静默。
        """
        target, tolerance = getattr(self, "_target_words", None), getattr(self, "_word_tolerance", None)
        if target and target > 0 and tolerance is not None and 0 <= tolerance < 1:
            lower, upper = int(target * (1 - tolerance)), int(target * (1 + tolerance))
            if draft.word_count < lower:
                raise AgentOutputFormatError(
                    f"正文实测{draft.word_count}个汉字，要求{lower}到{upper}字。请完整展开全部场景，使整章达到目标；不得修改统计数字冒充完成。",
                    retryable=retryable,
                )
            if draft.word_count > upper:
                logger.info("正文写手：实测 %s 个汉字，高于上限 %s，照常交付，由字数报告标为偏长。",
                            draft.word_count, upper)

    def _execute_json(self, prompt: str, budget: ProseTokenBudget):
        """v1 的 JSON 路径。只把额度换成按目标字数计算，其余与改造前一致。"""
        max_tokens = self._output_tokens(budget.preferred_tokens)
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=self._output_tokens(budget.preferred_tokens),
                    temperature=float(load_prompt_metadata(self.agent_id)["temperature_hint"]),
                    response_schema=self.output_schema.model_json_schema(),
                )
            ),
            _bridge_executor,
        )

        # 成本闸门要算上失败的那几次：解析失败也已经花了钱（规格 3.3）。
        self._charge(response.usage)

        stripped = (response.text or "").strip()
        if not stripped:
            raise ProviderError(ProviderErrorType.EMPTY_RESPONSE, "模型返回了空内容。")

        # 去除可能的代码块标记
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            stripped = "\n".join(
                fence_body(lines)
            ).strip()

        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as error:
            raise AgentOutputFormatError(
                f"模型响应不是合法 JSON（{error.msg}，第 {error.lineno} 行第 {error.colno} 列）。",
                retryable=response.usage.output_tokens < max_tokens,
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        # 先校验原始字段与类型，再从完整正文复核统计；不信任模型自报字数。
        draft = self.output_schema.model_validate(payload)
        draft = draft.model_copy(update={
            "word_count": _han_count(draft.content),
            "paragraph_count": _paragraph_count(draft.content),
        })
        self._check_range(draft, retryable=response.usage.output_tokens < max_tokens)
        return AgentExecutionResult(
            output=draft,
            usage=response.usage,
        )


def _han_count(text: str) -> int:
    """目标字数的计数口径：只数汉字，不含标点与空格（规格 29.3）。"""
    return len(re.findall(r"[一-鿿]", text))


def _paragraph_count(text: str) -> int:
    return len([p for p in re.split(r"\n\s*\n", text) if p.strip()])


def _add_usage(left: TokenUsage, right: TokenUsage) -> TokenUsage:
    return TokenUsage(
        input_tokens=left.input_tokens + right.input_tokens,
        output_tokens=left.output_tokens + right.output_tokens,
        cached_tokens=left.cached_tokens + right.cached_tokens,
        reasoning_tokens=left.reasoning_tokens + right.reasoning_tokens,
    )
