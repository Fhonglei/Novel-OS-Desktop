"""项目、卷、章节契约与创作参数。

规格依据：
- 第 26.2 节：项目与章节接口清单。
- 第 29.2 节：项目级创作参数（10 项）。
- 第 29.3 节：字数控制。字数是确定性任务，用代码统计，不做成 Agent。
- 第 22 章 Phase 3 完成标准：「项目创建与创作参数」。

## 创作参数为什么在这里做范围校验

规格 29.2 说这些「是普通配置项，不是 Agent 决策」。数据库有 CHECK 约束
（`pov_mode`、`hook_required`），但数值范围没有——
`chapter_target_words = -100` 或 `chapter_word_tolerance = 50`（5000%）
都能写进库，然后在生成阶段变成难以定位的怪行为。

在 DTO 上校验，用户提交时就报错，且错误信息能明确说出合理范围。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.prose_text import ProseText

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=True)


class PovMode(str, Enum):
    """视角模式（规格 29.2 `pov_mode`）。"""

    FIRST = "first"                          # 第一人称
    THIRD_LIMITED = "third_limited"          # 第三人称限制
    THIRD_OMNISCIENT = "third_omniscient"    # 第三人称全知


class VolumeStatus(str, Enum):
    PLANNING = "planning"
    WRITING = "writing"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class ChapterStatus(str, Enum):
    """章节状态机（`001_initial_schema.sql` 的 CHECK 约束）。

    `COMMITTED` 不能由用户直接设置：提交必须走 Canon 变更确认流程，
    由 `commit_chapter()` 原子写入（规格 8.1 第 16 步）。
    """

    PLANNED = "planned"
    DRAFTING = "drafting"
    REVIEWING = "reviewing"
    REVISING = "revising"
    AWAITING_CONFIRM = "awaiting_confirm"
    COMMITTED = "committed"


#: 用户可直接设置的章节状态。与 `StateManager.CHAPTER_USER_SETTABLE_STATUSES`
#: 对应——有一条测试断言两边一致，防止只改一边。
USER_SETTABLE_CHAPTER_STATUSES: frozenset[ChapterStatus] = frozenset(
    {
        ChapterStatus.PLANNED,
        ChapterStatus.DRAFTING,
        ChapterStatus.REVIEWING,
        ChapterStatus.REVISING,
        ChapterStatus.AWAITING_CONFIRM,
    }
)


class CreationParams(BaseModel):
    """规格 29.2 的项目级创作参数。

    每个字段的范围都有理由，不是随手加的边界：

    - `chapter_target_words`：规格 29.2 写「网文常见 2000 到 4000」。
      不限制在这个区间（有人写短章），但下限 200 上限 50000——
      超出这个范围基本是填错单位（比如把总字数填进了单章字数）。
    - `chapter_word_tolerance`：0 到 1 的比例。规格 29.2 示例是 ±20%，
      即 0.20。写 20 会被当成 ±2000%，那等于没有约束。
    - `revision_max_rounds`：规格 29.2「建议 2 到 3」。上限 10——
      修订循环每轮都要跑审校组，轮数过高会烧掉整章的 token 预算
      （规格 8.3 的终止条件之一）。
    - `candidate_count`：规格 29.2「建议 1 到 3」。上限 5，同样是成本考虑。
    """

    model_config = _DTO

    #: 题材。影响审校权重与节奏标准（规格 29.4）。
    #: MVP 只做 default.yaml，其余题材留空文件与加载逻辑。
    genre: str = Field(default="default", min_length=1, max_length=50)
    target_total_words: int | None = Field(default=None, ge=1000)
    chapter_target_words: int | None = Field(default=None, ge=200, le=50_000)
    #: 允许偏差比例。0.20 表示 ±20%。
    chapter_word_tolerance: float | None = Field(default=None, gt=0, le=1)
    scenes_per_chapter_min: int | None = Field(default=None, ge=1, le=20)
    scenes_per_chapter_max: int | None = Field(default=None, ge=1, le=20)
    #: 是否强制章末钩子。
    hook_required: bool | None = None
    pov_mode: PovMode | None = None
    revision_max_rounds: int | None = Field(default=None, ge=0, le=10)
    candidate_count: int | None = Field(default=None, ge=1, le=5)
    #: 单章总 token 预算上限。规格 8.3 的循环终止条件之一。
    chapter_token_budget: int | None = Field(default=None, ge=1000)

    @model_validator(mode="after")
    def check_scene_range(self) -> CreationParams:
        low, high = self.scenes_per_chapter_min, self.scenes_per_chapter_max
        if low is not None and high is not None and low > high:
            raise ValueError(
                f"每章场景数下限（{low}）大于上限（{high}）。"
                "请把 scenes_per_chapter_min 设为不超过 scenes_per_chapter_max 的值。"
            )
        return self


class ProjectCreateRequest(CreationParams):
    """新建项目（规格 26.2 `POST /api/projects`）。

    继承创作参数：规格 29.2 说这些参数「新建项目时设定，之后可改」。
    未提供的字段用数据库默认值（见 `001_initial_schema.sql`）。
    """

    title: str = Field(min_length=1, max_length=200)


class ProjectUpdateRequest(CreationParams):
    """修改项目与创作参数（规格 26.2 `PUT /api/projects/{id}`）。

    全部字段可选，只传要改的。省略字段保留原值；全书目标与单章 token 预算
    传 null 时清空上限，其余字段传 null 时不修改。

    ## 为什么 `genre` 要在这里覆盖一次

    父类的 `genre` 默认值是 `"default"`（新建项目要有题材，不能为空）。
    但更新接口靠「字段为 None 就不写」来区分「没传」与「要改成这个值」——
    继承下来的 `"default"` 会让每一次**没传 genre 的局部更新**都变成
    一次隐式的 `genre = 'default'` 覆盖：用户先把题材设成 urban，
    之后只改单章字数，题材就被静默改回 default 了。

    所以更新 DTO 把它放宽成 `str | None`，语义与其余九项一致。
    校验范围（1 到 50 字符）保持不变。
    """

    title: str | None = Field(default=None, min_length=1, max_length=200)
    #: 见类文档：不能沿用父类的 `"default"`，否则局部更新会覆盖已设的题材。
    genre: str | None = Field(default=None, min_length=1, max_length=50)


class ProjectView(BaseModel):
    """项目的对外视图，含概览统计。"""

    model_config = _DTO

    project_id: str
    is_hidden: bool = False
    title: str
    genre: str
    target_total_words: int | None
    chapter_target_words: int
    chapter_word_tolerance: float
    scenes_per_chapter_min: int
    scenes_per_chapter_max: int
    hook_required: bool
    pov_mode: PovMode
    revision_max_rounds: int
    candidate_count: int
    chapter_token_budget: int | None
    created_at: datetime
    updated_at: datetime

    #: 概览统计。项目列表页需要这些数字，让前端逐个再查一次是多余的往返。
    volume_count: int = 0
    chapter_count: int = 0
    committed_chapter_count: int = 0
    committed_word_count: int = 0

    @property
    def progress_ratio(self) -> float | None:
        """已完成字数占预计总字数的比例。未设总字数时为 None。"""
        if not self.target_total_words:
            return None
        return min(1.0, self.committed_word_count / self.target_total_words)


class VolumeCreateRequest(BaseModel):
    """新建卷（规格 26.2 `POST /api/projects/{id}/volumes`）。

    `volume_number` 留空时自动取下一个可用卷号——
    连续创建多卷时不必让用户自己数到第几卷了。
    """

    model_config = _DTO

    title: str = Field(min_length=1, max_length=200)
    volume_number: int | None = Field(default=None, ge=1)
    summary: str | None = Field(default=None, max_length=5000)


class VolumeUpdateRequest(BaseModel):
    model_config = _DTO

    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=5000)
    status: VolumeStatus | None = None


class ProjectVisibilityRequest(BaseModel):
    model_config = _DTO
    is_hidden: bool


class ChapterMoveRequest(BaseModel):
    model_config = _DTO
    volume_id: str = Field(min_length=1)
    expected_volume_id: str = Field(min_length=1)


class VolumeView(BaseModel):
    model_config = _DTO

    volume_id: str
    project_id: str
    volume_number: int
    title: str
    summary: str | None
    status: VolumeStatus
    created_at: datetime
    updated_at: datetime
    chapter_count: int = 0
    committed_word_count: int = 0


class ChapterCreateRequest(BaseModel):
    """新建章节（规格 26.2 `POST /api/volumes/{id}/chapters`）。

    不接受正文：新章节的 content 一律为空。正文只能经草稿保存、
    正文写入或提交流程进入，避免绕过「草稿不是事实」的路径
    （规格最高原则 13）。

    `chapter_number` 留空时自动取项目内下一个可用章节号。
    """

    model_config = _DTO

    title: str = Field(min_length=1, max_length=200)
    chapter_number: int | None = Field(default=None, ge=1)
    #: 本章目标。规格 11.2 第 2 项：章节目标永远注入，不可裁剪。
    chapter_goal: str | None = Field(default=None, max_length=5000)


class ChapterUpdateRequest(BaseModel):
    """修改章节（规格 26.2 `PUT /api/chapters/{id}`：保存正文，用户手动编辑）。

    `content` 传入即写正文并生成一个历史版本（`source='user'`）。
    只改标题不传 content 就不产生版本——改个错别字标题不该在版本列表里
    留一条记录。

    `status` 不接受 `committed`：提交必须走 Canon 变更确认流程。
    """

    model_config = _DTO

    title: str | None = Field(default=None, min_length=1, max_length=200)
    chapter_goal: str | None = Field(default=None, max_length=5000)
    summary: str | None = Field(default=None, max_length=10_000)
    status: ChapterStatus | None = None
    #: 用户手动编辑的正文。
    content: ProseText | None = None
    #: 草稿。与 content 分开：草稿不是事实，不产生历史版本，不进检索
    #: （规格最高原则 13）。
    draft_content: ProseText | None = None
    #: 乐观锁：调用方声明「我基于这个时间点的章节做的修改」（就是读取时
    #: 拿到的 updated_at，原样带回）。给了且与当前值不一致 → 整个请求被拒
    #: （409），一个字段都不写。浏览器模式下两个标签页开同一章、修订确认
    #: 或 AI 生成改了草稿——这些场景里静默的「最后写入赢」会吃掉正文，
    #: 而正文丢失是这个软件里最不可原谅的事故（撤销吃正文那次的教训）。
    #: None 表示不校验，兼容不带 base 的旧调用方。
    expected_updated_at: datetime | None = None

    @model_validator(mode="after")
    def check_status_not_committed(self) -> ChapterUpdateRequest:
        if self.status is ChapterStatus.COMMITTED:
            raise ValueError(
                "不能直接把章节状态改成「已提交」。"
                "提交必须经过 Canon 变更确认流程，由提交接口原子写入"
                "（规格 8.1 第 16 步）。"
            )
        return self


class WordCountReport(BaseModel):
    """字数与目标的对照（规格 29.3）。

    规格 29.3 定了三档判定：
    - 在容差内：正常
    - 超出容差：一条 minor Finding，不是 blocker
    - 低于目标 50%：blocker，说明写手没写完

    这里只算并给出结论，不生成 Finding——Finding 属于审校流程
    （Phase 8）。字数统计本身是确定性任务，用代码实现（规格 7.5、29.3）。
    """

    model_config = _DTO

    word_count: int
    target_words: int
    tolerance: float
    #: 允许区间。
    min_acceptable: int
    max_acceptable: int
    within_tolerance: bool
    #: 'ok' / 'too_short' / 'too_long' / 'severely_short'
    verdict: Literal["ok", "too_short", "too_long", "severely_short"]
    #: 面向用户的中文说明。
    message: str


class ChapterView(BaseModel):
    """章节的对外视图。

    `content` 与 `draft_content` 可选：列表接口不返回正文（几百章 × 几千字
    会让响应体到几 MB），详情接口才返回。
    """

    model_config = _DTO

    chapter_id: str
    volume_id: str
    project_id: str
    chapter_number: int
    title: str
    chapter_goal: str | None
    word_count: int
    status: ChapterStatus
    summary: str | None
    committed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    has_draft: bool = False
    content: ProseText | None = None
    draft_content: ProseText | None = None
    #: 字数对照。仅详情接口填充。
    word_count_report: WordCountReport | None = None


class ChapterVersionView(BaseModel):
    """章节历史版本（规格 26.2 `GET /api/chapters/{id}/versions`）。"""

    model_config = _DTO

    version_id: str
    version_number: int
    word_count: int
    source: Literal["user", "agent", "commit", "import"]
    source_detail: str | None
    created_at: datetime


class ChapterVersionDetailView(ChapterVersionView):
    """单个历史版本，含完整正文。

    与列表接口分开：列表可能有几十条，每条几千字会让响应体到几百 KB
    （`repositories.list_by_volume` 出于同一理由不返回 content）。
    """

    model_config = _DTO

    chapter_id: str
    content: ProseText


class GoalItemView(BaseModel):
    """一条章节目标（迁移 014）。

    ## 勾选由用户点，不由 AI 判定

    「这条目标写到了没有」是判断，不是确定性计算。做成自动勾选就是把模型
    意见显示成事实，用户会据此认为某条已经交代过、然后不再检查。
    所以刻意**没有** `detected_by` / `confidence` 之类的字段——
    这个契约本身就拒绝了自动判定（与最高原则 13 同一个道理）。
    """

    model_config = _DTO

    item_id: str
    chapter_id: str
    #: 显示顺序，0 起连续。由服务层归一化，前端直接按数组顺序渲染即可。
    position: int
    text: str
    done: bool
    #: 勾上的时间。取消勾选时回到 None，不留旧值。
    done_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RecycleChapterRequest(BaseModel):
    """把章节移进回收站（K-3）。

    `reason` 可空：删一章往往就是「写废了」，强制填理由只会让用户敷衍地打个
    句号。有理由时回收站列表会显示它，便于几天后回头判断该不该恢复。
    """

    model_config = _DTO

    reason: str | None = Field(default=None, max_length=500)


class GoalItemCreateRequest(BaseModel):
    model_config = _DTO

    text: str = Field(min_length=1, max_length=500)


class GoalItemUpdateRequest(BaseModel):
    """改一条目标。三个字段可单独给，都不给则报错。"""

    model_config = _DTO

    text: str | None = Field(default=None, min_length=1, max_length=500)
    done: bool | None = None
    position: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _require_one_field(self) -> "GoalItemUpdateRequest":
        if self.text is None and self.done is None and self.position is None:
            raise ValueError("至少要给出 text、done、position 之一。")
        return self


class ChapterTargetWordsRequest(BaseModel):
    """设定本章目标字数（迁移 027）。

    `target_words` 必须显式给出：给数字是「本章写这么多」，给 null 是「跟随
    作品默认」。不设默认值——空请求体 `{}` 若被当成 null，一次漏传字段的
    调用就会悄悄清掉用户的设定。
    """

    model_config = _DTO

    target_words: int | None = Field(ge=200, le=50_000)


class ChapterTargetWordsView(BaseModel):
    """本章目标字数的全貌：本章设定、作品默认、实际采用哪一个。"""

    model_config = _DTO

    chapter_id: str
    #: 本章单独设定的值；没设过为 None。
    target_words: int | None
    #: 作品默认的单章目标字数。
    default_target_words: int
    #: 写手收到、审校与详情页判定用的那个数。
    effective_target_words: int
    source: Literal["chapter", "project"]
    message: str


class ChapterGoalView(BaseModel):
    """章节目标的全貌：自由文本 + 勾选清单。

    两者并存而不是二选一：`chapter_goal` 那一列在已有项目里有真实内容，
    且它是生成指令的一部分。**不做自动拆分**——把一段散文静默切成清单项
    会产出一堆读不通的条目（详见迁移 014 文件头）。
    """

    model_config = _DTO

    chapter_id: str
    #: 自由文本目标。可能为 None（新章节还没填）。
    goal_text: str | None
    items: list[GoalItemView] = Field(default_factory=list)
    done_count: int = 0
    total_count: int = 0
    #: 自由文本里有内容、但还没有任何清单项。界面据此提供「拆成清单项」。
    can_split_text: bool = False
    message: str


class ChapterRestoreView(BaseModel):
    """回滚到某个历史版本的结果
    （`POST /api/chapters/{id}/versions/{vid}/restore`）。

    ## 回滚只写草稿，不动正文

    正文 `content` 在已提交章节里就是 Canon，覆盖它等于绕过 Canon 变更确认
    流程（最高原则 11、12）。所以回滚把目标版本的内容放进 `draft_content`，
    用户在编辑器里看到它、继续改，想定稿仍走正常的正文保存与提交。
    这样回滚对任何状态的章节都是安全的，也不需要按状态分叉。
    """

    model_config = _DTO

    chapter_id: str
    #: 取回的是哪一版。
    restored_from_version_number: int
    #: 回滚前的内容被存成了第几版。None 表示没有新建快照，理由见下一个字段。
    snapshot_version_number: int | None
    #: 没建快照的原因。必须说出来——「悄悄没留」和「不需要留」对用户是两件事。
    snapshot_skipped_reason: str | None
    #: 取回的正文。一并返回，省掉前端再取一次。
    content: ProseText
    word_count: int
    #: 面向用户的中文说明（规格 23.1）。
    message: str


class DiffSideKind(str, Enum):
    """比对的一侧是什么。

    `DRAFT` 与 `CONTENT` 必须分开，不能合成一个「当前」：草稿不是事实
    （规格最高原则 13），把它和正式正文混成一个概念，用户就无法分辨
    自己在和哪一份东西比。
    """

    VERSION = "version"      # 某条历史版本
    DRAFT = "draft"          # 章节草稿 draft_content
    CONTENT = "content"      # 正式正文 content


class DiffSideRef(BaseModel):
    """比对的一侧。"""

    model_config = _DTO

    kind: DiffSideKind
    #: 仅 kind=version 时必填。
    version_id: str | None = None

    @model_validator(mode="after")
    def _check_version_id(self) -> "DiffSideRef":
        if self.kind is DiffSideKind.VERSION and not self.version_id:
            raise ValueError("比对历史版本时必须给出 version_id。")
        if self.kind is not DiffSideKind.VERSION and self.version_id:
            raise ValueError(
                f"kind={self.kind.value} 不接受 version_id；"
                "要比对历史版本请把 kind 设为 version。"
            )
        return self


class ChapterDiffRequest(BaseModel):
    """两版正文比对（`POST /api/chapters/{id}/versions/diff`）。

    用 POST 而不是 GET：两侧引用是结构化对象，塞进查询串就得自己定一套
    字符串编码再解析，而 `POST /api/search` 已经为「计算型只读」立了先例。
    """

    model_config = _DTO

    #: 旧版一侧。
    left: DiffSideRef
    #: 新版一侧。
    right: DiffSideRef


class DiffSegmentView(BaseModel):
    """行内一小段。"""

    model_config = _DTO

    op: Literal["equal", "insert", "delete"]
    text: ProseText


class DiffLineView(BaseModel):
    """一段（一行）的比对结果。

    行号 1 起，与编辑器行号一致。纯新增的行没有左行号，纯删除的行没有
    右行号——用 0 占位会让前端渲染出「第 0 段」这种不存在的位置。
    """

    model_config = _DTO

    op: Literal["equal", "insert", "delete", "replace"]
    left_line: int | None
    right_line: int | None
    segments: list[DiffSegmentView]
    #: 这一行太长，跳过了字符级比对，只给整段删+整段插。
    #: 必须让前端知道，否则用户会以为「整段都变了」是事实
    #: （见 `services/text_diff.py` 的 CHAR_LEVEL_BUDGET）。
    char_level_skipped: bool


class ChapterDiffView(BaseModel):
    """整章比对结果。"""

    model_config = _DTO

    chapter_id: str
    left: DiffSideRef
    right: DiffSideRef
    #: 两侧字数，按规格 29.3 的中文口径统计。
    left_word_count: int
    right_word_count: int
    lines: list[DiffLineView]
    lines_added: int
    lines_removed: int
    lines_changed: int
    chars_inserted: int
    chars_deleted: int
    #: 两侧完全一致。单独给布尔量，不让前端拿三个计数反推——
    #: 要显示的结论是「完全相同」，而不是「0 增 0 删 0 改」。
    identical: bool


class SearchRequest(BaseModel):
    """全文检索（规格 26.2 `POST /api/search`）。"""

    model_config = _DTO

    query: str = Field(min_length=1, max_length=500)
    project_id: str | None = None
    limit: int = Field(default=50, ge=1, le=500)
    #: 默认不搜草稿：草稿不是事实，混进检索结果容易误导
    #: （规格最高原则 13）。
    include_drafts: bool = False


class SearchHitView(BaseModel):
    model_config = _DTO

    chapter_id: str
    project_id: str
    chapter_number: int
    title: str
    snippet: str
    rank: float | None
    #: 走的是哪条检索路径。trigram 分词器对 ≤2 字查询无法 MATCH，
    #: 此时退到 LIKE（无 rank）——见 `database/search.py` 的说明。
    strategy: Literal["match", "like"]
