"""新项目冷启动检测与引导（规格 29.1）。

规格依据：
- 第 29.1 节：新项目冷启动流程 8 步，与末句「第 7 步可跳过，但跳过后
  AI 味检测的统计层没有基线可比，只能跑规则层。UI 必须提示这一点」。
- 第 29.2 节：项目级创作参数（第 1 步要检的字段来源）。
- 第 10.1 节：三层分层。第 3 步只要求提案存在（candidate 即可），
  第 4 步才要求已写入 Canon —— 这两步的差别正是「用户逐项确认」。
- 第 23.1 节：不允许静默失败，面向用户的提示必须是中文且说明下一步怎么做。

## 进度不落库，靠数据反推

没有 `coldstart_step` 之类的进度字段。每一步的判据都从项目现有数据
反推：填了哪些创作参数、有哪些资产、资产处在哪一层。

这样做的理由是一致性。进度字段一旦存在就会与事实脱节——用户从设定库
界面直接补了一条红线、或者把一条卷纲从 plan 降回 candidate，进度字段
不会跟着变，UI 就会引导用户去做一件已经做过（或已经失效）的事。
反推的代价是每一步都必须能用查询表达，收益是任何入口的改动都即时反映。

## 与后续 Phase 的边界

第 5、6 步依赖 Phase 6 的大纲系统（三级大纲 CRUD 与大纲导演 Agent），
第 7 步的 StyleProfile 蒸馏依赖 Phase 8 的 AI 味检测统计层。

本阶段**不实现**那三步的生成能力，但检测逻辑是完整的：判据按最终形态
写好，数据满足时就会通过。缺失时按规格末句返回结构化 UI 提示
（`ui_hint`），由前端打开对应界面。这是「把流程串起来」的含义——
检测不打桩，只有生成能力留待后续 Phase。

## 这一层不做什么

**不查数据库，也不写库。** 三个 Repository 由构造函数传入，
与 `ChatQueryService` 同一纪律（规格最高原则 11、7.5 节）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from database.repositories import (
    AssetRecord,
    BibleRepository,
    ChapterRepository,
    ProjectRepository,
)
from schemas.bible import (
    AssetType,
    CharacterRole,
    NarrativeLineType,
    OutlineLevel,
)

logger = logging.getLogger("novel_os.services.coldstart")

#: 规格 29.1 的 8 步。索引 0 空置，让 `STEP_TITLES[n]` 直接对应步骤号 n。
STEP_TITLES: tuple[str, ...] = (
    "",
    "新建项目并填写基础参数",
    "选择创作起点",
    "生成初始设定提案",
    "逐项确认并写入 Canon",
    "生成并确认第一卷卷纲",
    "生成并确认前 5 章近纲",
    "提供或生成 StyleProfile",
    "进入正常章节生成流程",
)

TOTAL_STEPS = 8

#: 规格 29.1 第 6 步「生成前 5 章近纲」。
NEAR_TERM_CHAPTER_COUNT = 5

#: 第 1 步要求的创作参数（规格 29.1 第 1 步：书名、题材、预计总字数、
#: 单章目标字数）。`chapter_target_words` 有数据库默认值 3000，
#: 但 `target_total_words` 可以为 NULL，`genre` 的默认值是占位符 'default'。
#:
#: 把 'default' 当作未填是刻意的：冷启动向导的目的是让用户主动做完这些
#: 决定。题材会影响审校权重与节奏标准（规格 29.2、29.4），
#: 悄悄用占位值通过检测，等于让整本书跑在一套没人选过的标准上。
GENRE_PLACEHOLDER = "default"

#: 影响后续生成的两层（规格 10.1）。第 5、6、7 步要求大纲与风格档案
#: 至少到 plan —— candidate 永不进 ContextPacket（规格最高原则 17），
#: 停在 candidate 的卷纲对生成没有任何作用，不能算「用户已确认」。
CONFIRMED_STATUSES: frozenset[str] = frozenset({"canon", "plan"})


def _is_protagonist(record: AssetRecord) -> bool:
    """角色是主角。

    `role_type` 缺省时按 `CharacterPayload` 的默认值算 supporting，
    因此不认。冷启动第 3 步要的是「主角」，不是「有角色就行」。
    """
    return record.payload.get("role_type") == CharacterRole.PROTAGONIST.value


def _is_main_line(record: AssetRecord) -> bool:
    """叙事线是主线。

    核心冲突落在主线上。支线数量不限，但冷启动阶段必须先有主线——
    没有主线的项目，大纲导演 Agent 无从判断卷纲该推进什么。
    """
    return record.payload.get("line_type") == NarrativeLineType.MAIN.value


def _has_situation_detail(record: AssetRecord) -> bool:
    """角色资产里写了初始处境。

    「初始处境」在 16 类资产里没有专属类型，它可以表现为角色的身份 /
    背景（「被青岚宗放逐的前任少主」），也可以表现为一个地点、一个
    时间线事件或一层势力关系。这里判的是前者，后三种由
    `PROPOSAL_REQUIREMENTS` 里的其他候选类型覆盖。
    """
    return bool(
        (record.payload.get("identity") or "").strip()
        or (record.payload.get("background") or "").strip()
    )


@dataclass(frozen=True)
class ProposalRequirement:
    """初始设定提案的一项要求（规格 29.1 第 3 步的五项）。

    `asset_types` 是「能承载这一项的类型」，命中任一即算满足。
    多个候选类型不是放水：规格列的是内容要求，同一项内容在 16 类资产里
    往往有多种合理落法，钉死单一类型会逼用户把内容塞进不合适的类型。
    """

    #: 面向用户的名称，直接进提示文案与 `missing` 列表。
    label: str
    asset_types: tuple[AssetType, ...]
    #: 额外判据。类型对了还不够时用它（例如角色必须是主角）。
    predicate: Callable[[AssetRecord], bool] | None = None
    #: 这一项该怎么补。写进提示，让用户不必回去翻规格。
    hint: str = ""


#: 规格 29.1 第 3 步：「主角、初始处境、核心冲突、世界规则骨架、初始红线」。
PROPOSAL_REQUIREMENTS: tuple[ProposalRequirement, ...] = (
    ProposalRequirement(
        label="主角",
        asset_types=(AssetType.CHARACTER,),
        predicate=_is_protagonist,
        hint="需要一个 role_type 为 protagonist 的角色。",
    ),
    ProposalRequirement(
        label="初始处境",
        asset_types=(
            AssetType.CHARACTER,
            AssetType.LOCATION,
            AssetType.TIMELINE_EVENT,
            AssetType.FACTION,
        ),
        predicate=None,
        hint="可以写进主角的身份或背景，也可以是起点地点、开场事件或所属势力。",
    ),
    ProposalRequirement(
        label="核心冲突",
        asset_types=(AssetType.NARRATIVE_LINE,),
        predicate=_is_main_line,
        hint="需要一条 line_type 为 main 的主线叙事线。",
    ),
    ProposalRequirement(
        label="世界规则骨架",
        asset_types=(AssetType.WORLD_RULE,),
        predicate=None,
        hint="力量体系、社会规则或世界设定的基本约束，先给骨架即可。",
    ),
    ProposalRequirement(
        label="初始红线",
        asset_types=(AssetType.REDLINE,),
        predicate=None,
        hint="这本书绝对不能出现的内容或走向，后续审校会按它出 blocker。",
    ),
)


class ColdstartError(RuntimeError):
    """冷启动检测无法进行。面向用户的信息必须是中文（规格 23.1）。"""


class ColdstartProjectNotFoundError(ColdstartError):
    """项目不存在。

    单独一个类型是为了让 API 层能返回 404 —— 这与「项目存在但第 1 步
    没填完」是两件不同的事，后者是正常的检测结果（step 1, passed=False），
    不是错误。
    """


@dataclass
class _StepFailure:
    """一步没通过。字段与响应里的可选字段一一对应。"""

    message: str
    ui_hint: dict[str, Any] | None = None
    skippable: bool = False
    phase: str | None = None
    missing: list[str] = field(default_factory=list)


class ColdstartService:
    """冷启动 8 步检测与引导（规格 29.1）。"""

    def __init__(
        self,
        project_repo: ProjectRepository,
        bible_repo: BibleRepository,
        chapter_repo: ChapterRepository,
    ) -> None:
        self._projects = project_repo
        self._bible = bible_repo
        self._chapters = chapter_repo

    # ========================================================================
    # 对外入口
    # ========================================================================

    def check_and_guide(self, project_id: str) -> dict[str, Any]:
        """按顺序检测 8 步，返回第一个不满足的步骤与引导信息。

        **遇到第一个不满足的立即返回。** 后面的步骤依赖前面的产出——
        没有 Canon 设定就谈不上卷纲，没有卷纲就谈不上近纲。一次列出全部
        缺失项会让用户面对一张大部分条目根本还不该做的清单。

        Returns:
            检测结果字典。未通过时严格包含 `step`、`passed`、`message`，
            并按情况附带 `ui_hint`；8 步全过时严格返回规格要求的 ready 结构。

        Raises:
            ColdstartProjectNotFoundError: 项目不存在。
        """
        project = self._projects.get(project_id)
        if project is None:
            raise ColdstartProjectNotFoundError(
                f"项目 {project_id} 不存在，无法检测冷启动进度。"
                "请先在项目列表中新建项目，或确认传入的项目 ID 是否正确。"
            )

        checks: tuple[Callable[[str, dict[str, Any]], _StepFailure | None], ...] = (
            self._check_step1_project_params,
            self._check_step2_starting_point,
            self._check_step3_setting_proposal,
            self._check_step4_canon_confirmed,
            self._check_step5_volume_outline,
            self._check_step6_near_term_outlines,
            self._check_step7_style_profile,
            self._check_step8_ready,
        )

        for index, check in enumerate(checks, start=1):
            failure = check(project_id, project)
            if failure is not None:
                logger.info(
                    "项目 %s 冷启动停在第 %s 步（%s）", project_id, index, STEP_TITLES[index]
                )
                return self._response(index, failure)

        logger.info("项目 %s 冷启动 8 步全部通过", project_id)
        return {
            "step": TOTAL_STEPS,
            "passed": True,
            "message": "项目已就绪，可以开始对话",
            "ready": True,
        }

    # ========================================================================
    # 逐步判据
    #
    # 每个方法返回 None 表示这一步已满足，返回 _StepFailure 表示未满足。
    # ========================================================================

    def _check_step1_project_params(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 1 步：新建项目，填写书名、题材、预计总字数、单章目标字数。"""
        missing: list[str] = []

        if not (project.get("title") or "").strip():
            missing.append("书名")
        genre = (project.get("genre") or "").strip()
        if not genre or genre == GENRE_PLACEHOLDER:
            missing.append("题材")
        if not _positive(project.get("target_total_words")):
            missing.append("预计总字数")
        if not _positive(project.get("chapter_target_words")):
            missing.append("单章目标字数")

        if not missing:
            return None

        return _StepFailure(
            message=(
                f"项目基础参数还缺 {'、'.join(missing)}。"
                "请在项目设置里补全后再继续——题材影响审校权重与节奏标准，"
                "字数参数决定后续每章的目标与容差。"
            ),
            ui_hint={"action": "open_project_settings", "project_id": project_id},
            missing=missing,
        )

    def _check_step2_starting_point(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 2 步：选择起点，三种方式任选其一。

        规格 29.1 第 2 步的三条：

            a  一句话故事种子      -> 存了 reference 资产（灵感片段）
            b  已有设定文档批量导入 -> 存了任意设定类资产
            c  已有前几章旧文导入   -> 存了有正文的章节

        判据是「产物存在」而不是「用户点过哪个按钮」：三种方式最终都落成
        库里的数据，检测产物才能在用户换了入口时依然成立。
        """
        if self._bible.list_by_type(project_id, AssetType.REFERENCE.value, limit=1):
            return None
        if self._any_setting_asset(project_id):
            return None
        if self._has_imported_chapter(project_id):
            return None

        return _StepFailure(
            message=(
                "还没有创作起点。三种方式任选一种："
                "写一句话故事种子（例如「被逐出宗门的少年靠残缺功法逆袭」）、"
                "批量导入已有设定文档，或导入已写的前几章旧文让 AI 提取设定。"
            ),
            ui_hint={"action": "open_starting_point_picker", "project_id": project_id},
            missing=["故事种子 / 设定文档 / 已有章节"],
        )

    def _check_step3_setting_proposal(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 3 步：设定整理 Agent 扩写出初始 SettingProposal。

        五项内容：主角、初始处境、核心冲突、世界规则骨架、初始红线。

        这一步只要求**提案存在**，任意分层都算——Agent 产出一律先落
        candidate（规格 10.1），确认是第 4 步的事。把两步合并会让
        「用户逐项确认」这个动作在检测上消失。
        """
        missing = self._missing_requirements(project_id, statuses=None)
        if not missing:
            return None

        return _StepFailure(
            message=(
                f"初始设定提案还缺 {'、'.join(missing)}。"
                "可以在对话里描述这些内容，由设定整理 Agent 扩写成提案；"
                "也可以直接在设定库里手动新建。"
            ),
            ui_hint={"action": "open_setting_structurer", "project_id": project_id},
            missing=missing,
        )

    def _check_step4_canon_confirmed(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 4 步：用户逐项确认，写入 Canon。

        判据是这五项都有 `status='canon'` 的资产。停在 candidate 的提案
        不进 ContextPacket（规格最高原则 17），后续生成看不见它们。
        """
        missing = self._missing_requirements(project_id, statuses=frozenset({"canon"}))
        if not missing:
            return None

        return _StepFailure(
            message=(
                f"这些提案还没确认进 Canon：{'、'.join(missing)}。"
                "请在待确认列表里逐项检查后确认——只有 Canon 会进入后续生成的上下文，"
                "停在提案层的设定不会影响正文。"
            ),
            ui_hint={"action": "open_proposal_confirm_ui", "project_id": project_id},
            missing=missing,
        )

    def _check_step5_volume_outline(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 5 步：大纲导演 Agent 生成第一卷卷纲，用户确认（Phase 6 实现）。"""
        # `volume_number` 在 OutlinePayload 里是可选字段。没填的按「就是第一卷」
        # 算：冷启动阶段只可能有一卷，因此未标注卷号不构成歧义。
        # 若拒绝未标注的，用户会卡在一个无法从 UI 摆脱的状态里。
        outlines = [
            record
            for record in self._confirmed_outlines(project_id, level=OutlineLevel.VOLUME)
            if record.payload.get("volume_number") in (None, 1)
        ]
        if outlines:
            return None

        return _StepFailure(
            message=(
                "还没有已确认的第一卷卷纲（Phase 6 实现）。"
                "卷纲由大纲导演 Agent 生成、用户确认后生效；"
                "本阶段可以先在大纲编辑器里手动写入并确认，也可以暂时跳过。"
            ),
            ui_hint={"action": "open_outline_editor", "project_id": project_id},
            skippable=True,
            phase="Phase 6",
        )

    def _check_step6_near_term_outlines(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 6 步：生成前 5 章近纲，用户确认（Phase 6 实现）。

        逐章检查第 1 到 5 章是否都被已确认的近纲覆盖。只看「有没有近纲
        资产」是不够的：一条覆盖第 1 到 2 章的近纲不能算前 5 章都有了。
        """
        uncovered = self._uncovered_chapters(project_id)
        if not uncovered:
            return None

        return _StepFailure(
            message=(
                f"前 {NEAR_TERM_CHAPTER_COUNT} 章近纲还缺 "
                f"{'、'.join(uncovered)}（Phase 6 实现）。"
                "近纲由大纲导演 Agent 滚动生成、用户确认；本阶段可以暂时跳过。"
            ),
            ui_hint={"action": "open_chapter_goal_wizard", "project_id": project_id},
            skippable=True,
            phase="Phase 6",
            missing=uncovered,
        )

    def _check_step7_style_profile(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 7 步：用户提供或让 AI 生成 StyleProfile（Phase 8 实现）。

        规格 29.1 末句：「第 7 步可跳过，但跳过后 AI 味检测的统计层没有
        基线可比，只能跑规则层。UI 必须提示这一点。」

        这句话是本方法的全部理由。提示文案必须把代价说清楚——用户跳过时
        应当知道自己放弃了什么，而不是事后发现 AI 味检测只跑了一半。
        """
        profiles = self._generation_visible(project_id, AssetType.STYLE_PROFILE)
        if profiles:
            return None

        return _StepFailure(
            message=(
                "还没有 StyleProfile（Phase 8 实现）。"
                "可以粘贴 2000 字以上的样章由文风 Agent 蒸馏出档案，"
                "也可以直接选择预设倾向（简洁 / 细腻 / 冷硬 / 轻松）再手动微调。"
                "这一步可以跳过，但跳过后 AI 味检测的统计层没有基线可比，"
                "只能跑规则层。"
            ),
            ui_hint={"action": "open_chapter_creation_wizard", "project_id": project_id},
            skippable=True,
            phase="Phase 8",
        )

    def _check_step8_ready(
        self, project_id: str, project: dict[str, Any]
    ) -> _StepFailure | None:
        """第 8 步：进入第 8 章的正常章节生成流程，从第 1 章开始。

        走到这里意味着前 7 步都满足了，没有额外判据——第 8 步是「开始写」
        本身，不是又一道门禁。返回 None 让主流程给出 ready 响应。
        """
        return None

    # ========================================================================
    # 查询辅助
    # ========================================================================

    def _any_setting_asset(self, project_id: str) -> bool:
        """项目里有任何一条设定类资产。

        排除 `reference`（第 2 步 a 路径已单独判过）与 `outline`
        （大纲是第 5、6 步的产物，不能用它证明「有起点」）。
        """
        excluded = {AssetType.REFERENCE, AssetType.OUTLINE}
        for asset_type in AssetType:
            if asset_type in excluded:
                continue
            if self._bible.list_by_type(project_id, asset_type.value, limit=1):
                return True
        return False

    def _has_imported_chapter(self, project_id: str) -> bool:
        """项目里有带正文的章节（规格 29.1 第 2 步 c 路径）。

        空壳章节（`status='planned'`、字数 0）不算：那是排了个章节号，
        不是「已有前几章旧文」。
        """
        for chapter in self._chapters.list_by_project(project_id):
            if chapter.get("status") == "committed":
                return True
            if int(chapter.get("word_count") or 0) > 0:
                return True
        return False

    def _missing_requirements(
        self, project_id: str, *, statuses: frozenset[str] | None
    ) -> list[str]:
        """五项要求里还没满足的，返回中文标签列表。

        `statuses=None` 表示不限分层（第 3 步），
        `frozenset({'canon'})` 表示只认 Canon（第 4 步）。
        """
        missing: list[str] = []
        for requirement in PROPOSAL_REQUIREMENTS:
            if not self._requirement_satisfied(project_id, requirement, statuses):
                missing.append(requirement.label)
        return missing

    def _requirement_satisfied(
        self,
        project_id: str,
        requirement: ProposalRequirement,
        statuses: frozenset[str] | None,
    ) -> bool:
        for asset_type in requirement.asset_types:
            records = self._bible.list_by_type(project_id, asset_type.value)
            for record in records:
                if statuses is not None and record.status not in statuses:
                    continue
                if requirement.predicate is not None and not requirement.predicate(record):
                    continue
                if (
                    requirement.label == "初始处境"
                    and asset_type is AssetType.CHARACTER
                    and not _has_situation_detail(record)
                ):
                    # 角色能承载初始处境，但空壳角色不行。其他候选类型
                    # （地点 / 时间线事件 / 势力）存在本身即说明处境。
                    continue
                return True
        return False

    def _generation_visible(
        self, project_id: str, asset_type: AssetType
    ) -> list[AssetRecord]:
        """取会影响后续生成的资产（canon + plan，规格 10.1）。"""
        return self._bible.list_generation_visible(project_id, asset_type.value)

    def _confirmed_outlines(
        self, project_id: str, *, level: OutlineLevel
    ) -> list[AssetRecord]:
        """取指定层级的已确认大纲。"""
        return [
            record
            for record in self._generation_visible(project_id, AssetType.OUTLINE)
            if record.payload.get("level") == level.value
            and record.status in CONFIRMED_STATUSES
        ]

    def _uncovered_chapters(self, project_id: str) -> list[str]:
        """前 5 章里没有被已确认近纲覆盖的章节，返回中文标签。

        覆盖区间的空值按「无界」处理，与
        `BibleRepository.list_chapter_outlines()` 的 SQL 语义一致：
        没写区间的近纲视为覆盖全部章节。两处判定必须一致，
        否则冷启动说「已覆盖」而上下文组装时又取不到这条近纲。
        """
        near_terms = self._confirmed_outlines(project_id, level=OutlineLevel.NEAR_TERM)

        uncovered: list[str] = []
        for number in range(1, NEAR_TERM_CHAPTER_COUNT + 1):
            if not any(_covers(record, number) for record in near_terms):
                uncovered.append(f"第 {number} 章")
        return uncovered

    # ========================================================================
    # 响应装配
    # ========================================================================

    def _response(self, step: int, failure: _StepFailure) -> dict[str, Any]:
        """把一步的失败结果拼成响应。

        可选字段只在有值时出现：前端据 `ui_hint` 是否存在决定要不要给
        跳转按钮，恒定带一个 `None` 会让「有动作可做」这个判断变成
        对空值的检查。
        """
        response: dict[str, Any] = {
            "step": step,
            "passed": False,
            "message": failure.message,
            # 恒定带上 `ready`，与就绪响应保持同一个判断字段。让前端在两种
            # 形态下都能读同一个键，比「有 ready 就是就绪」少一层歧义。
            "ready": False,
        }
        if failure.ui_hint is not None:
            response["ui_hint"] = failure.ui_hint
        if failure.skippable:
            response["skippable"] = True
        if failure.phase is not None:
            response["phase"] = failure.phase
        if failure.missing:
            response["missing"] = failure.missing
        return response


def _positive(value: Any) -> bool:
    """值是正数。None、空串、0 与负数都算未填。"""
    if value is None:
        return False
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _covers(record: AssetRecord, chapter_number: int) -> bool:
    """近纲覆盖了这一章。区间空值按无界处理。"""
    start = record.payload.get("covers_from")
    end = record.payload.get("covers_to")
    if start is not None and chapter_number < int(start):
        return False
    if end is not None and chapter_number > int(end):
        return False
    return True
