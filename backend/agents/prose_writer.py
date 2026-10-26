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
- ProseDraft：正文初稿（content + word_count + paragraph_count）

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
import re
import threading
from typing import Any

from agents.base import AgentExecutionResult, AgentOutputFormatError, BaseAgent
from agents.prompt_loader import load_prompt_metadata
from providers.base import CompletionRequest, ModelProvider, ProviderError, ProviderErrorType
from schemas.writing import ProseDraft
from utils.async_bridge import ensure_single_thread_executor, run_coroutine_sync

_BRIDGE_EXECUTOR: Any = None
_BRIDGE_LOCK = threading.Lock()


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
            "output_schema": json.dumps(
                self.output_schema.model_json_schema(), ensure_ascii=False, indent=2
            ),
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

    def _execute(self, prompt: str, retry_count: int):
        response = run_coroutine_sync(
            self._provider.complete(
                CompletionRequest(
                    model_name=self.model_id.split("/", 1)[-1],
                    system_prompt=None,
                    messages=[{"role": "user", "content": prompt}],
                    max_output_tokens=self._output_tokens(8192),  # 正文可能较长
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
                retryable=response.usage.output_tokens < self._output_tokens(8192),
            ) from error

        if not isinstance(payload, dict):
            raise AgentOutputFormatError("模型响应顶层必须是 JSON 对象。")

        # 先校验原始字段与类型，再从完整正文复核统计；不信任模型自报字数。
        draft = self.output_schema.model_validate(payload)
        draft = draft.model_copy(update={
            "word_count": len(re.findall(r"[\u4e00-\u9fff]", draft.content)),
            "paragraph_count": len([p for p in re.split(r"\n\s*\n", draft.content) if p.strip()]),
        })
        target, tolerance = getattr(self, "_target_words", None), getattr(self, "_word_tolerance", None)
        if target and target > 0 and tolerance is not None and 0 <= tolerance < 1:
            lower, upper = int(target * (1 - tolerance)), int(target * (1 + tolerance))
            if not lower <= draft.word_count <= upper:
                raise AgentOutputFormatError(
                    f"正文实测{draft.word_count}个汉字，要求{lower}到{upper}字。请完整展开全部场景，使整章达到目标；不得修改统计数字冒充完成。",
                    retryable=response.usage.output_tokens < self._output_tokens(8192),
                )
        return AgentExecutionResult(
            output=draft,
            usage=response.usage,
        )
