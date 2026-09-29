"""Prompt 变量与 shared 片段的登记表。

规格依据：第 28.1 节（prompt 存独立文件）、28.3 节（`{{变量名}}` 占位，
由 Context Builder 填充）、28.5 节（禁止项）。

## 为什么要分成两个集合

28.3 说 `{{}}` 由 Context Builder 填充，但 `shared/` 片段（通用输出格式要求、
红线提醒、文风提醒）是 prompt 加载器拼进去的，Context Builder 根本不知道
它们存在。两种填充源共用同一套 `{{}}` 语法。

不分开的后果是两类故障混成一个报错：将来那条「Context Builder 有没有把
变量都供上」的检查会跟 Context Builder 要 `output_format_json`；反过来，
加载器漏拼片段也会被算成「Context Builder 少给了一个变量」。排查时得先
猜是哪一类。

因此语法保持同一套（造第二种括号会让扫描逻辑分叉），但填充源在代码里
显式分成两个集合，且要求交集为空。

## 本模块的位置

放在 `backend/` 下、与 `prompts/` 目录同层，不塞进任何 Agent 实现：
这是关于 prompt 目录整体的元数据，任何一个 Agent 都不拥有它。
"""

from __future__ import annotations

from pathlib import Path
from prompt_versions import PROMPTS_ROOT

#: prompt 文件根目录（规格 28.1 的目录结构）。
PROMPTS_DIR = PROMPTS_ROOT

#: shared 片段目录。
SHARED_DIR = PROMPTS_DIR / "shared"

