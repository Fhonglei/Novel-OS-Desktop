"""导入旧稿：预览分章结果，确认后写成草稿章节（规格 5.3、29.1 第 2 步 c）。

## 两步，且无状态

1. 预览：上传文件 → 解码 → 分章 → 返回每章标题、字数、开头几行、疑似问题。
   **不写库。**
2. 写入：再传一次同一个文件，外加预览时拿到的 `fingerprint` 与用户的选择
   （追加到哪一卷、哪几段不要）。服务端重新分一遍，指纹对不上就拒绝——
   防的是「预览的是 A 文件，确认时传成了改过的 A'」这种静默错位。

不建会话表：预览不落任何东西，所以没有「预览了没导入」的残留要清理，也就
不需要为此加表（加表要在迁移守卫与归档表集合两处表态）。

## 导入后是什么状态

一律是草稿（`drafting`），不是 Canon——理由写在 `StateManager.import_chapter_drafts`。
本模块不写 SQL，写入只调那一个方法（最高原则 11）。

## 不调用任何模型

分章是确定性任务（规格 7.5）。导入完成后只**告诉**用户可以再用「导入设定
文档」去抽角色设定，不替他触发——那一步按块计费，要他自己决定。
"""

from __future__ import annotations

import logging
from pathlib import PurePath
from typing import Any

from database.repositories import ChapterRepository, ProjectRepository
from database.state_manager import (
    CanonWriteError,
    ImportedChapterInput,
    ImportedVolumeInput,
    StateManager,
)
from schemas.manuscript_import import (
    ManuscriptAppendTarget,
    ManuscriptChapterPreview,
    ManuscriptImportPreview,
    ManuscriptImportResult,
    ManuscriptIssueView,
    ManuscriptVolumePreview,
)
from services.manuscript_splitter import (
    ManuscriptFormatError,
    SplitIssue,
    SplitResult,
    decode_manuscript,
    excerpt,
    fingerprint,
    kind_label,
    split_manuscript,
)

logger = logging.getLogger("novel_os.services.manuscript_import")

SUPPORTED_EXTENSIONS = ("txt", "text", "md", "markdown")

#: 新建卷时，第一个卷标题之前的章节归到这个卷名下。
DEFAULT_LEADING_VOLUME_TITLE = "导入的旧稿"


class ManuscriptImportError(RuntimeError):
    """业务规则拒绝。信息面向用户，中文（规格 23.1）。"""


class ManuscriptImportNotFoundError(ManuscriptImportError):
    pass


class ManuscriptImportConflictError(ManuscriptImportError):
    """预览已过期或写入规则不允许（映射 409）。"""


