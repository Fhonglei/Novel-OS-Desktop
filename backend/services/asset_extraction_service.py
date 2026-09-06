"""从已确认章节正文提取设定提案。

## 这一层做什么

把「章节正文」喂给设定整理 Agent（规格 5.2 已有的 `SettingStructurerAgent`，
`setting_structuring` 槽位），把它抽出的每一条存成 **candidate** 提案。
用户在 Canon 确认里逐条拍板之后，才由 State Manager 写入 Canon
（最高原则 11、12、13）。

复用 5.2 的链路而不是新造 Agent：变的只是源文本从「用户敲的自然语言」
换成「某一章的正文」，抽取契约（`SettingProposal`）完全一样。

## 两个入口，一份实现

`extract()`（某一章的已确认正文）与 `extract_from_text()`（任意一段文本，
供批量导入设定文档用）共用同一份落库逻辑。差别只有两处：源文本从哪来，
以及写进变更历史的那句话。别再为新的源头复制一份——分叉的后果是其中
一条路悄悄绕开 Canon 闸门，而那种缺陷要等几十章后才显形。

## 和规格 5.4 不是一件事

5.4 是「用户确认章节后 Memory Agent **自动**提取」的提交后闭环，产出 MemoryPatch，
已经由 `services/postcommit_service.py` 实现。这一层是用户在设定页主动点一次、
产出 bible 资产提案。源头都是正文，触发方式和产物都不同，别当成重复实现而去合并。

Agent 本身不碰数据库（`agents/` 目录由 `test_architecture_guards.py` 静态强制），
读章节、落提案都在这一层做。

## 为什么读 `content` 而不是 `draft_content`

`chapters` 表两列分开存正是因为草稿不是事实（最高原则 13）。规格里凡是从正文
反向提取的地方都卡在「确认后」这道门（5.4 的措辞是「用户**确认章节后**，
Memory Agent 自动提取」），这一层没有理由更松。从未确认的草稿里提取设定，
等于让还可能被推翻的文字反向流向设定库——即便落的是 candidate，用户在确认界面
看到的也会是「基于一段已经改掉的正文」得出的提案。

章节还没确认时不静默返回空结果，而是明确说「这一章还没确认，所以没有正文可提取」
并给出下一步。静默返回空会让用户以为「正文里没有可提取的设定」。

## 部分成功是正常结果

`SettingProposalItem.payload` 在提案阶段刻意不校验（见 `schemas/chat.py`），
而落库入口 `BibleService.create_asset()` 要校验。所以一次提取里必然可能有条目
存不下去。逐条 try，两组都返回——理由见 `schemas/extraction.py` 的模块注释。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from database.repositories import ChapterRepository
from schemas.bible import AssetStatus, AssetType, AssetView
from schemas.extraction import ExtractionResult, ExtractionSkip
from services.bible_service import BibleService, BibleServiceError


@dataclass(frozen=True)
class TextExtraction:
    """一次文本抽取的产物。

    不用 `ExtractionResult`：那个 DTO 有 `chapter_id` / `chapter_number` 两个
    必填字段，而这一层的源文本可能来自一份 markdown 文件的某一块，没有章节
    可填。给它们塞占位值会让「这条设定出自第 0 章」出现在变更历史里。

    是 dataclass 而不是 Pydantic 模型：它不过 HTTP 边界，各调用方会把它包成
    自己的响应 DTO（`ExtractionResult` / `SettingImportChunkResult`）。
    """

    created: list[AssetView] = field(default_factory=list)
    skipped: list[ExtractionSkip] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)


class ExtractionError(RuntimeError):
    """提取无法进行。面向用户的信息必须是中文（规格 23.1）。"""


class ChapterNotConfirmedError(ExtractionError):
    """章节还没有已确认正文。与「章节不存在」分开，因为下一步动作不同。"""


class StructurerOutputError(ExtractionError):
    """Agent 没给出可用的结构化输出。

    与「章节有问题」分开：这一条用户改不了参数，只能重试或换模型，
    所以在 HTTP 层要映射成 502 而不是 4xx——责任在上游，不在这次请求。
    """


class AssetExtractionService:
    """节点侧服务：读章节、调 Agent、落 candidate 提案。"""

    def __init__(
        self,
        chapters: ChapterRepository,
        bible: BibleService,
        structurer_runner: Any,
    ) -> None:
        """`structurer_runner` 是 `ChatAgentFactory.run_structurer` 那样的可调用体。

        注入而不是自己构造：模型解析要到实际调用时才做（惰性 composition root
        的既有做法，见 `chat_agent_factory.py`），而且测试要能换成假件。
        """
        self._chapters = chapters
        self._bible = bible
        self._run_structurer = structurer_runner

    def extract(
        self,
        *,
        project_id: str,
        chapter_id: str,
        target_asset_type: AssetType | None = None,
    ) -> ExtractionResult:
        """从一章的已确认正文提取设定提案。"""
        prose, chapter_number = self._read_confirmed_prose(project_id, chapter_id)

        outcome = self.extract_from_text(
            project_id=project_id,
            source_text=prose,
            source_label=f"第 {chapter_number} 章正文",
            target_asset_type=target_asset_type,
        )

        return ExtractionResult(
            chapter_id=chapter_id,
            chapter_number=chapter_number,
            created=outcome.created,
            skipped=outcome.skipped,
            open_questions=outcome.open_questions,
            message=self._summarize(chapter_number, outcome.created, outcome.skipped),
        )

    def extract_from_text(
        self,
        *,
        project_id: str,
        source_text: str,
        source_label: str,
        target_asset_type: AssetType | None = None,
    ) -> TextExtraction:
        """从任意一段文本提取设定提案。**这是这条链路的唯一实现。**

        ## 为什么把它抽成公开方法

        批量导入设定文档（`services/setting_import_service.py`）需要的正是
        这件事，只是源文本来自一份 markdown 文件的某一块，而不是某一章正文。
        另写一份会立刻产生两处需要同步的落库逻辑：`target_asset_type` 过滤、
        逐条 try、reason 拼装、candidate 强制。这个仓库反复记着
        「两份实现迟早分叉」，而这里分叉的后果是其中一条路悄悄绕开
        Canon 闸门。

        Args:
            source_label: 这段文本是什么，会写进资产的变更历史
                （「从第 3 章正文提取」/「从《02_文明档案》第 5 块「01 人类」提取」）。
                几十章后回看，没有这一句就只剩一个孤立结论。

        Raises:
            StructurerOutputError: Agent 没给出可用输出。调用方决定这是
                整次失败（单章提取）还是这一块失败（批量导入）。
        """
        envelope = self._run_structurer(
            source_text=source_text,
            target_asset_type=target_asset_type.value if target_asset_type else "",
            context_packet="",
        )
        proposal = getattr(envelope, "output", None)
        if proposal is None:
            # error_detail 已经是中文的可归因详情，且经过 provider 层的
            # `_redact_error_detail()` 脱敏（规格 19.1），可以直接给用户看。
            detail = getattr(envelope, "error_detail", None) or "未知原因"
            raise StructurerOutputError(
                f"设定整理没有返回可用结果：{detail} "
                "这通常是模型输出不符合结构要求，重试一次多半就好；"
                "连续失败请在模型中心确认「设定整理」槽位绑定的模型"
                "是否支持结构化输出。"
            )

        created, skipped = self._persist(
            project_id=project_id,
            source_label=source_label,
            items=list(proposal.items),
            target_asset_type=target_asset_type,
        )
        return TextExtraction(
            created=created,
            skipped=skipped,
            open_questions=list(proposal.open_questions),
        )

    def _read_confirmed_prose(self, project_id: str, chapter_id: str) -> tuple[str, int]:
        """取已确认正文。返回 (正文, 章节号)。"""
        # get_active：回收站里的章节当作不存在。理由见该方法的注释。
        row = self._chapters.get_active(chapter_id)
        if row is None:
            raise ExtractionError(
                f"章节 {chapter_id} 不存在，或已被删除到回收站。"
                "被删章节不能用来提取设定；确实需要的话，先在回收站里恢复它。"
            )
        if row["project_id"] != project_id:
            # 跨项目引用一定是调用方拼错了 id。放过去会把 A 书的正文
            # 抽成 B 书的设定，而那种污染事后极难分辨。
            raise ExtractionError(
                "这一章不属于当前项目。设定属于某一部小说，不能跨项目提取。"
            )

        prose = (row["content"] or "").strip()
        if prose == "":
            raise ChapterNotConfirmedError(
                f"第 {row['chapter_number']} 章还没有已确认的正文，所以没有可提取的内容。"
                "提取只读已确认正文，不读草稿——草稿还可能被推翻，"
                "拿它反推设定会让设定库跟着一段已经改掉的文字走"
                "（最高原则 13）。请先确认这一章，再回来提取。"
            )
        return prose, int(row["chapter_number"])

    def _persist(
        self,
        *,
        project_id: str,
        source_label: str,
        items: list[Any],
        target_asset_type: AssetType | None,
    ) -> tuple[list[AssetView], list[ExtractionSkip]]:
        """逐条落成 candidate。单条失败不影响其余条目。"""
        created: list[AssetView] = []
        skipped: list[ExtractionSkip] = []

        for item in items:
            if target_asset_type is not None and item.asset_type is not target_asset_type:
                # 限定了类型时，Agent 仍可能抽出别的类型。丢掉它们不算错误，
                # 但要让用户知道「正文里还有别的东西，只是这次没要」。
                skipped.append(ExtractionSkip(
                    asset_type=item.asset_type,
                    name=item.name,
                    reason=f"这次只提取{target_asset_type.value}，这一条不是。"
                           "不限定类型再提取一次就能拿到它。",
                    payload=dict(item.payload),
                ))
                continue
            try:
                created.append(self._bible.create_asset(
                    project_id=project_id,
                    asset_type=item.asset_type,
                    name=item.name,
                    payload=dict(item.payload),
                    summary=item.summary,
                    # 永远是 candidate，即使提案项自称 plan。Agent 抽出来的东西
                    # 不是事实，要经用户确认（最高原则 12、17）；想落 plan，
                    # 用户在待确认列表里接受提案时选 plan 就是。
                    status=AssetStatus.CANDIDATE,
                    tags=list(item.tags),
                    proposed_by_agent="setting_structurer",
                    reason=self._reason_for(source_label, item),
                ))
            except BibleServiceError as exc:
                # payload 抽得不全是常态而非异常，见模块注释。原样带上
                # 抽出的字段，用户可以照着去手动表单补录。
                skipped.append(ExtractionSkip(
                    asset_type=item.asset_type,
                    name=item.name,
                    reason=str(exc),
                    payload=dict(item.payload),
                ))

        return created, skipped

    @staticmethod
    def _reason_for(source_label: str, item: Any) -> str:
        """写进变更历史的原因。

        原文片段与旁注都拼进 reason，而不是塞进 payload：payload 有 `extra="forbid"`
        的契约，多一个键就是 422；而变更历史正是「这条设定当初凭什么来的」该待的
        地方——几十章后回看，没有原文片段就只剩一个孤立结论。
        """
        parts = [f"从{source_label}提取。"]
        evidence = (getattr(item, "evidence", None) or "").strip()
        if evidence != "":
            # 截断：变更历史是给人读的，整段正文糊进去反而看不清。
            excerpt = evidence if len(evidence) <= 120 else evidence[:120] + "…"
            parts.append(f"原文依据：{excerpt}")
        note = (getattr(item, "note", None) or "").strip()
        if note != "":
            parts.append(f"抽取旁注：{note}")
        return " ".join(parts)

    @staticmethod
    def _summarize(
        chapter_number: int,
        created: list[AssetView],
        skipped: list[ExtractionSkip],
    ) -> str:
        """给用户看的一句话。

        「等你确认」必须出现：提取出来的是提案，不是已生效的设定。少了这半句，
        用户会以为设定库已经更新，接着按它去写后续章节（最高原则 17 要防的正是这个）。
        """
        if not created and not skipped:
            return (
                f"第 {chapter_number} 章正文里没有抽出可结构化的设定。"
                "这不代表正文有问题——叙事段落本来就可能不含新的人物、地点或规则。"
            )
        parts = []
        if created:
            parts.append(f"抽出 {len(created)} 条设定提案，都存成了待确认，等你逐条拍板")
        if skipped:
            parts.append(f"另有 {len(skipped)} 条没能存下（下面列了原因与已抽到的字段）")
        return f"第 {chapter_number} 章：" + "；".join(parts) + "。"
