"""AI Studio 对话模式的契约层。

规格依据：
- 第 4.5 节（1 个 Intent Dispatcher，16 个意图，`unknown` 必须反问用户）。
- 第 4.6 节（15 张 Action Card，输出不能只是文本）。
- 第 4.3 节（10 类可触发操作，全部需用户确认）。
- 第 5.2 节（自然语言录入 → SettingProposal → Candidate/Plan 提案）。
- 第 10.1 节（三层分层：candidate 不影响后续生成，除非用户确认）。

## 三个枚举的关系

意图（16）、卡片（15）、可触发操作（10）是三个不同的集合，互相不是
一一对应：

- **意图**回答「用户这句话想干什么」，由 Intent Dispatcher 判定。
- **卡片**回答「这条回复能让用户点什么」，是展示层产物。
- **可触发操作**回答「哪些动作会改数据、必须先经用户确认」，
  取值集合由数据库定义（迁移 006 的 `chat_action_operation`）。

`CARD_TO_ACTION` 是卡片到操作的映射，`None` 表示这张卡不触发任何
需确认的操作。映射写成显式常量而不是靠命名约定推导：卡片与操作的
对应关系有实际的业务判断在里面（四张整理卡共用一个操作、
「进入章节生成向导」故意不触发创作），推导不出来。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.bible import AssetType

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=False)


class ChatMode(str, Enum):
    """两种模式（规格第 4 章、26.4 节）。

    历史独立、状态独立、权限独立、可切换、可分别清空 —— 这五条的落点是
    `chat_sessions.mode`，写入后不可变更（迁移 006 的
    `chat_sessions_mode_guard`）。切换模式是新建会话，不是改这一行。
    """

    CHAT = "chat"
    CREATE = "create"


class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    #: 系统提示，例如意图不明确时的反问（规格 18.2 的消息流里单列一行）。
    SYSTEM = "system"


# ============================================================================
# 意图（规格 4.5，16 个）
# ============================================================================


class IntentType(str, Enum):
    """规格 4.5 的 16 个意图，顺序与规格 308-323 行一致。

    `UNKNOWN` 是其中之一，不是「其他情况」的兜底同义词：规格明确要求
    它必须反问用户、不得猜测执行。这条约束落在 `IntentResult` 的构造期
    校验上，不是写在 prompt 里 —— prompt 只能影响模型倾向，
    改不了「拿到 unknown 却没有反问文案的结果无法构造」这件事。
    """

    CASUAL_CHAT = "casual_chat"
    INPUT_SETTING = "input_setting"
    ASK_SETTING = "ask_setting"
    QUERY_CHARACTER = "query_character"
    QUERY_CHAPTER = "query_chapter"
    QUERY_FORESHADOW = "query_foreshadow"
    QUERY_TIMELINE = "query_timeline"
    BRAINSTORM_PLOT = "brainstorm_plot"
    CREATE_PLAN_PROPOSAL = "create_plan_proposal"
    CREATE_CANDIDATE_PROPOSAL = "create_candidate_proposal"
    START_CHAPTER_CREATION = "start_chapter_creation"
    REWRITE_SELECTION = "rewrite_selection"
    POLISH_SELECTION = "polish_selection"
    REVIEW_CHAPTER = "review_chapter"
    COMMIT_CANON_REQUEST = "commit_canon_request"
    UNKNOWN = "unknown"


#: 各意图的中文判定要点，供生成 prompt 里的 `{{intent_catalog}}`。
#:
#: 放在枚举旁边而不是 prompt 文件里：prompt 里手抄一份清单就等于第三份
#: 意图清单（枚举、规格、prompt），三份迟早漂移。catalog 由本映射生成，
#: 不落盘成第二份清单。与 `ASSET_TYPE_LABELS` 同构，有测试钉住键集合相等。
INTENT_LABELS: dict[IntentType, str] = {
    IntentType.CASUAL_CHAT: "闲聊。没有具体查询目标，也没有要执行的动作。",
    IntentType.INPUT_SETTING: "录入设定。用户在陈述一条新的设定，而不是在提问。",
    IntentType.ASK_SETTING: "问设定。用户在问已有设定是什么，答案应当来自现有资料。",
    IntentType.QUERY_CHARACTER: "查人物。问某个角色的状态、动机、关系或知道什么。",
    IntentType.QUERY_CHAPTER: "查章节。问某一章写了什么，或要求总结某段正文。",
    IntentType.QUERY_FORESHADOW: "查伏笔。问某条伏笔的埋设、到期或回收情况。",
    IntentType.QUERY_TIMELINE: "查时间线。问事件的先后顺序或发生时点。",
    IntentType.BRAINSTORM_PLOT: "讨论剧情。要求给出走向建议或多个候选方案。",
    IntentType.CREATE_PLAN_PROPOSAL: "把结论存为计划。用户要求把讨论结果记下来作为安排。",
    IntentType.CREATE_CANDIDATE_PROPOSAL: "把内容整理成待确认的设定提案。",
    IntentType.START_CHAPTER_CREATION: "开始创作。用户明确要求生成某一章的正文。",
    IntentType.REWRITE_SELECTION: "重写选中段落。",
    IntentType.POLISH_SELECTION: "润色选中段落。",
    IntentType.REVIEW_CHAPTER: "审校章节。要求检查质量、找问题或找前文矛盾。",
    IntentType.COMMIT_CANON_REQUEST: "请求提交设定变更，或要求打开变更确认界面。",
    IntentType.UNKNOWN: (
        "无法判断。指代不明、信息不足、或同时像多个意图而没有足够依据取舍。"
        "此时必须反问用户，不得挑一个最像的。"
    ),
}


class ClarifyingOption(BaseModel):
    """反问时给用户的一个候选答案（规格 4.5 的反问要「指向具体缺什么」）。

    ## 为什么选项要自带回填话术

    只给按钮文字（`label`）不够。把「改设定」这三个字当成用户的下一句话发
    回去，意图分发器照样判不出来是改哪一条 —— 用户点一次选项，转一圈回到
    同一个反问。所以每个选项必须带一句**完整的、能被重新分类的话**
    （`fills`），点选等于替用户把话说清楚。

    ## 为什么选项不携带意图标签

    让选项直接带上 `intent`（形如「这个选项对应 rewrite_selection」）等于
    让模型给自己的猜测预先授权：用户点一下按钮，那个没有依据的猜测就成了
    结论，而规格 4.5 要求 unknown 时不得猜测执行。

    选项的职责只到「帮用户把话说清楚」为止。`fills` 回填后走的仍是完整的
    意图分发 —— 判不出来就再反问一次，判出来是模型看着一句更明确的话作出的
    判断，不是它替用户认领了自己的猜测。
    """

    model_config = _DTO

    #: 按钮上的短文字。控制在一行内，长了会把选项列表挤成一段散文。
    label: str = Field(
        min_length=1,
        max_length=40,
        description="按钮上的短文字，一行以内。",
    )
    #: 点这个选项后填进输入框的完整话术，会作为用户的下一条消息重新走分发。
    #:
    #: 下界取 4 而不是 1：一两个字的回填话术必然还是判不出来，那种选项点了
    #: 等于没点。这个下界拦不住所有无效话术，但拦得住最典型的那种
    #: —— 模型把 `label` 直接复制过来。
    fills: str = Field(
        min_length=4,
        description=(
            "点选后代替作者说出的完整一句话。必须能独立读懂，"
            "不要只是复制按钮文字。"
        ),
    )
    #: 一行说明，讲清这个选项意味着什么。可空：多数选项的 `label` 已经自明。
    description: str | None = Field(
        default=None, description="一行补充说明，讲清选这个意味着什么。"
    )


class IntentResult(BaseModel):
    """意图分发 Agent 的输出（规格 7.4「Intent + 置信度」）。

    两条对称的构造期约束，合起来让「带反问文案」成为「需要用户澄清」的
    可靠信号：

    1. `unknown` **必须**带 `clarifying_question`。
    2. 非 `unknown` **不得**带 `clarifying_question`。

    只有第 1 条时，任何意图都可以顺手塞一句反问，UI 就得靠 `intent` 值
    二次判断该不该显示反问框 —— 而消除这种二次判断正是把约束放进类型层的
    目的。

    `clarifying_options` 跟着反问走，受同一组对称约束（见该字段与
    `check_options_ride_with_question`）。
    """

    model_config = _DTO

    intent: IntentType
    #: 模型自报的置信度。低置信度不改变分发结果，只用于 UI 提示与调试统计：
    #: 让它影响分发等于引入一个没有校准依据的阈值。
    confidence: float = Field(ge=0.0, le=1.0)
    #: `unknown` 时对用户的反问。规格 4.5：必须反问，不得猜测执行。
    clarifying_question: str | None = None
    #: 反问的候选答案，让用户点选而不是重新打一段字。
    #:
    #: ## 为什么是可选的
    #:
    #: 有些 unknown 列不出候选项 —— 用户只说了「帮我弄一下」，缺的信息太多，
    #: 硬凑四个选项等于替他编需求。此时留空，让他自己描述。
    #:
    #: 空列表与 `None` 不做区分：两者都表示「没有候选项」，而给同一件事留
    #: 两种表示会让下游每处都要判两次。
    #:
    #: ## 为什么不允许恰好 1 个
    #:
    #: 一个选项不是选择题，是建议 —— 而「只有一条路可走」正是规格 4.5 禁止的
    #: 猜测执行换了个外观：用户点下去，模型的独家猜测就成了他的原话。
    #: 判不出来时要么给出真正的分支，要么老实说缺什么。
    #:
    #: 上界 4 是界面容量：反问加四个带说明的选项已经占满对话区一屏，
    #: 再多用户就得滚动着做选择。
    clarifying_options: list[ClarifyingOption] = Field(default_factory=list)
    #: 判定理由，给调试接口（规格 26.4 `POST /api/chat/intent`）用。
    reasoning: str | None = None
    #: 用户话里点明的章号，仅 `start_chapter_creation` 用得上。
    #:
    #: ## 为什么它是可选的，而且只能来自明说
    #:
    #: 「生成第 5 章」里的 5 原先在分类那一步就丢了：卡片 payload 是空的，
    #: 用户到向导里还得把同一句话再说一遍。这个字段只为把它带过去。
    #:
    #: 但它**不构成**「知道要写哪一章」的依据——prompt 第 8 条已经写明这一点。
    #: 用户没点明章号时必须留空，由服务层回落到当前打开的那一章；两者都没有
    #: 就照第 2 条返回 `unknown` 反问，**不允许在这里猜一个**。猜错的代价是
    #: 用户在错误的章上跑完整条工作流，而向导第 1 步的确认文案不会提醒他
    #: 章号是猜的。
    #:
    #: 下界取 1 而不是 0：章号从 1 开始，`ge=0` 会让「第 0 章」这种模型幻觉
    #: 静默通过，再传到向导变成一次查不到章节的失败。
    chapter_number: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_unknown_carries_question(self) -> IntentResult:
        if self.intent is IntentType.UNKNOWN:
            if not (self.clarifying_question or "").strip():
                raise ValueError(
                    "意图为 unknown 时必须给出反问文案。"
                    "规格 4.5：unknown 必须反问用户，不得猜测执行。"
                )
        elif self.clarifying_question is not None:
            raise ValueError(
                f"意图 {self.intent.value} 不得携带反问文案。"
                "带反问文案必须等价于「需要用户澄清」，否则 UI 无法只看这一个"
                "字段决定要不要显示反问。"
            )
        return self

    @model_validator(mode="after")
    def check_options_ride_with_question(self) -> IntentResult:
        """选项只能跟着反问出现，且必须是真正的选择题。

        三条，都为了让 UI 只看 `needs_clarification` 一个信号就能决定渲染
        什么，不必再去判空、判数量：

        1. **非 `unknown` 不得带选项。** 与 `clarifying_question` 同一条纪律。
           允许任何意图捎带一组选项，等于允许「已经判出意图了，但还是让用户
           从我给的几个里挑一个」——那是把猜测包装成选择题。
        2. **恰好 1 个不允许。** 理由见 `clarifying_options` 字段说明。
        3. **`label` 不得重复。** 两个字样相同的按钮，用户没有依据选哪个；
           而它通常意味着模型其实只想到了一个分支。
        """
        if self.intent is not IntentType.UNKNOWN:
            if self.clarifying_options:
                raise ValueError(
                    f"意图 {self.intent.value} 不得携带反问选项。"
                    "选项必须跟着反问出现，否则等于让用户从模型的猜测里挑一个。"
                )
            return self

        count = len(self.clarifying_options)
        if count == 1:
            raise ValueError(
                "反问选项不能只给 1 个：一个选项不是选择题而是建议，"
                "用户点下去等于认领了模型的独家猜测（规格 4.5 禁止猜测执行）。"
                "要么给出 2 到 4 个真正的分支，要么不给选项、只留反问文案。"
            )
        if count > 4:
            raise ValueError(
                f"反问选项最多 4 个，收到 {count} 个。"
                "反问加四个带说明的选项已占满对话区一屏，再多用户得滚动着做选择。"
            )
        labels = [option.label for option in self.clarifying_options]
        if len(set(labels)) != len(labels):
            raise ValueError(
                "反问选项的按钮文字重复了：字样相同的两个按钮，用户没有依据"
                "选哪一个。请给出真正不同的分支。"
            )
        return self

    @model_validator(mode="after")
    def check_chapter_number_only_for_creation(self) -> IntentResult:
        """章号只能跟着创作意图出现。

        与上面那两条同一个用意：让「带章号」等价于「用户点明了要写第几章」。
        允许任意意图捎带一个章号的话，服务层每次用它之前都得先判一次意图，
        而漏判的那处会拿着「问第 3 章讲了什么」里的 3 去启动第 3 章的生成。
        """
        if (
            self.chapter_number is not None
            and self.intent is not IntentType.START_CHAPTER_CREATION
        ):
            raise ValueError(
                f"意图 {self.intent.value} 不得携带章号。"
                "章号只服务于「开始创作某一章」，其他意图里的数字含义不同"
                "（问第 3 章讲了什么、把第 3 条设定改一下），"
                "混用会让服务层拿错数字去启动生成。"
            )
        return self

    @property
    def needs_clarification(self) -> bool:
        """UI 只需看这一个属性。"""
        return self.intent is IntentType.UNKNOWN


class ConversationReply(BaseModel):
    """对话回复 Agent 的输出（规格 3.1 `conversation_reasoning` 槽位）。

    ## 为什么需要这个契约

    规格 3.1 给该槽位定的职责是四件：对话、问设定、剧情讨论、自然语言控制。
    只有最后一件由 `IntentResult` 承载 —— 前三件要的是「一段说得通的话」，
    而意图分类器的契约里没有任何字段能放它。缺了这个契约，那三件事的回复
    只能是代码里的固定字符串，于是**用户配了模型也感觉不到模型存在**。

    ## `grounded_in` 为什么必填而不是可选

    这个 Agent 的多数场景是「把查到的真实数据说成人话」。数据由服务层查好
    喂进来，Agent 不查库（架构守卫）。风险不是它查不到，而是它在数据之外
    **补一段听起来合理的内容** —— 而用户会把那段话当成自己项目里的设定。

    要求它逐条列出依据，是让「有没有编」变成可核对的：`grounded_in` 里出现
    了喂进去的数据里没有的名字，就是编的。闲聊没有数据可依，此时列表为空 ——
    但那种情况必须同时 `answered_from_data=False`，两个字段对不上就是矛盾输出，
    在构造期拒掉。

    这条约束不写在 prompt 里：prompt 只能影响倾向，改不了「矛盾的结果构造不出来」。
    """

    model_config = _DTO

    #: 给用户看的回复正文。纯文本，不是 Markdown —— 前端按普通文本渲染。
    reply: str = Field(min_length=1)
    #: 这段回复依据了哪些条目（名称或章节标签）。闲聊时为空。
    grounded_in: list[str] = Field(default_factory=list)
    #: 这段回复是不是基于喂进来的项目数据。闲聊、寒暄、解释自己能做什么
    #: 都是 False —— 它们不依据项目数据，也就无需给出依据。
    answered_from_data: bool

    @model_validator(mode="after")
    def check_grounding_is_consistent(self) -> ConversationReply:
        if self.answered_from_data and not self.grounded_in:
            raise ValueError(
                "声称依据项目数据作答，却没有列出任何依据条目。"
                "要么列出依据，要么把 answered_from_data 置为 false。"
                "这条约束的目的是让「有没有编」可核对。"
            )
        if not self.answered_from_data and self.grounded_in:
            raise ValueError(
                "声称没有依据项目数据，却列出了依据条目。"
                "两个字段必须一致，否则无法只看一个字段判断这段话是否可核对。"
            )
        return self


# ============================================================================
# 可触发操作（规格 4.3，10 类）
# ============================================================================


class ActionType(str, Enum):
    """规格 4.3 的 10 类可触发操作。

    **取值集合的权威是数据库**（迁移 006 的 `chat_action_operation`），
    本枚举必须与它完全相等 —— 不是子集。漏一个意味着有一类操作永远
    无法从代码里发起；多一个意味着插入时才炸。两条测试双向钉住这件事。

    全部 10 类都必须走用户确认，没有例外：这个枚举的每个成员都代表
    「会改数据的动作」，`chat_action_requests` 是它们唯一的入口。
    """

    CREATE_PLAN_PROPOSAL = "create_plan_proposal"
    CREATE_CANDIDATE_PROPOSAL = "create_candidate_proposal"
    CREATE_CHAPTER_GOAL_DRAFT = "create_chapter_goal_draft"
    CREATE_BLUEPRINT_DRAFT = "create_blueprint_draft"
    START_CHAPTER_CREATION = "start_chapter_creation"
    START_REVIEW_WORKFLOW = "start_review_workflow"
    START_POLISH_WORKFLOW = "start_polish_workflow"
    START_REWRITE_WORKFLOW = "start_rewrite_workflow"
    EXTRACT_MEMORY_PATCH = "extract_memory_patch"
    OPEN_CANON_CONFIRM_UI = "open_canon_confirm_ui"


class ActionRequestStatus(str, Enum):
    """确认闸门的状态（迁移 006 的 `chat_action_status`）。

    合法流转只有四条边，由数据库触发器裁定：
    `pending -> confirmed`、`pending -> rejected`、
    `confirmed -> executed`、`confirmed -> rejected`。
    """

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXECUTED = "executed"


# ============================================================================
# 操作卡（规格 4.6，15 张）
# ============================================================================


class CardType(str, Enum):
    """规格 4.6 的 15 张操作卡，顺序与规格 333-347 行一致。

    末两张是两个独立动作：`CREATE_CANON_CHANGE_PROPOSAL` 产出提案，
    `OPEN_CANON_CONFIRM_UI` 打开确认界面。规格 4.3 只收了后者。
    """

    VIEW_CHARACTER = "view_character"                          # 查看人物详情
    OPEN_RELATED_CHAPTER = "open_related_chapter"              # 打开相关章节
    SAVE_AS_PLAN = "save_as_plan"                              # 保存为 Plan
    SAVE_AS_CANDIDATE = "save_as_candidate"                    # 保存为 Candidate
    GENERATE_PLOT_OPTIONS = "generate_plot_options"            # 生成 3 个剧情方案
    STRUCTURE_AS_CHARACTER = "structure_as_character"          # 整理为角色设定
    STRUCTURE_AS_WORLD_RULE = "structure_as_world_rule"        # 整理为世界规则
    STRUCTURE_AS_FORESHADOW = "structure_as_foreshadow"        # 整理为伏笔
    STRUCTURE_AS_REDLINE = "structure_as_redline"              # 整理为红线
    OPEN_CHAPTER_WIZARD = "open_chapter_wizard"                # 进入章节生成向导
    REVIEW_CHAPTER = "review_chapter"                          # 审校当前章节
    POLISH_SELECTION = "polish_selection"                      # 润色选中段落
    REWRITE_SELECTION = "rewrite_selection"                    # 重写选中段落
    CREATE_CANON_CHANGE_PROPOSAL = "create_canon_change_proposal"  # 创建 Canon 变更提案
    OPEN_CANON_CONFIRM_UI = "open_canon_confirm_ui"            # 打开 Canon 变更确认界面


#: 卡片 → 需确认操作。`None` 表示这张卡不触发任何需确认操作。
#:
#: 15 张卡对 10 类操作，不是一一对应。三处需要解释的判断：
#:
#: 1. **`OPEN_CHAPTER_WIZARD` 是 `None`，不映射 `START_CHAPTER_CREATION`。**
#:    规格第 6 章把「用户从对话模式确认进入创作工作流」单列为进入创作模式的
#:    条件之一，说明确认动作发生在向导里而不是这张卡上；18.3 的步骤 1 是
#:    「确认章节目标」，且明确「不允许一键黑盒生成后直接入库」。
#:    这张卡只是打开界面。
#:
#: 2. **四张整理卡共用 `CREATE_CANDIDATE_PROPOSAL`**，差别在 payload 的
#:    `asset_type`。规格 5.2 的例子产出的就是一个带红线与标签的资产提案，
#:    一个操作带参数比四个近乎相同的操作更贴合。
#:
#: 3. **`CREATE_CANON_CHANGE_PROPOSAL` 映射 `EXTRACT_MEMORY_PATCH`**，
#:    不是 `CREATE_CANDIDATE_PROPOSAL`。规格 18.4 的确认界面内容是
#:    「本章将写入的事实变更」（状态、位置、关系、伏笔状态，带冲突检测），
#:    那是 MemoryPatch 的产物；5.4 节也写明这类提案由 Memory Agent 提取。
#:    设定 Candidate 与事实变更是两类东西。
#:
#: `GENERATE_PLOT_OPTIONS` 映射 `CREATE_CANDIDATE_PROPOSAL`：方案要落库成
#: candidate 才能在后续对话里被引用并展开。不落库的话用户关掉对话就没了，
#: 而规格 4.6 要求卡片是结构化产出 —— 「刷新即失」的方案在长篇创作里
#: 等于没产出。落 candidate 不影响后续生成（规格 10.1），安全上无代价。
CARD_TO_ACTION: dict[CardType, ActionType | None] = {
    CardType.VIEW_CHARACTER: None,
    CardType.OPEN_RELATED_CHAPTER: None,
    CardType.SAVE_AS_PLAN: ActionType.CREATE_PLAN_PROPOSAL,
    CardType.SAVE_AS_CANDIDATE: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.GENERATE_PLOT_OPTIONS: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.STRUCTURE_AS_CHARACTER: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.STRUCTURE_AS_WORLD_RULE: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.STRUCTURE_AS_FORESHADOW: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.STRUCTURE_AS_REDLINE: ActionType.CREATE_CANDIDATE_PROPOSAL,
    CardType.OPEN_CHAPTER_WIZARD: None,
    CardType.REVIEW_CHAPTER: ActionType.START_REVIEW_WORKFLOW,
    CardType.POLISH_SELECTION: ActionType.START_POLISH_WORKFLOW,
    CardType.REWRITE_SELECTION: ActionType.START_REWRITE_WORKFLOW,
    CardType.CREATE_CANON_CHANGE_PROPOSAL: ActionType.EXTRACT_MEMORY_PATCH,
    CardType.OPEN_CANON_CONFIRM_UI: ActionType.OPEN_CANON_CONFIRM_UI,
}

#: 只由意图直接触发、没有对应卡片的操作。
#:
#: 例如用户直说「创作下一章」时走 `START_CHAPTER_CREATION`，
#: 不需要先渲染一张卡再让他点。
ACTIONS_WITHOUT_CARD: frozenset[ActionType] = frozenset(
    {
        ActionType.CREATE_CHAPTER_GOAL_DRAFT,
        ActionType.CREATE_BLUEPRINT_DRAFT,
        ActionType.START_CHAPTER_CREATION,
    }
)


def action_for_card(card_type: CardType) -> ActionType | None:
    """这张卡会触发哪个需确认操作。`None` 表示纯只读。"""
    return CARD_TO_ACTION[card_type]


def card_requires_confirmation(card_type: CardType) -> bool:
    """这张卡点下去是否需要用户确认。

    UI 的「需确认」标记应当来自这里，而不是前端按 card_type 自己推。
    """
    return CARD_TO_ACTION[card_type] is not None


# ============================================================================
# 卡片的结构化载荷
#
# 规格 4.6：「对话输出不能只是文本，必须支持结构化操作卡」。因此每张卡都有
# 自己的载荷模型，用 `card_type` 作判别字段组成判别联合 —— 前端拿到
# `card_type` 就知道 payload 里该有什么，不必试探。
#
# 载荷按**形状**分组而不是一卡一类：四张整理卡的载荷完全相同（源文本 +
# 目标资产类型），拆成四个一样的类只是让维护者多改三处。判别联合允许
# 一个变体声明多个 Literal 取值，15 张卡仍然各自可判别。
# ============================================================================


class _CardBase(BaseModel):
    model_config = _DTO

    #: 给用户看的按钮文字。
    title: str = Field(min_length=1)
    #: 可选的补充说明，例如「这条设定与势力甲现有描述有冲突」。
    note: str | None = None


class ViewAssetCard(_CardBase):
    """查看人物详情 / 打开相关章节。纯跳转，不触发操作。"""

    card_type: Literal[CardType.VIEW_CHARACTER, CardType.OPEN_RELATED_CHAPTER]
    #: 目标 id。人物是 asset_id，章节是 chapter_id。
    target_id: str = Field(min_length=1)


class SaveProposalCard(_CardBase):
    """保存为 Plan / 保存为 Candidate。

    载荷是「要保存的内容」本身。确认后由设定整理链路落成提案。
    """

    card_type: Literal[CardType.SAVE_AS_PLAN, CardType.SAVE_AS_CANDIDATE]
    #: 拟保存的正文（讨论结论、设定描述）。
    content: str = Field(min_length=1)
    #: 建议的条目名。
    suggested_name: str | None = None
    tags: list[str] = Field(default_factory=list)


class PlotOptionsCard(_CardBase):
    """生成 3 个剧情方案（规格 4.1「生成多个剧情候选」）。

    `option_count` 默认取项目的 `candidate_count`（规格 29.2），
    调用方不传就由服务层填。确认后方案落成 candidate 资产 —— 见
    `CARD_TO_ACTION` 的说明。
    """

    card_type: Literal[CardType.GENERATE_PLOT_OPTIONS]
    #: 围绕什么生成方案，例如某条叙事线或某个冲突。
    topic: str = Field(min_length=1)
    option_count: int = Field(default=3, ge=1, le=5)


class StructureSettingCard(_CardBase):
    """整理为角色设定 / 世界规则 / 伏笔 / 红线（规格 5.2）。

    四张卡共用一个操作（`CREATE_CANDIDATE_PROPOSAL`），差别只在
    `target_asset_type`。
    """

    card_type: Literal[
        CardType.STRUCTURE_AS_CHARACTER,
        CardType.STRUCTURE_AS_WORLD_RULE,
        CardType.STRUCTURE_AS_FORESHADOW,
        CardType.STRUCTURE_AS_REDLINE,
    ]
    #: 待整理的自然语言原文。
    source_text: str = Field(min_length=1)
    #: 目标资产类型。取值是 `schemas.bible.AssetType` 的 16 个成员，
    #: 该枚举已与迁移 001 的 `bible_assets.asset_type` CHECK 逐项对齐
    #: （`tests/test_bible_contracts.py` 里有测试钉住）。
    #:
    #: 值域刻意**不**按卡片种类收窄成 4 类：这四张卡在规格 4.6 里只是
    #: 四个不同的入口，「整理为角色设定」是最常见的用法而不是唯一允许的
    #: 目标。用户从「整理为世界规则」入口进来却想产出一条术语条目，
    #: 是合理的；在契约层砍掉这种可能属于擅自加限制。
    target_asset_type: AssetType


class ChapterWizardCard(_CardBase):
    """进入章节生成向导。

    **不触发创作。** 只是打开界面，确认发生在向导里（规格 18.3 步骤 1、
    第 6 章）。因此这张卡不带任何会改数据的参数。
    """

    card_type: Literal[CardType.OPEN_CHAPTER_WIZARD]
    #: 目标章节，前端据此把向导直接开在这一章上。
    #:
    #: 原先的注释写「为空表示『下一章』，由服务层解析成具体章号」——
    #: 服务层从未解析过，这个字段一直是空的（payload 整个是 `{}`），
    #: 于是用户在对话里说过的章号到了向导还得再说一遍。
    #:
    #: 现在由 `ChatService._open_wizard_card()` 填：用户明说章号就按号反查，
    #: 没明说就用当前打开的那一章。**两者都拿不到时不发这张卡**——
    #: 向导不能创建章节，发一张没有目标的卡等于让用户点进去停在别处。
    chapter_id: str | None = None


class ChapterWorkflowCard(_CardBase):
    """审校当前章节。触发审校工作流（Phase 8）。"""

    card_type: Literal[CardType.REVIEW_CHAPTER]
    chapter_id: str = Field(min_length=1)


class SelectionWorkflowCard(_CardBase):
    """润色 / 重写选中段落。

    选区用字符偏移表示，与 `findings.span_start` / `span_end` 同一套口径。
    """

    card_type: Literal[CardType.POLISH_SELECTION, CardType.REWRITE_SELECTION]
    chapter_id: str = Field(min_length=1)
    span_start: int = Field(ge=0)
    span_end: int = Field(ge=0)
    #: 用户对这段的额外要求，例如「节奏再快一些」。
    instruction: str | None = None

    @model_validator(mode="after")
    def check_span(self) -> SelectionWorkflowCard:
        if self.span_end <= self.span_start:
            raise ValueError(
                f"选区结束位置（{self.span_end}）必须大于起始位置（{self.span_start}）。"
            )
        return self


class CanonChangeProposalCard(_CardBase):
    """创建 Canon 变更提案。

    映射 `EXTRACT_MEMORY_PATCH`：按规格 18.4，这个界面里的内容是
    「本章将写入的事实变更」，属 MemoryPatch 的产物，不是设定 Candidate。
    """

    card_type: Literal[CardType.CREATE_CANON_CHANGE_PROPOSAL]
    chapter_id: str = Field(min_length=1)


class CanonConfirmUiCard(_CardBase):
    """打开 Canon 变更确认界面（规格 18.4）。

    与上一张是两个独立动作：那张产出提案，这张打开界面让用户逐项勾选。
    规格 18.4 要求冲突项默认不勾选，那是界面的责任，不在本契约内。
    """

    card_type: Literal[CardType.OPEN_CANON_CONFIRM_UI]
    chapter_id: str = Field(min_length=1)


#: 15 张卡的判别联合。前端按 `card_type` 分派。
ActionCard = Annotated[
    Union[
        ViewAssetCard,
        SaveProposalCard,
        PlotOptionsCard,
        StructureSettingCard,
        ChapterWizardCard,
        ChapterWorkflowCard,
        SelectionWorkflowCard,
        CanonChangeProposalCard,
        CanonConfirmUiCard,
    ],
    Field(discriminator="card_type"),
]


# ============================================================================
# 设定整理（规格 5.2）
# ============================================================================


class SettingProposalItem(BaseModel):
    """一条待确认的设定提案。

    对应规格 5.2 示例输出里的一项。一段自然语言可能同时产出角色、
    外貌特征、红线三条，因此提案是**一组**而不是一条。
    """

    model_config = _DTO

    #: 目标资产类型。取值是 `schemas.bible.AssetType` 的 16 个成员，
    #: 该枚举已与迁移 001 的 CHECK 约束对齐。
    asset_type: AssetType
    name: str = Field(min_length=1)
    #: 抽取出的结构化字段。
    #:
    #: **本模型刻意不校验它的内容。** 校验发生在下游：用户逐项确认之后、
    #: State Manager 写入之前，由那一步按 `schemas.bible.PAYLOAD_MODELS`
    #: 取对应资产类型的契约逐条校验（`BibleService._validate()` 已是这条
    #: 路径的现成入口）。
    #:
    #: 为什么提案阶段允许不完整：多数资产类型有必填字段（世界规则要
    #: description、红线要 statement、大纲要 level 与 content），而 Agent
    #: 从一段自然语言里抽取时本来就可能抽不全。规格 5.2 的语义是「抽出来
    #: 给用户看、用户逐项确认后才写入设定库」—— 在提案阶段就按落库标准
    #: 拒收，等于把「抽得不完整」变成「抽取失败」，用户连看一眼、
    #: 补两个字段的机会都没有。缺什么应当进 `open_questions` 去问。
    #:
    #: 这条路径已经接通：`BibleService._validate()` 在写入前按
    #: `PAYLOAD_MODELS` 拒收不完整 payload；提案宽松见
    #: `tests/test_chat_contracts.py`，落库严格与部分成功见
    #: `tests/test_asset_extraction.py`。不要把校验提前到提案阶段。
    payload: dict[str, Any] = Field(default_factory=dict)
    summary: str | None = None
    #: 关于**这条提案本身**的说明，例如「与已有的势力甲描述有冲突」
    #: 或「原文只提到它与角色A 的关系，没有描述它本身」。
    #:
    #: 与 `summary` 的分工：`summary` 是这条设定的摘要（会跟着资产落库），
    #: `note` 是抽取过程的旁注（只在确认界面上给用户看）。混用会让
    #: 「AI 对这次抽取的疑虑」变成设定正文的一部分。
    #:
    #: 与 `_CardBase.note` 同一语义 —— 那里的注释举的例子正是冲突提示。
    #: 同一模块里已有这个名字和用法，沿用而不是新造。
    #:
    #: 逐条的说明放这里，整体性的疑问放 `SettingProposal.open_questions`：
    #: 混在一起用户看不出是哪一条有问题。
    note: str | None = None
    tags: list[str] = Field(default_factory=list)
    #: 落哪一层。只能是 candidate 或 plan —— canon 必须经用户在确认界面
    #: 勾选后由 State Manager 写入，Agent 无法表达「直接写 Canon」
    #: （规格 10.1、最高原则 12）。
    target_status: Literal["candidate", "plan"] = "candidate"
    #: 原文里支撑这一条的片段，便于用户核对抽取是否准确。
    evidence: str | None = None


class SettingProposal(BaseModel):
    """设定整理 Agent 的输出（规格 7.4「SettingProposal」、5.2 节）。

    这是 Agent 的产物，**不是**已写入的设定。用户在确认界面逐项确认后
    才由 State Manager 落库（规格 5.2 末句「用户确认后写入设定库」）。
    """

    model_config = _DTO

    #: 抽取自哪段原文。存下来是为了让用户核对「AI 是不是理解错了」。
    source_text: str = Field(min_length=1)
    #: 抽出的提案。**允许为空**，但空的时候必须在 `open_questions` 里说明原因
    #: （由 `check_empty_is_explained` 强制）。
    #:
    #: ## 为什么从 `min_length=1` 放宽
    #:
    #: 原先这里是 `min_length=1`，而 prompt 的 OUTPUT 段同时写着「items 至少
    #: 一项」和「抽不出任何一条时不要返回空的 items」。这两条不可能同时满足：
    #: 一段确实没有设定的文本（一张索引表、一段编辑说明），模型只能在
    #: 「违反 schema」和「编一条设定」之间选一个 —— 而 RULES 第 2 条明令
    #: 不许编。
    #:
    #: 代价在批量导入那条路上被放大成可量的浪费：`BaseAgent.run()` 对
    #: ValidationError **重试三次**才返回失败信封，所以每个「本来就没有设定」
    #: 的块要白花 3 次模型调用，然后永远显示成失败。用户四份真实设定文档
    #: 切出 75 块，其中索引表、卷首说明这类块有近十个。
    #:
    #: 放宽之后「读完了，这里没有可结构化的设定」成为一个**合法且带解释**的
    #: 结论，而不是一次失败。
    #:
    #: 放宽的风险是让模型偷懒（schema 会注入 prompt，「可以为空」等于给了
    #: 退路）。所以两道约束一起加：schema 这边要求空必须有解释，
    #: prompt 那边保留「正常情况下至少抽出一条」的措辞。
    items: list[SettingProposalItem] = Field(default_factory=list)
    #: 抽取时的疑问，例如「没说清这条红线到第几章解除」。
    #: 有疑问要问，不要替用户填默认值（规格 4.5 的同一条原则）。
    open_questions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_no_canon_target(self) -> SettingProposal:
        """兜底：提案不得声称自己是 Canon。

        `target_status` 的类型已经排除了 canon，这条守的是将来有人
        放宽那个 Literal 时 —— 那时这里会立刻失败，而不是让未确认的设定
        悄悄进入 Canon。
        """
        leaked = [item.name for item in self.items if item.target_status == "canon"]
        if leaked:
            raise ValueError(
                f"提案项 {'、'.join(leaked)} 声称目标层为 canon。"
                "设定提案只能落 candidate 或 plan，Canon 必须由用户确认后"
                "经 State Manager 写入（规格 10.1、最高原则 12）。"
            )
        return self

    @model_validator(mode="after")
    def check_empty_is_explained(self) -> SettingProposal:
        """一条都没抽出来时，必须说明为什么。

        这是 `items` 从 `min_length=1` 放宽之后接上的约束。放宽是为了让
        「这段文本里确实没有设定」成为合法结论（见 `items` 的字段说明），
        但**不带解释的空结果与模型偷懒长得一模一样**——两者都是
        `items: []`，而它们的下一步完全不同：前者不用管，后者要重跑。

        所以空结果必须自带原因。这也与 prompt RULES 第 3 条一致：
        拿不准的地方写进 `open_questions` 去问，而不是静默留空。
        """
        if not self.items and not [q for q in self.open_questions if q.strip()]:
            raise ValueError(
                "没有抽出任何设定提案，但也没有说明原因。"
                "确实抽不出东西时（例如这段文本是索引表或编辑说明），"
                "要在 open_questions 里写一句为什么，"
                "否则无法与「漏抽了」区分开。"
            )
        return self
