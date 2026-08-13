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

    全部字段可选，只传要改的。
    """

    title: str | None = Field(default=None, min_length=1, max_length=200)


class ProjectView(BaseModel):
    """项目的对外视图，含概览统计。"""

    model_config = _DTO

    project_id: str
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
    content: str | None = None
    #: 草稿。与 content 分开：草稿不是事实，不产生历史版本，不进检索
    #: （规格最高原则 13）。
    draft_content: str | None = None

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
    content: str | None = None
    draft_content: str | None = None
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