#: 由 **Context Builder** 填充的变量。
#:
#: 前六个是规格 28.3 明列的「必须支持的通用变量」，其余是各 Agent 自己的
#: 输入。清单是下限不是上限：新 Agent 需要新变量时加在这里，同时它必须
#: 出现在该 prompt 的 INPUT 段（有测试钉住两边一致）。
CONTEXT_VARIABLES: frozenset[str] = frozenset(
    {
        # --- 规格 28.3 的通用变量 ---
        "context_packet",
        "chapter_goal",
        "redlines",
        "style_profile",
        "output_schema",
        "previous_findings",
        #: E1 创作基线（用户手填的题材、核心爽点、爽点间隔、主角代价）。
        #:
        #: 与 `style_profile` 分成两个变量而不是合并：前者是**实测统计**
        #: （句长、对白占比，由既有正文蒸馏），后者是**用户意图**
        #: （这本书要给读者什么）。合并会让「档案缺失」与「基线未填」
        #: 这两种不同的降级情形无法分别提示。
        #:
        #: 写手必须拿到它的理由：`core_appeal` 与 `payoff_interval_words`
        #: 决定本章要不要在中途兑现爽点。此前这两个值只用于阈值判定
        #: （`CraftReferenceService.pacing_threshold`），生成端看不到，
        #: 于是「爽点间隔」只能事后被审出来，无法事前被写进去。
        "craft_reference",
        # --- 意图分发（规格 4.5） ---
        "user_message",
        #: 对话历史。**不进 ContextPacket** —— 规格 11.2 的 10 类来源是
        #: 封闭集合，历史作为独立变量注入（见 W5 的 build_for_chat 说明）。
        "recent_turns",
        #: 16 个意图及判定要点，由 `IntentType` 与 `INTENT_LABELS` 生成，
        #: 不在 prompt 里手抄。
        "intent_catalog",
        #: 用户在输入框旁边选的档位（「回答」/「写正文」）翻译成的一句话。
        #:
        #: 它是**先验，不是结论**：同一句话在两种档位下可以落到不同意图，
        #: 但档位盖不过话本身 —— 用户选着「写正文」却问「第 3 章讲了什么」，
        #: 那是在提问。档位由服务层翻译成自然语言而不是直接传枚举，是为了让
        #: 「这是倾向、判据仍是原话」这层语义在 prompt 里说得明白。
        "requested_action",
        # --- 对话回复（规格 3.1 `conversation_reasoning` 槽位、4.1 用途清单） ---
        #: 本轮怎么答：是哪一类问题、要不要依据数据。
        #:
        #: 由服务层按已判定的意图给出，**不让 Agent 自己决定**。意图已经由
        #: `intent_dispatcher` 判过一次，再让回复 Agent 重判一遍，两次结论
        #: 不一致时无法确定该信哪个（规格 7.5：确定性的事不交给 Agent）。
        "reply_task",
        #: 服务层查库拿到的真实结果，已渲染成文本。
        #:
        #: 必须由外部喂进来：Agent 不查库（架构守卫）。这个变量的存在本身
        #: 就是「不许编」的落点 —— 回复里出现了它没有的东西就是编的，
        #: 由 `ConversationReply.grounded_in` 把这件事变成可核对的。
        "retrieved_data",
        # --- 设定整理（规格 5.2） ---
        "source_text",
        #: 16 类资产，由 `AssetType` 与 `ASSET_TYPE_LABELS` 生成。
        "asset_type_catalog",
        #: 每类资产的 payload 字段名、类型、必填与否，由 `PAYLOAD_MODELS`
        #: 反射生成（`schemas.bible.describe_payload_fields`）。
        #:
        #: 与 `asset_type_catalog` 分成两个变量而不是合成一个：前者是
        #: 「能选哪些类型」，后者是「选定之后能填哪些字段」。合起来会让
        #: 那份清单同时承担两件事，而只有本变量需要随 payload 契约变动。
        #:
        #: 缺了它的后果实测过：模型只知道类型名，字段名只能凭空造，落库时
        #: `extra="forbid"` 逐字拒收，一份文档的世界规则 10 块全灭。
        "asset_payload_fields",
        "target_asset_type",
        # --- 大纲导演（规格 7.1、13 章、12.3 节） ---
        #: 结构化任务：本次要产出哪一层、覆盖哪几章、卷号、目标分层。
        #: 这些是确定性约束，由服务层算好（规格 7.5），不让 Agent 自行决定。
        "outline_task",
        #: 已完成章节。近纲不得与既成事实矛盾。
        "completed_chapters",
        #: 现有大纲的只读快照，含 revision —— Agent 拿不到数据库，
        #: 填 expected_revision 只能依赖这份快照。
        "existing_outlines",
        #: 停滞叙事线告警（规格 12.3），由 NarrativeLineService 计算。
        "stall_alerts",
        # --- 规划链路四 Agent（W24） ---
        #: 章节蓝图（规格 8.1 步骤 6），由 planning_crew 产出。
        "chapter_blueprint",
        #: 节奏计划（规格 8.1 步骤 5），由 pacing_controller 产出。
        "pacing_plan",
        #: 伏笔计划（规格 8.1 步骤 6），由 foreshadow_tracker 产出。
        "foreshadow_plan",
        #: 角色约束（规格 8.1 步骤 7），由 character_keeper 产出。
        "character_constraints",
        #: 世界观约束（规格 8.1 步骤 7），由 worldbuilding_keeper 产出。
        "worldbuilding_constraints",
        #: 本章篇幅要求，由 `projects.chapter_target_words` 与
        #: `chapter_word_tolerance` 渲染而成（规格 29.2）。
        #:
        #: 必须作为独立变量注入：写手此前完全收不到目标字数，却在章节详情
        #: 接口里按它被判「严重超短 = 写手没写完」（规格 29.3）。渲染逻辑在
        #: `agents/prose_writer._length_requirement`，未配置时明说没有硬性
        #: 要求而不编一个数字——编了会让未配置的项目伪装成已配置。
        "length_requirement",
        #: 题材、叙述视角、场景数、章末钩子（规格 29.2），由
        #: `utils.creative_requirements.render_creative_requirements` 渲染。
        #: 此前这四项能存能改却不进生成链，用户关掉「强制章末钩子」毫无效果。
        "creative_requirements",
        #: 作者偏好档案里已转正的条目，逐条「偏好——怎么做」（规格第 10 章第 14 类）。
        #: 取数规则见 `services.author_preferences`，渲染见 `prose_writer._render_author_preferences`。
        "author_preferences",
        #: 最近几章在至少两章里出现过的短语，由 `services.phrase_repetition` 数出来。
        #: 写手照着上下文里的前文写，会把口头禅一章章继承下去，单章审校拦不住。
        "recurring_phrases",
        # --- 审校链路（W24 步骤 10-12） ---
        #: 正文初稿（规格 8.1 步骤 9，write_prose 产出）。
        "prose_draft",
        #: 审校 Findings（规格 8.1 步骤 13，aggregate_findings 汇总）。
        "findings",
        # --- 选区 / 光标分支（规格 6） ---
        #: 这次总结的对象是整章还是一段选区，以及它在本章的位置。
        #:
        #: 必须显式告诉模型：一段选区前后文都不在，模型不知道这件事就会为了让
        #: 摘要读起来完整而脑补上下文——而作者会把那份摘要当成「我写了什么」。
        "scope_note",
        #: 光标之前的正文。续写从它的最后一个字之后接着写。
        "preceding_text",
        #: 用户对这次操作的额外要求。可空。
        "instruction",
        # --- 记忆 Agent（规格 5.4、17.3；提交后闭环第 2 项） ---
        #: 本章已提交的正文。
        #:
        #: 不复用 `source_text`：那个变量的语义是「用户交给 Agent 的一段素材」
        #: （设定整理、摘要都用它）。这里的输入必定是**已提交章节的完整正文**，
        #: 两者混用会让「这段文字可能是残缺选区」那类提示写不清楚。
        "chapter_text",
        #: 这是哪一章（章号 + 标题）。提取出的每条变更都要落到具体章节，
        #: 模型在引原文时也要知道自己在读第几章。
        "chapter_label",
        #: 本项目已登记的 Canon 实体清单（id | 名字 | 当前字段值）。
        #:
        #: 必须由外部喂进来：Agent 不查库（架构守卫），而 `updates.entity_id`
        #: 必须是真实 `bible_assets.asset_id` —— 编出来的 id 会在用户勾选
        #: 之后才在写入时失败。
        "known_entities",
    }
)

