"""对话模式的工具契约（Agentic 循环）。

规格依据：
- 第 4.2 节（对话模式的只读能力，12 类查询）。
- 第 4.3 节（10 类可触发操作，**全部**需用户确认）。
- 第 4.5 节（`unknown` 必须反问，不得猜测执行）。
- 最高原则 11（State Manager 是唯一 Canon 写入口）、12（Agent 不直接改 Canon）、
  13（草稿不是事实）、17（对话产出不能自动污染小说记忆）。

## 为什么需要这一层

原先的对话是「分类 → 服务层按意图挑一条分支 → 回一段话」。模型只能表达
一个意图，拿不到任何数据，也没法说「我想先看看现有设定再决定」。用户的实感
是「AI 不知道我项目里有什么」。

工具循环把这件事反过来：模型自己决定读什么、够不够、下一步做什么。它要的
数据由**服务层**去取（`agents/` 不得访问数据库，见 `test_architecture_guards`），
模型只看到工具名与结果。

## 三类工具，闸门待遇不同

| 类别 | 是否需用户确认 | 依据 |
| --- | --- | --- |
| 读取（`ToolKind.READ`） | 不需要 | 只读不改数据，规格 4.2 本就允许 |
| 提问（`ToolKind.ASK`） | 不需要 | 它只往输入框回填文字，不碰任何数据 |
| 写入（`ToolKind.WRITE`） | **必须** | 规格 4.3：10 类操作无例外 |

这张表不是文档，是可执行的：`ToolSpec.kind` 决定循环层怎么处理它，
而守卫测试会断言「每个 WRITE 工具都落到 `chat_action_requests`」。

## 为什么写入工具只有一个，且是批量的

OpenWrite 那类产品的顺畅感来自「AI 一次把设定写好」。但本项目每条设定要过
两道确认（candidate → canon，最高原则 13、17）。如果每条设定一张卡，
初始化一本书要点五次确认才只是**提出**提案，再点五次才进 Canon —— 十次点击，
比手动录入还慢，用户会绕开它。

所以写入工具收一个**批次**：一次调用 → 一张「确认导入 N 条设定」的卡 →
用户点一次 → N 条 candidate 一起落库。闸门一道没少（candidate 仍需在设定库
里逐条批准才成为 Canon），但点击次数从 2N 降到 1 + N。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.bible import AssetType
from schemas.chat import ClarifyingOption

__all__ = [
    "TOOL_ARGS",
    "TOOL_DESCRIPTIONS",
    "TOOL_KINDS",
    "AskUserArgs",
    "ProposeSettingsArgs",
    "ProposedSettingItem",
    "ReadChapterArgs",
    "ReadForeshadowsArgs",
    "ReadOutlineArgs",
    "ReadProjectInfoArgs",
    "ReadRedlinesArgs",
    "ReadSettingsArgs",
    "SearchProjectArgs",
    "ToolKind",
    "ToolLoopStop",
    "ToolName",
    "ToolOutcome",
    "ToolResult",
    "all_tool_schemas",
    "tool_json_schema",
    "tool_kind",
    "write_tools",
]

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=False)


class ToolKind(str, Enum):
    """工具的闸门类别。决定循环层怎么处理它的产出。"""

    #: 只读。直接执行，结果回喂给模型。
    READ = "read"
    #: 向用户提问。产出选项，循环就此暂停等人回答。
    ASK = "ask"
    #: 会改数据或界面。讨论模式禁止；协作提案走确认卡，执行模式由工作台网关按操作审批。
    WRITE = "write"


class ToolName(str, Enum):
    """工具标识。

    取值同时是发给上游的函数名，所以只能用 ASCII 小写与下划线：
    部分服务商对函数名有 `^[a-zA-Z0-9_-]{1,64}$` 的硬校验，中文名会 400。
    面向用户的中文说明放在 `ToolSpec.description`。
    """

    # ---- 读取（规格 4.2）----
    DISCOVER_OPERATIONS = "discover_operations"
    READ_TASK_RECORD = "read_task_record"
    LIST_DELEGATIONS = "list_delegations"
    DELEGATE_AGENT = "delegate_agent"
    INSPECT_DELEGATION = "inspect_delegation"
    UPDATE_PLAN = "update_plan"
    SET_WORKSPACE_PREFERENCES = "set_workspace_preferences"
    READ_WORKSPACE = "read_workspace"
    EXECUTE_OPERATION = "execute_operation"
    OPEN_WORKSPACE_VIEW = "open_workspace_view"
    READ_PROJECT_INFO = "read_project_info"
    READ_SETTINGS = "read_settings"
    READ_OUTLINE = "read_outline"
    READ_CHAPTER = "read_chapter"
    READ_REDLINES = "read_redlines"
    READ_FORESHADOWS = "read_foreshadows"
    SEARCH_PROJECT = "search_project"

    # ---- 提问 ----
    ASK_USER = "ask_user"

    # ---- 写入（规格 4.3，必过确认闸门）----
    PROPOSE_SETTINGS = "propose_settings"


#: 工具 → 闸门类别。
#:
#: 写成显式常量而不是靠名字前缀推导（`read_` 开头就是只读）：那种约定会在
#: 有人加一个叫 `read_and_fix_names` 的工具时静默失效，而失效的表现是
#: 一个写操作绕过了确认闸门 —— 按 AGENTS.md 的说法，这类违规会在几十章之后
#: 表现为「设定莫名其妙变了」，届时极难追查。
TOOL_KINDS: dict[ToolName, ToolKind] = {
    ToolName.READ_TASK_RECORD: ToolKind.READ,
    ToolName.SET_WORKSPACE_PREFERENCES: ToolKind.WRITE,
    ToolName.LIST_DELEGATIONS: ToolKind.READ,
    ToolName.DELEGATE_AGENT: ToolKind.WRITE,
    ToolName.INSPECT_DELEGATION: ToolKind.READ,
    ToolName.UPDATE_PLAN: ToolKind.WRITE,
    ToolName.DISCOVER_OPERATIONS: ToolKind.READ,
    ToolName.READ_WORKSPACE: ToolKind.READ,
    ToolName.EXECUTE_OPERATION: ToolKind.WRITE,
    ToolName.OPEN_WORKSPACE_VIEW: ToolKind.WRITE,
    ToolName.READ_PROJECT_INFO: ToolKind.READ,
    ToolName.READ_SETTINGS: ToolKind.READ,
    ToolName.READ_OUTLINE: ToolKind.READ,
    ToolName.READ_CHAPTER: ToolKind.READ,
    ToolName.READ_REDLINES: ToolKind.READ,
    ToolName.READ_FORESHADOWS: ToolKind.READ,
    ToolName.SEARCH_PROJECT: ToolKind.READ,
    ToolName.ASK_USER: ToolKind.ASK,
    ToolName.PROPOSE_SETTINGS: ToolKind.WRITE,
}


def tool_kind(name: ToolName) -> ToolKind:
    """这个工具属于哪一类闸门。"""
    return TOOL_KINDS[name]


def write_tools() -> frozenset[ToolName]:
    """所有会改数据的工具。守卫测试用它枚举需要检查的对象。"""
    return frozenset(
        name for name, kind in TOOL_KINDS.items() if kind is ToolKind.WRITE
    )


# ============================================================================
# 工具参数（每个工具一个模型，用于生成 JSON Schema 并校验模型给的参数）
# ============================================================================


class ReadProjectInfoArgs(BaseModel):
    """读项目基本信息。无参数。"""

    model_config = _DTO


class ReadSettingsArgs(BaseModel):
    """读已确认的设定条目。"""

    model_config = _DTO

    #: 只读某一类。省略表示全读。
    asset_type: AssetType | None = Field(
        default=None, description="只读这一类设定。省略表示全部类型都读。"
    )
    #: 是否包含尚未确认的提案。
    #:
    #: 默认 False —— 最高原则 17：停在提案层的设定不影响后续生成。默认把它们
    #: 混进来，模型会拿一条用户还没批准的设定当既成事实往下写，而用户看不出
    #: 那一段是基于未确认内容生成的。
    #:
    #: 允许显式打开：模型有时确实需要知道「我上一轮提的那批还在等确认」，
    #: 否则它会重复提一遍同样的设定。
    include_proposals: bool = Field(
        default=False,
        description=(
            "是否连尚未确认的提案一起读。默认 false。"
            "只在你需要知道「上一批提案是否还在等确认」时设为 true —— "
            "未确认的内容不是本书的既定事实，不要拿它当依据写正文。"
        ),
    )


class ReadOutlineArgs(BaseModel):
    """读三级大纲。无参数。"""

    model_config = _DTO


class ReadChapterArgs(BaseModel):
    """读某一章正文。"""

    model_config = _DTO

    #: 章号，从 1 起。
    #:
    #: 用章号而不是 `chapter_id`：模型看不到内部 id，让它猜一个 uuid 只会
    #: 让每次调用都失败。章号是它在对话里唯一能可靠指称一章的方式。
    chapter_number: int = Field(ge=1, description="章号，从 1 开始。")


class ReadRedlinesArgs(BaseModel):
    """读红线清单。无参数。"""

    model_config = _DTO


class ReadForeshadowsArgs(BaseModel):
    """读伏笔清单。"""

    model_config = _DTO

    #: 只看某个状态的伏笔（埋设 / 已回收等）。省略表示全看。
    status: str | None = Field(
        default=None, description="只看这个状态的伏笔。省略表示全部状态。"
    )


class SearchProjectArgs(BaseModel):
    """在本项目里检索。"""

    model_config = _DTO

    keyword: str = Field(
        min_length=1, description="要检索的关键词，例如一个人名或概念名。"
    )


class AskUserArgs(BaseModel):
    """向用户提一个带选项的问题。

    ## 为什么复用 `ClarifyingOption`

    它已经把「选项要自带完整回填话术、不得携带意图标签」这两条约束钉在类型
    层了（见该类文档）。这里的场景不同（循环中途提问 vs 分类判不出来），
    但对选项本身的要求完全一致 —— 两份定义只会在其中一份被改时产生分歧。
    """

    model_config = _DTO

    question: str = Field(
        min_length=1, description="要问作者的问题，一句话，中文。"
    )
    #: 候选答案。数量约束与 `IntentResult.clarifying_options` 同源：
    #: 0 个（纯开放问题）或 2 到 4 个，不允许恰好 1 个。
    options: list[ClarifyingOption] = Field(
        default_factory=list,
        description=(
            "候选答案，2 到 4 个，或者留空表示开放问题。不能只给 1 个。"
        ),
    )

    @model_validator(mode="after")
    def check_option_count(self) -> AskUserArgs:
        """选项数量与 `IntentResult` 那条同一判据。

        1 个选项不是选择题而是建议 —— 用户点下去等于认领了模型的独家猜测。
        """
        count = len(self.options)
        if count == 1:
            raise ValueError(
                "选项不能只给 1 个：一个选项不是选择题而是建议。"
                "要么给 2 到 4 个真正的分支，要么不给选项、只问一个开放问题。"
            )
        if count > 4:
            raise ValueError(
                f"选项最多 4 个，收到 {count} 个。"
                "问题加四个带说明的选项已占满对话区一屏。"
            )
        labels = [option.label for option in self.options]
        if len(set(labels)) != len(labels):
            raise ValueError("选项的按钮文字重复了，用户没有依据选哪一个。")
        return self


class ProposedSettingItem(BaseModel):
    """一条待提出的设定。"""

    model_config = _DTO

    asset_type: AssetType = Field(description="这条设定属于哪一类。")
    name: str = Field(min_length=1, description="设定条目的名字，例如人名或规则名。")
    #: 设定正文。
    #:
    #: 下界取 8：一条只有几个字的设定（「他很强」）进了 Canon 之后，
    #: 后续生成会拿它当依据却推不出任何具体内容，等于用一条无信息的记录
    #: 占住一个名字。宁可让模型重写一遍。
    content: str = Field(
        min_length=8,
        description=(
            "设定正文。要具体到后续写作能直接引用，"
            "不要写「他很强」这类推不出任何内容的话。"
            "从资料提取时保留对应原句，标题可放入 name；不得为了具体而扩写、合并推断或补充行动。"
            "只有作者明确要求创作补充时才可以加入新设定。"
        ),
    )
    #: 这条设定的依据。模型自己编的要标明，从用户话里来的要指出是哪句。
    #:
    #: ## 为什么必填
    #:
    #: 用户在确认卡上要判断的是「这条该不该进我的书」，而那取决于它是**他说过
    #: 的**还是**模型替他想的**。两者在卡面上看起来完全一样，缺了这个字段
    #: 用户只能凭印象批准 —— 而印象在第三十条设定时就不可靠了。
    rationale: str = Field(
        min_length=1,
        description=(
            "这条设定的来源。是作者说过的就指出是哪一句，"
            "是你补充的就说明依据什么推出来的。作者靠这句话决定要不要批准。"
            "资料提取时每条都须写明附件名或 ID 及原句位置，标注推测不能替代作者对创作补充的授权。"
        ),
    )


class ProposeSettingsArgs(BaseModel):
    """批量提出设定提案。

    这个工具**不写 Canon**。它产出一张待确认卡（规格 4.3），用户确认后落成
    candidate；candidate 还要在设定库里逐条批准才成为 Canon（最高原则 13、17）。
    """

    model_config = _DTO

    #: 一次提出的设定。
    #:
    #: 上界 20：初始化一本书的五项要求（主角、初始处境、核心冲突、世界规则
    #: 骨架、初始红线）加上配角与规则细节，二十条足够。而一张卡上列出二十条
    #: 已经到了用户会直接点确认而不逐条看的边界 —— 再多不是效率而是橡皮章。
    items: list[ProposedSettingItem] = Field(
        min_length=1,
        max_length=20,
        description=(
            "这一批要提交的设定，1 到 20 条。"
            "同一类型下不能有两条同名。"
        ),
    )

    @model_validator(mode="after")
    def check_no_duplicate_names(self) -> ProposeSettingsArgs:
        """同一批次里不允许同类型同名。

        两条同名设定进了 candidate，用户在设定库里看到的是两行一样的名字，
        无法判断该批哪一条；而如果都批了，Canon 里就有两条同名条目，
        后续检索按名字取会拿到不确定的那一条。
        """
        seen: set[tuple[str, str]] = set()
        for item in self.items:
            key = (item.asset_type.value, item.name)
            if key in seen:
                raise ValueError(
                    f"同一批次里出现了两条同名的{item.asset_type.value}：{item.name}。"
                    "请合并成一条，或给出可区分的名字。"
                )
            seen.add(key)
        return self


#: 工具 → 参数模型。JSON Schema 由这里生成，不手写。
#:
#: 手写 schema 的问题不是麻烦，是它会与校验用的模型**分头演进**：
#: schema 说某字段可选、模型说必填，于是模型按 schema 省略了它，
#: 然后在校验那一步失败 —— 而错误信息指向模型「参数不对」，
#: 真正的原因是我们给它的说明书是错的。
class ListDelegationsArgs(BaseModel):
    model_config = _DTO


class DelegateAgentArgs(BaseModel):
    model_config = _DTO
    agent_id: Literal["plot_planner", "prose_writer", "reviewer_editor", "reviser", "memory_extractor"]
    chapter_id: str = Field(min_length=1)
    instruction: str = Field(min_length=1, max_length=5000, description="清晰描述子任务目标、必要上下文和验收要求，不要转交整段聊天记录。")
    task_key: str = Field(min_length=1, max_length=100, description="会话内稳定任务标识，重试原委派保持不变；新任务使用新标识。")
    parameters: dict[str, Any] = Field(default_factory=dict, description="按该角色业务接口 Schema 补充参数；写手可传 blueprint_job_id/blueprint_hash，修订必须提供 finding_ids。不得覆盖 project_id 或 instruction。")


class InspectDelegationArgs(BaseModel):
    model_config = _DTO
    task_key: str = Field(min_length=1, max_length=100)
    wait_seconds: int = Field(default=0, ge=0, le=30)


class PlanStep(BaseModel):
    model_config = _DTO
    title: str = Field(min_length=1, max_length=200)
    status: Literal["pending", "in_progress", "completed", "blocked"]


class UpdatePlanArgs(BaseModel):
    model_config = _DTO
    steps: list[PlanStep] = Field(min_length=1, max_length=12)
    explanation: str = Field(default="", max_length=1000)
    completion_mode: Literal["business", "read_only"] | None = Field(default=None,
        description="仅查询、分析且不要求生成或保存产物时登记read_only；创建候选、修改对象、委派及界面操作用business。不得将未完成写入改报只读。")
    goals: list[str] = Field(default_factory=list, max_length=30, description="本任务要达成的目标，不能把已失败目标省略后声称完成。")
    prohibitions: list[str] = Field(default_factory=list, max_length=30, description="作者明确要求不要改变的内容。")
    acceptance: list[dict[str, Any]] = Field(default_factory=list, max_length=100,
        description="章节验收项：item_id、chapter_id、field（title/content/draft_content/volume_id）、kind（equals/unchanged）。equals 带 expected；unchanged 的基准由服务器读取。首次写入前登记。")


class WorkspacePreferencesArgs(BaseModel):
    model_config = _DTO
    theme: Literal["light", "dark", "system"] | None = None
    font_size: int | None = Field(default=None, ge=12, le=28)
    font_size_delta: int | None = Field(default=None, ge=-4, le=4)
    font: Literal["song", "kai", "hei"] | None = Field(default=None, description="宋体、楷体、黑体，使用已有字体选项。")
    line_height: float | None = Field(default=None, ge=1.2, le=2.6)
    page_width: int | None = Field(default=None, ge=480, le=1200)
    show_goal: bool | None = None
    show_word_count: bool | None = None
    show_ai_marks: bool | None = None
    show_line_numbers: bool | None = None
    reason: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def valid_change(self):
        if self.font_size is not None and self.font_size_delta is not None:
            raise ValueError("字号绝对值和增量只能选择一种。")
        if all(value is None for key, value in self.model_dump().items() if key != "reason"):
            raise ValueError("请指定主题、正文排版或编辑器显示选项。")
        return self


class DiscoverOperationsArgs(BaseModel):
    model_config = _DTO
    query: str = Field(default="", max_length=200, description="功能关键词，可用中文或路径词如 chapters、models、export；空串列出全部，使用 offset 翻页。")
    operation: str | None = Field(default=None, description="功能清单返回的完整 operation。执行前必须用此字段获取输入参数及 Schema。")
    offset: int = Field(default=0, ge=0)
    category: str | None = Field(default=None, max_length=80, description="按作品、卷章、设定、知识库、项目调查等目录领域筛选；省略时搜索全部领域。")


class ReadTaskRecordArgs(BaseModel):
    model_config = _DTO
    action_id: str | None = Field(default=None, max_length=150, description="省略时列举当前任务执行记录；填写原 logical_action_id 可分页读取完整结果。")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=6000, ge=1, le=20000)


class WorkspaceOperationArgs(BaseModel):
    model_config = _DTO
    operation: str = Field(min_length=1, description="从功能清单获取的完整操作标识，不得猜测。")
    path: dict[str, str] = Field(default_factory=dict, description="路径参数，必须使用读取结果中的真实 ID。")
    query: dict[str, Any] = Field(default_factory=dict, description="查询参数。")
    body: dict[str, Any] | None = Field(default=None, description="按输入 Schema 构造的 JSON 请求体。")
    reason: str = Field(min_length=1, max_length=300, description="给作者看的具体操作说明，写清对象、目的和变更。")
    wait_seconds: int = Field(default=0, ge=0, le=30, description="读取后台任务状态时可先等待 1 到 30 秒，避免频繁查询；写操作必须为 0。")
    attachment_id: str | None = Field(default=None, description="仅上传操作使用的本会话附件 ID。读取附件正文时不要填写此顶层字段，应在 path 中填写 session_id 和 attachment_id。multipart 功能以 file 字段上传，body 作为表单字段；归档上传功能发送原始文件。")


class OpenWorkspaceViewArgs(BaseModel):
    model_config = _DTO
    view: Literal["chapter", "settings", "knowledge", "agents", "stats", "bible", "archive", "context", "console", "prompts", "craft", "style", "patches", "canon", "asset-proposals", "wizard"]
    chapter_id: str | None = Field(default=None, description="打开章节时填写已查询到的真实章节 ID。")
    asset_id: str | None = Field(default=None, description="在 bible 页定位一条真实设定或大纲资产。")
    document_id: str | None = Field(default=None, description="在 knowledge 页定位已导入的资料。")
    job_id: str | None = Field(default=None, description="在 wizard 页打开已有章节任务的产物和人审，不启动新任务。")
    reason: str = Field(min_length=1, max_length=300)


TOOL_ARGS: dict[ToolName, type[BaseModel]] = {
    ToolName.READ_TASK_RECORD: ReadTaskRecordArgs,
    ToolName.SET_WORKSPACE_PREFERENCES: WorkspacePreferencesArgs,
    ToolName.LIST_DELEGATIONS: ListDelegationsArgs,
    ToolName.DELEGATE_AGENT: DelegateAgentArgs,
    ToolName.INSPECT_DELEGATION: InspectDelegationArgs,
    ToolName.UPDATE_PLAN: UpdatePlanArgs,
    ToolName.DISCOVER_OPERATIONS: DiscoverOperationsArgs,
    ToolName.READ_WORKSPACE: WorkspaceOperationArgs,
    ToolName.EXECUTE_OPERATION: WorkspaceOperationArgs,
    ToolName.OPEN_WORKSPACE_VIEW: OpenWorkspaceViewArgs,
    ToolName.READ_PROJECT_INFO: ReadProjectInfoArgs,
    ToolName.READ_SETTINGS: ReadSettingsArgs,
    ToolName.READ_OUTLINE: ReadOutlineArgs,
    ToolName.READ_CHAPTER: ReadChapterArgs,
    ToolName.READ_REDLINES: ReadRedlinesArgs,
    ToolName.READ_FORESHADOWS: ReadForeshadowsArgs,
    ToolName.SEARCH_PROJECT: SearchProjectArgs,
    ToolName.ASK_USER: AskUserArgs,
    ToolName.PROPOSE_SETTINGS: ProposeSettingsArgs,
}


#: 工具 → 给模型看的中文说明。
#:
#: 这些话直接进 prompt，是模型判断「什么时候该调这个工具」的唯一依据。
#: 写得含糊的后果不是它不调，是它**在错误的时机调** —— 例如把
#: `propose_settings` 当成保存草稿的地方，一轮提二十条没依据的设定。
TOOL_DESCRIPTIONS: dict[ToolName, str] = {
    ToolName.READ_TASK_RECORD: "按页回读当前任务原始执行记录。长结果或历史轮次被压缩后，用 action_id、offset、limit 继续调查；无 action_id 时列举记录。",
    ToolName.SET_WORKSPACE_PREFERENCES: "修改当前设备主题、正文字号、字体、行距、页宽与编辑器显示选项。界面实际保存并回读后才完成；页面关闭时等待。字号调大一级使用 font_size_delta=1。",
    ToolName.LIST_DELEGATIONS: "列出可用的五类专业 Agent、按需调用说明与当前会话已有委派；继续任务时先查它。",
    ToolName.DELEGATE_AGENT: "按需委派一个专业 Agent，复用真实 LangGraph 创作任务。先发现对应业务接口获取参数 Schema。只调用当前需要的角色；独立章节可先分别启动再等待。返回 202 只表示已启动，不表示完成。",
    ToolName.INSPECT_DELEGATION: "查询本会话子任务状态，必要时等待最多30秒，并在结束或暂停后读取蓝图、正文和审稿结果。看到实际结果后才能安排依赖它的下一步。",
    ToolName.UPDATE_PLAN: "维护复杂任务的简短步骤与进度，让作者看到当前安排。计划仅为进度记录，不会自动执行；完成状态必须有实际结果支持。简单任务无需计划。",
    ToolName.DISCOVER_OPERATIONS: "查找工作台全部业务功能：作品、卷章、正文、大纲、设定、知识库、创作审稿、任务、导入导出、备份、模型与提示词配置。先搜索清单，再用 operation 获取参数要求。",
    ToolName.READ_WORKSPACE: "调用注册表标明 effect=read 的功能读取数据，包括章节目录、任务进度、统计、配置和只读搜索；即使是 GET，有副作用也不能调用。",
    ToolName.EXECUTE_OPERATION: "执行已发现的工作台功能，复用界面按钮的真实接口。普通草稿任务直接执行；需要确认时界面展示操作，作者批准后自动继续。202 仅代表任务启动，须查询 job 状态，不得宣称已完成。",
    ToolName.OPEN_WORKSPACE_VIEW: "在工作台打开指定功能页面或章节，方便作者查看结果。打开章节须先查询 ID。",
    ToolName.READ_PROJECT_INFO: (
        "读取本书的基本信息：书名、题材、预计总字数、单章目标字数。"
        "在你需要知道这本书的体裁与规模时调用。"
    ),
    ToolName.READ_SETTINGS: (
        "读取本书已确认的设定条目（角色、地点、物品、世界规则等）。"
        "**在提出任何新设定之前必须先调用一次**：不看现有设定就提议，"
        "会重复已有条目或与既定设定冲突。"
    ),
    ToolName.READ_OUTLINE: "读取三级大纲（卷纲、章纲、场景）。讨论剧情走向时调用。",
    ToolName.READ_CHAPTER: (
        "读取某一章的正文。按章号取，章号从 1 起。"
        "在需要引用前文具体情节时调用，不要凭记忆推测已写过的内容。"
    ),
    ToolName.READ_REDLINES: (
        "读取本书的红线清单（绝对不能违反的约束）。"
        "涉及正文与设定判断时调用——违反红线的产出用户一定会退回。"
    ),
    ToolName.READ_FORESHADOWS: "读取伏笔清单及其状态（已埋设、待回收、已回收）。",
    ToolName.SEARCH_PROJECT: (
        "在本书的设定与正文里按关键词检索。"
        "在你不确定某个名字或概念是否已经存在时调用。"
    ),
    ToolName.ASK_USER: (
        "向作者提一个问题，并给出 2 到 4 个候选答案让他点选。"
        "\n\n"
        "**在你需要作者拍板的地方一律用这个工具，不要在正文里问。**"
        "题材、书名、主角设定这类决定必须由作者做，你替他选了他就得推翻重来。"
        "\n\n"
        "每个选项要带一句完整的回填话术（`fills`）——那句话会作为作者的下一句"
        "发言重新进入对话，所以它必须是一句能独立读懂的话，不是按钮文字的复制。"
        "\n\n"
        "确实没有候选答案时（缺的信息太多，列不出分支）可以只问不给选项。"
    ),
    ToolName.PROPOSE_SETTINGS: (
        "把一批设定提交给作者确认。"
        "\n\n"
        "**这不是保存，是提交待确认。**作者点确认后它们成为提案，"
        "还需要他在设定库里逐条批准才会真正进入本书的正式设定。"
        "\n\n"
        "调用前必须先 `read_settings` 看过现有设定。每条都要给出 `rationale`"
        "（依据）：作者要靠它判断这条是他说过的，还是你替他想的。"
    ),
}


def _strip_class_docstrings(schema: dict[str, Any]) -> dict[str, Any]:
    """去掉 pydantic 从类 docstring 生成的 `description`。

    ## 为什么必须去掉

    Pydantic 把类的 docstring 原样放进 schema 的 `description`。而本仓库的
    docstring 写的是**给维护者的判断依据** —— 规格章节号、「为什么不这样做」、
    历史缺陷的成因。这些整段发给模型有两处代价：

    1. **占 token。** 九个工具、每个带嵌套模型，一次请求多出几千 token，
       而这是每一轮都要重发的。
    2. **误导模型。** 那些话在讲 `IntentResult`、`unknown` 意图、最高原则 17
       —— 模型没有这些上下文，读到的是一堆指向不明的约束，而它会试图遵守。

    字段级的 `description`（`Field(description=...)`）**保留**：那是刻意写给
    模型的说明书。也就是说这个函数的作用是把两种读者的文字分开 ——
    类 docstring 给人看，字段 description 给模型看。
    """
    schema.pop("title", None)
    schema.pop("description", None)
    for definition in (schema.get("$defs") or {}).values():
        if isinstance(definition, dict):
            definition.pop("description", None)
    # 字段上的 title 也是 pydantic 按字段名自动生成的（`Asset Type`），
    # 与字段名本身重复。留着只是占位。
    for prop in (schema.get("properties") or {}).values():
        if isinstance(prop, dict):
            prop.pop("title", None)
    for definition in (schema.get("$defs") or {}).values():
        for prop in (definition.get("properties") or {}).values():
            if isinstance(prop, dict):
                prop.pop("title", None)
    return schema


def tool_json_schema(name: ToolName) -> dict[str, Any]:
    """生成一个工具的 OpenAI function-calling 定义。"""
    schema = _strip_class_docstrings(TOOL_ARGS[name].model_json_schema())
    return {
        "type": "function",
        "function": {
            "name": name.value,
            "description": TOOL_DESCRIPTIONS[name],
            "parameters": schema,
        },
    }


def all_tool_schemas() -> list[dict[str, Any]]:
    """全部工具的定义，可直接放进 `CompletionRequest.tools`。

    顺序按 `ToolName` 的声明顺序（读取 → 提问 → 写入），刻意让读取工具排在
    前面：模型对靠前的工具略有偏好，而这个顺序恰好也是我们希望的行为
    —— 先看再问再提。
    """
    return [tool_json_schema(name) for name in ToolName]


# ============================================================================
# 工具执行结果
# ============================================================================


class ToolOutcome(str, Enum):
    """一次工具执行的结局。

    ## 为什么「等用户」要拆成两个值

    两种暂停在**持久化要求**上完全不同，而合成一个值会让这个差别消失：

    - `AWAITING_CONFIRMATION`：产出了待执行的操作卡。卡片**必须**落库 ——
      它代表一个已经提出、等待授权的动作。丢了它用户会看到一个点了没反应的
      死钮，或者一批凭空消失的提案（`append_chat_message` 的文档记着这个
      已经修过一次的缺陷）。
    - `AWAITING_ANSWER`：向用户提了个带选项的问题。选项是**当轮的输入辅助**，
      不是待执行的动作。问题正文已经在消息里，刷新后用户照样能自己打字回答。

    拆开的实际收益：`ToolResult` 的构造期校验能各自要求正确的载荷（卡片 vs
    选项），而不是笼统地要求「至少有点什么」。
    """

    #: 执行完成，`data` 里是结果。
    OK = "ok"
    #: 参数不合法或对象不存在。`message` 是给**模型**看的中文说明，
    #: 它应当据此改参数重试。
    FAILED = "failed"
    #: 产出了待确认的操作卡，循环暂停等用户授权。
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    #: 向用户提了问题，循环暂停等回答。
    AWAITING_ANSWER = "awaiting_answer"


class ToolResult(BaseModel):
    """一次工具执行的结果，回喂给模型。

    ## 为什么失败也要回给模型，而不是抛异常中断循环

    模型给错参数是常态（章号写成不存在的 99、asset_type 拼错）。中断整个
    回合意味着用户看到一句「生成失败」，而模型本来只需要换个参数再试一次。

    但这有个前提：错误信息必须让模型**知道怎么改**。所以 `message` 不能是
    「参数校验失败」，要是「第 99 章不存在，本书目前有 12 章」。
    """

    model_config = _DTO

    call_id: str
    tool_name: str
    outcome: ToolOutcome
    #: 成功时的结果数据。
    data: dict[str, Any] | None = None
    #: 失败原因，或需要用户确认时的说明。中文（规格 23.1）。
    message: str | None = None
    #: `AWAITING_CONFIRMATION` 时产出的操作卡。形状与 `chat_action_cards` 一致，
    #: 交给 `StateManager.append_chat_message` 落库（那里同事务建确认单据）。
    cards: list[dict[str, Any]] = Field(default_factory=list)
    #: `AWAITING_ANSWER` 时要问的问题。
    pending_question: str | None = None
    #: `AWAITING_ANSWER` 时给用户点选的候选答案。可以为空（开放问题）。
    pending_options: list[ClarifyingOption] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_shape_matches_outcome(self) -> ToolResult:
        """结局与载荷必须一致。

        四条，让每个结局都对应一种确定的载荷形状。循环层于是只看 `outcome`
        就知道该读哪个字段，不必逐个判空。
        """
        if self.outcome is ToolOutcome.FAILED and not (self.message or "").strip():
            raise ValueError(
                "工具执行失败时必须给出 message —— 那是模型据以修正参数的"
                "唯一信息。缺了它模型只会用同样的参数再试一次。"
            )
        if self.outcome is ToolOutcome.AWAITING_CONFIRMATION and not self.cards:
            raise ValueError(
                "结局是「等用户确认」却没有任何操作卡，用户没有可点的东西，"
                "这一轮会永久停住。"
            )
        if self.outcome is ToolOutcome.AWAITING_ANSWER and not (
            self.pending_question or ""
        ).strip():
            raise ValueError(
                "结局是「等用户回答」却没有问题正文，界面无从显示要问什么。"
            )
        if self.outcome is not ToolOutcome.AWAITING_ANSWER and self.pending_options:
            raise ValueError(
                "只有「等用户回答」才能携带候选答案。别的结局带选项，"
                "界面会渲染出一组点了不知道会发生什么的按钮。"
            )
        return self

    def for_model(self) -> str:
        """把结果压成回喂给模型的文本。

        ## 为什么用 JSON 文本而不是让模型看结构

        工具结果在协议上就是字符串（`role: "tool"` 的 content）。这里统一
        序列化，而不是各调用点自己拼 —— 拼法不一致会让模型在不同工具之间
        看到不同的数据形状，从而对同一类结果给出不一致的解读。
        """
        import json

        if self.outcome is ToolOutcome.FAILED:
            return json.dumps(
                {"error": self.message}, ensure_ascii=False, default=str
            )
        payload: dict[str, Any] = {"result": self.data if self.data is not None else {}}
        if self.message:
            payload["note"] = self.message
        return json.dumps(payload, ensure_ascii=False, default=str)


class ToolLoopStop(str, Enum):
    """循环为什么停下来。

    每个取值都对应一种**用户能看懂的**结局。刻意不设「其他」：那会让界面
    只能显示「已结束」，而用户真正想知道的是「AI 说完了」还是「它卡住了」。
    """

    #: 模型给出了最终答复，不再要求调工具。正常收敛。
    ANSWERED = "answered"
    #: 用户要求停止；本轮不再执行工具或保存新的助手产物。
    CANCELLED = "cancelled"
    #: 模型提出了需要用户授权的操作。等确认。
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    #: 模型问了用户一个问题。等回答。
    AWAITING_ANSWER = "awaiting_answer"
    #: 撞上轮数上限。这是**异常**，界面必须明示（见循环层的说明）。
    MAX_ROUNDS = "max_rounds"
    #: 撞上成本上限（`agents.max_cost`，规格 3.3）。
    #:
    #: 与 `MAX_ROUNDS` 分开而不是合成「被限制了」：两者用户要做的事不同。
    #: 撞轮数说明这个问题需要的步骤多，可以拆开问；撞成本说明模型太贵或
    #: 上限设得太低，要去改配置。合成一个值会让界面只能给一句两头不着的提示。
    COST_LIMIT = "cost_limit"
    #: 模型调用失败且无法继续。
    FAILED = "failed"
