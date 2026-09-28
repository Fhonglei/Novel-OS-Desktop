"""审校版本范围的只读投影；不把历史成功或已有意见当作当前稿的通过证明。"""

from __future__ import annotations

from typing import Any


def select_review_rounds(
    rounds: list[dict[str, Any]],
    *,
    revision_round: int | None = None,
    source_candidate_id: str | None = None,
    source_draft_hash: str | None = None,
    unrecorded_version: bool = False,
) -> list[dict[str, Any]]:
    return [row for row in rounds if (
        (revision_round is None or row.get("revision_round") == revision_round)
        and (source_candidate_id is None or (row.get("source_candidate_id") or "") == source_candidate_id)
        and (source_draft_hash is None or row.get("source_draft_hash") == source_draft_hash)
        and (not unrecorded_version or not row.get("source_draft_hash"))
    )]


def completed_sources_by_version(
    rounds: list[dict[str, Any]], findings: list[dict[str, Any]],
) -> list[set[str]]:
    """同稿成功来源可以合并；同时选中多个稿件时，每稿都要独立满足检查。"""
    versions: dict[tuple[str, ...], set[str]] = {}
    for row in rounds:
        draft_hash = row.get("source_draft_hash")
        if not draft_hash:
            # 旧轮缺来源，保留未知，不能用整章的 Agent 历史代替。
            versions.setdefault(("unknown", row["review_id"]), set())
            continue
        key = ("version", row.get("source_candidate_id") or "", draft_hash)
        versions.setdefault(key, set()).update(row.get("checked_sources") or [])
    for row in findings:
        if not row.get("source_draft_hash"):
            # 意见只能证明曾有结果，不能证明该稿的其他类别也完成了检查。
            versions.setdefault(("unknown-job", row["job_id"]), set())
    return list(versions.values())