#: 由 **prompt 加载器**填充的 shared 片段：变量名 → `shared/` 下的文件名。
#:
#: 这是「**可用**片段」的登记表，不是「已被引用」的登记表。
#:
#: `style_reminder` 曾长期无人引用（写手类 Agent 未落地时的遗留）。现已由
#: `prose_writer` 在 RULES 第 6 节引用 —— 那是「生成端零文笔控制」的修复：
#: 在此之前写手收到的唯一风格输入是采样温度，句子层要求（句长起伏、
#: 少用总结句、对白区分度）一条都没进过 prompt，于是结构必然合规、
#: 文笔完全随模型默认分布，而后者正是「AI 味」的来源。
#:
#: 双向一致检查（有测试）针对**磁盘 ↔ 本登记表**，不针对登记表 ↔ 引用。
SHARED_FRAGMENTS: dict[str, str] = {
    "output_format_json": "output_format_json.md",
    "redline_reminder": "redline_reminder.md",
    "style_reminder": "style_reminder.md",
}

#: 两个填充源的并集。prompt 里出现的每个 `{{变量}}` 都必须在此集合内。
ALL_PROMPT_VARIABLES: frozenset[str] = CONTEXT_VARIABLES | frozenset(SHARED_FRAGMENTS)

#: 规格 28.2 的五段结构，顺序即要求的顺序。
REQUIRED_SECTIONS: tuple[str, ...] = ("ROLE", "INPUT", "RULES", "OUTPUT", "EXAMPLES")

#: `meta.yaml` 的字段（规格 28.1）。
REQUIRED_META_FIELDS: tuple[str, ...] = (
    "agent_id",
    "current_version",
    "versions",
    "requires_json_output",
    "temperature_hint",
)


def fragment_path(variable: str) -> Path:
    """shared 片段变量对应的磁盘路径。"""
    return SHARED_DIR / SHARED_FRAGMENTS[variable]


def agent_prompt_dirs() -> list[Path]:
    """`prompts/` 下每个 agent_id 目录（排除 `shared/`）。"""
    if not PROMPTS_DIR.is_dir():
        return []
    return sorted(
        path
        for path in PROMPTS_DIR.iterdir()
        if path.is_dir() and path.name != "shared"
    )