class ManuscriptImportService:
    def __init__(self, db: Any) -> None:
        self._state = StateManager(db)
        self._projects = ProjectRepository(db)
        self._chapters = ChapterRepository(db)

    # ------------------------------------------------------------------
    # 预览
    # ------------------------------------------------------------------

    def preview(self, project_id: str, *, filename: str, raw: bytes) -> ManuscriptImportPreview:
        self._require_project(project_id)
        split, encoding, notes = self._split(filename, raw)

        chapters = [
            ManuscriptChapterPreview(
                index=segment.index,
                kind=segment.kind,
                kind_label=kind_label(segment.kind),
                heading=segment.heading,
                title=segment.title,
                detected_number=segment.detected_number,
                volume_index=segment.volume_index,
                line=segment.line,
                word_count=segment.word_count,
                excerpt=excerpt(segment.body),
                default_included=segment.default_included,
                issues=[_issue_view(item) for item in segment.issues],
            )
            for segment in split.chapters
        ]
        volumes = [
            ManuscriptVolumePreview(
                index=volume.index,
                heading=volume.heading,
                title=volume.title,
                detected_number=volume.number,
                line=volume.line,
            )
            for volume in split.volumes
        ]
        included = [c for c in chapters if c.default_included]
        warnings = sum(
            1 for c in chapters for item in c.issues if item.severity == "warning"
        ) + sum(1 for item in split.issues if item.severity == "warning")
        start = self._chapters.get_next_chapter_number(project_id)

        message = (
            f"切出 {len(chapters)} 段"
            + (f"、{len(volumes)} 个卷标题" if volumes else "")
            + f"，默认导入其中 {len(included)} 段，将编为第 {start} 章起。"
            + (f"有 {warnings} 处疑似问题，建议先看一眼再确认。" if warnings else "")
            + "这一步还没有写入任何东西。"
        )
        return ManuscriptImportPreview(
            project_id=project_id,
            filename=filename,
            encoding=encoding,
            heading_style=split.heading_style,
            fingerprint=fingerprint(split),
            total_words=sum(c.word_count for c in chapters),
            chapters=chapters,
            volumes=volumes,
            issues=[_issue_view(item) for item in split.issues],
            notes=notes,
            append_targets=self._append_targets(project_id),
            start_chapter_number=start,
            message=message,
        )

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------

    def commit(
        self,
        project_id: str,
        *,
        filename: str,
        raw: bytes,
        expected_fingerprint: str,
        volume_id: str | None,
        new_volume_title: str | None,
        excluded: list[int],
    ) -> ManuscriptImportResult:
        """确认写入。

        Args:
            volume_id: 追加到这个已有卷的卷末。给了它，原文里的卷标题一律忽略，
                所有章都进这一卷。
            new_volume_title: 不给 `volume_id` 时新建卷。原文有卷标题就按卷标题
                分卷，第一个卷标题之前的章归到以此为名的卷；没有卷标题就只建
                这一卷。
            excluded: 不要导入的段（预览里的 `index`）。
        """
        self._require_project(project_id)
        split, _encoding, _notes = self._split(filename, raw)
        if fingerprint(split) != expected_fingerprint:
            raise ManuscriptImportConflictError(
                "文件内容与预览时不一致（可能在预览之后改过文件，或选了另一个文件）。"
                "为避免导入的章节与你看到的预览对不上，本次没有写入。请重新预览后再确认。"
            )

        known = {segment.index for segment in split.chapters}
        unknown = sorted(set(excluded) - known)
        if unknown:
            raise ManuscriptImportError(
                f"要排除的段号 {unknown} 不在预览结果里。请重新预览后再确认。"
            )
        skip = set(excluded)
        picked = [segment for segment in split.chapters if segment.index not in skip]
        if not picked:
            raise ManuscriptImportError("所有段都被排除了，没有要导入的章节。")

        groups = self._group(split, picked, volume_id=volume_id, new_volume_title=new_volume_title)
        try:
            written = self._state.import_chapter_drafts(project_id, groups)
        except CanonWriteError as exc:
            raise ManuscriptImportConflictError(str(exc)) from exc

        count = len(written.chapter_ids)
        where = (
            "追加到所选卷的卷末" if volume_id is not None
            else f"新建了 {len(written.created_volume_ids)} 卷"
        )
        message = (
            f"已导入 {count} 章（第 {written.first_chapter_number}–"
            f"{written.last_chapter_number} 章），{where}。"
            "这些章现在都是草稿，还不是正式正文（Canon）。"
        )
        if written.empty_count:
            message += f"其中 {written.empty_count} 章只有标题，建成了空章节。"

        return ManuscriptImportResult(
            project_id=project_id,
            created_volume_ids=written.created_volume_ids,
            target_volume_id=volume_id,
            chapter_ids=written.chapter_ids,
            chapter_count=count,
            first_chapter_number=written.first_chapter_number,
            last_chapter_number=written.last_chapter_number,
            drafted_count=written.drafted_count,
            empty_count=written.empty_count,
            chapter_status="drafting",
            message=message,
            next_steps=NEXT_STEPS,
        )

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _split(self, filename: str, raw: bytes) -> tuple[SplitResult, str, list[str]]:
        extension = PurePath(filename or "").suffix.lower().lstrip(".")
        if extension not in SUPPORTED_EXTENSIONS:
            raise ManuscriptImportError(
                f"暂不支持 .{extension or '（无扩展名）'} 文件。当前可导入 .txt 与 .md。"
                "Word 文档请先另存为 TXT（UTF-8）。"
            )
        try:
            decoded = decode_manuscript(raw)
            split = split_manuscript(
                decoded.text, markdown=True if extension in ("md", "markdown") else None
            )
        except ManuscriptFormatError as exc:
            raise ManuscriptImportError(str(exc)) from exc
        return split, decoded.encoding, decoded.notes

    def _group(
        self,
        split: SplitResult,
        picked: list[Any],
        *,
        volume_id: str | None,
        new_volume_title: str | None,
    ) -> list[ImportedVolumeInput]:
        def as_input(segment: Any) -> ImportedChapterInput:
            return ImportedChapterInput(title=segment.title, body=segment.body)

        if volume_id is not None:
            if self._projects.get_volume(volume_id) is None:
                raise ManuscriptImportNotFoundError(f"卷 {volume_id} 不存在。")
            return [ImportedVolumeInput(volume_id=volume_id, chapters=[as_input(s) for s in picked])]

        leading_title = (new_volume_title or "").strip() or DEFAULT_LEADING_VOLUME_TITLE
        buckets: dict[int | None, list[ImportedChapterInput]] = {}
        for segment in picked:
            buckets.setdefault(segment.volume_index, []).append(as_input(segment))

        groups: list[ImportedVolumeInput] = []
        if None in buckets:
            groups.append(ImportedVolumeInput(title=leading_title, chapters=buckets[None]))
        for volume in split.volumes:
            chapters = buckets.get(volume.index)
            if chapters:  # 章全被排除的卷不建：一个空卷不是用户想要的
                groups.append(ImportedVolumeInput(title=volume.title, chapters=chapters))
        return groups

    def _append_targets(self, project_id: str) -> list[ManuscriptAppendTarget]:
        volumes = self._projects.list_volumes(project_id)
        counts = self._chapters.count_by_volume_including_recycled(project_id)
        targets: list[ManuscriptAppendTarget] = []
        for position, volume in enumerate(volumes):
            blocker = next(
                (later for later in volumes[position + 1:] if counts.get(later["volume_id"], 0)),
                None,
            )
            targets.append(
                ManuscriptAppendTarget(
                    volume_id=volume["volume_id"],
                    volume_number=volume["volume_number"],
                    title=volume["title"],
                    chapter_count=int(volume.get("chapter_count") or 0),
                    allowed=blocker is None,
                    reason=None if blocker is None else (
                        f"后面的第 {blocker['volume_number']} 卷已经有章节。"
                        "章节号全书连续，只能追加到最后一卷。"
                    ),
                )
            )
        return targets

    def _require_project(self, project_id: str) -> None:
        if self._projects.get(project_id) is None:
            raise ManuscriptImportNotFoundError(f"项目 {project_id} 不存在。")


#: 导入完成后的下一步。写死在后端，前端照抄：「导入的章是什么状态」必须
#: 只有一份说法，不能前端一句、后端一句。
NEXT_STEPS: list[str] = [
    "在卷章树里逐章打开检查：切分位置、标题、有没有乱码。草稿可以直接改。",
    "这些章还不是 Canon：续写新章节时，AI 读不到它们的内容，全文检索也搜不到。"
    "目前的提交流程要经过章节生成工作流，还没有「把已写好的草稿直接确认为正式正文」的入口，"
    "所以导入的旧章暂时停在草稿状态。",
    "想从旧稿里抽出角色、地点、伏笔等设定，可以到「设定」→「导入设定文档」把同一份文件"
    "再导入一次。那一步会调用模型、按块计费，抽出的设定都是待确认提案。",
]


def _issue_view(issue: SplitIssue) -> ManuscriptIssueView:
    return ManuscriptIssueView(code=issue.code, severity=issue.severity, message=issue.message)
