"""完整审校轮的落库适配，不修改正文、设定或用户对意见的处理决定。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from database.state_manager import StateManager
from schemas.writing import Finding


_CHECKER_OWNERS = {
    "fact_validator": ("continuity_checker", "事实规则检查"),
    "pacing_threshold_checker": ("pacing_controller", "节奏规则检查"),
    "foreshadow_threshold_checker": ("foreshadow_tracker", "伏笔规则检查"),
}
_LIFECYCLE_FIELDS = {"resolved", "created_at", "superseded_at", "superseded_reason"}


def _stable_id(prefix: str, value: dict[str, Any]) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


class WorkflowFindingWriter:
    def __init__(self, state_manager: StateManager) -> None:
        self._state_manager = state_manager

    def record_review(
        self,
        *,
        project_id: str,
        chapter_id: str | None,
        job_id: str,
        review_batch_id: str,
        selected_candidate_id: str | None,
        prose_draft: str,
        revision_round: int,
        review_round: int,
        findings: list[dict[str, Any]],
        checked_sources: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        draft_hash = hashlib.sha256(prose_draft.encode("utf-8")).hexdigest()
        review_id = _stable_id("review", {
            "job_id": job_id,
            "chapter_id": chapter_id,
            "review_batch_id": review_batch_id,
            "selected_candidate_id": selected_candidate_id,
            "draft_hash": draft_hash,
            "revision_round": revision_round,
            "review_round": review_round,
        })
        records: list[dict[str, Any]] = []
        for raw in findings:
            content = {key: raw[key] for key in Finding.model_fields if key in raw}
            content["revision_round"] = revision_round
            checker = raw.get("source_checker")
            source = content.get("source_agent")
            label = None
            if source in _CHECKER_OWNERS:
                checker = source
                owner, label = _CHECKER_OWNERS[source]
                content["source_agent"] = owner
            elif checker not in _CHECKER_OWNERS or _CHECKER_OWNERS[checker][0] != source:
                checker = None
            else:
                label = _CHECKER_OWNERS[checker][1]
                if content.get("description", "").startswith(f"{label}："):
                    content["description"] = content["description"][len(label) + 1:]
            normalized = Finding.model_validate(content).model_dump(mode="json")
            if label is not None:
                # evidence 是正文定位片段，原样保留；说明中的来源避免被误读为模型判断。
                normalized["description"] = f"{label}：{normalized['description']}"
            record = {
                key: value for key, value in raw.items()
                if key not in Finding.model_fields and key not in _LIFECYCLE_FIELDS
                and key != "source_checker"
            }
            record.update(normalized)
            record.update({
                "finding_id": _stable_id("finding", {
                    "review_id": review_id,
                    "source_checker": checker,
                    "finding": normalized,
                }),
                "job_id": job_id,
                "chapter_id": chapter_id,
                "review_id": review_id,
                "review_batch_id": review_batch_id,
                "source_candidate_id": selected_candidate_id,
                "source_draft_hash": draft_hash,
            })
            if checker is not None:
                record["source_checker"] = checker
            records.append(record)

        self._state_manager.record_review_findings(
            project_id=project_id,
            chapter_id=chapter_id,
            job_id=job_id,
            review_id=review_id,
            findings=records,
            review_provenance={
                "review_batch_id": review_batch_id,
                "source_candidate_id": selected_candidate_id,
                "source_draft_hash": draft_hash,
                "revision_round": revision_round,
                "checked_sources": sorted(set(checked_sources or [])),
            },
        )
        # 用户处理结果由读取端实时合并，不能把 resolved 等状态冻结进检查点。
        return records
