"""草稿 TruthEvent 的持久化与字段级事实校验。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from database.repositories import FactRepository
from schemas.facts import TruthEvent, TruthEventType
from schemas.writing import Finding, FindingCategory, FindingKind, FindingSeverity


class FactValidationService:
    """节点侧服务；Agent 只输出事件，永不访问本服务的数据库依赖。"""

    def __init__(self, repository: FactRepository) -> None:
        self._repository = repository
        self._last_conflicts: list[dict[str, Any]] = []
        self._last_skips: list[dict[str, Any]] = []

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _event_id(project_id: str, event: TruthEvent, index: int) -> str:
        """重试稳定键：含章节、序号、主体、谓词、值、时间点与正文 span。"""
        payload = {
            "project_id": project_id, "chapter_id": event.chapter_id, "index": index,
            "event_type": event.event_type.value, "subject_id": event.subject_id,
            "object_id": event.object_id, "predicate": event.predicate,
            "value_before": event.value_before, "value_after": event.value_after,
            "timeline_position": event.timeline_position,
            "source_span": [event.source_span.start, event.source_span.end],
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def get_last_conflicts(self) -> list[dict[str, Any]]:
        return list(self._last_conflicts)

    def get_last_skips(self) -> list[dict[str, Any]]:
        return list(self._last_skips)

    def _resolve_references(self, project_id: str, events: list[TruthEvent]) -> list[TruthEvent]:
        """把模型写的主语/宾语换成设定库的 asset_id；主语对不上的事件丢弃并留痕。

        `truth_events.subject_id` 外键指向 `bible_assets`，`object_id` 可空。模型
        读到的设定是名字（「沈砚」），写回来的自然也是名字；它也会提到库里根本
        没有的人和物（「交货人」「铜印」）。原先原样写库，第一条就外键失败，
        异常冒到工作流顶层，已写好的正文随任务一起丢掉——2026-09-29 真实整章
        实测死在这里。桩造的是合法 id，所以测试一直绿。

        主语对不上只能丢：外键必填，没有可挂的实体。宾语对不上置空：它本来就可选。
        丢掉的写进 `fact_validation_skips`，不静默。
        """
        ids, by_name = self._repository.asset_refs(project_id)

        def resolve(ref: str | None) -> str | None:
            if ref is None:
                return None
            if ref in ids:
                return ref
            return by_name.get(ref.strip())

        usable: list[TruthEvent] = []
        for event in events:
            subject = resolve(event.subject_id)
            if subject is None:
                self._last_skips.append({
                    "conflict_type": "unresolved_subject",
                    "reason": f"事件主语「{event.subject_id}」不是设定库里的实体（或有重名），"
                              "这条候选事实没有写入。",
                    "new_event_id": None, "existing_assertion_id": None,
                })
                continue
            usable.append(event.model_copy(update={
                "subject_id": subject, "object_id": resolve(event.object_id),
            }))
        return usable

    def _skip(self, conflict_type: str, reason: str, event_id: str, assertion_id: str | None) -> None:
        self._last_skips.append({
            "conflict_type": conflict_type, "reason": reason,
            "new_event_id": event_id, "existing_assertion_id": assertion_id,
        })

    def persist_and_check(self, *, project_id: str, chapter_id: str, chapter_number: int,
                          prose_draft: str, events: list[TruthEvent],
                          foreshadow_plan: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self._last_conflicts = []
        self._last_skips = []
        now = self._now()
        rows: list[dict[str, Any]] = []
        causes: list[tuple[str, str]] = []
        events = self._resolve_references(project_id, events)
        for index, event in enumerate(events):
            event.validate_against(prose_draft)
            if event.chapter_id != chapter_id:
                raise ValueError("TruthEvent 的 chapter_id 必须与当前草稿章节一致。")
            event_id = self._event_id(project_id, event, index)
            rows.append(event.as_row(event_id, project_id, now))
            causes.extend((event_id, cause_id) for cause_id in event.caused_by)
        known = self._repository.existing_event_ids([cause for _, cause in causes])
        known |= {row["event_id"] for row in rows}
        causes = [(event_id, cause) for event_id, cause in causes if cause in known]
        self._repository.insert_candidate_events(events=rows, causes=causes)
        assertions = self._repository.list_effective_assertions(project_id, chapter_number)
        findings: list[dict[str, Any]] = []
        for row, event in zip(rows, events, strict=True):
            findings.extend(self._detect_event(project_id=project_id, chapter_id=chapter_id,
                event_id=row["event_id"], event=event, assertions=assertions,
                foreshadow_plan=foreshadow_plan or {}, now=now))
        return rows, findings

    def _detect_event(self, *, project_id: str, chapter_id: str, event_id: str,
                      event: TruthEvent, assertions: list[dict[str, Any]],
                      foreshadow_plan: dict[str, Any], now: str) -> list[dict[str, Any]]:
        matches = [item for item in assertions if item["entity_id"] == event.subject_id]
        by_attribute = {item["attribute"]: item for item in matches}
        found: list[tuple[str, str, str, str | None]] = []
        lower_predicate = event.predicate.lower()
        after = (event.value_after or "").lower()

        def assertion(attribute: str) -> dict[str, Any] | None:
            return by_attribute.get(attribute)

        alive = assertion("是否存活")
        if alive and alive["value"] in {"死亡", "dead"} and event.event_type is not TruthEventType.DEATH and after in {"存活", "alive", "复活", "revived"}:
            found.append(("dead_revived", "blocker", "已死亡角色未经明确复活因果链重新处于存活状态。", alive["assertion_id"]))
        item_state = assertion("持有状态")
        if event.event_type is TruthEventType.ITEM_GAINED and item_state and item_state["value"] in {"已失去", "lost"} and "找回" not in lower_predicate:
            found.append(("item_lost_but_used", "blocker", "物品已失去，却被直接再次使用或持有。", item_state["assertion_id"]))

        location = assertion("所在位置")
        location_time = assertion("位置时间点") or assertion("时间点")
        if event.event_type is TruthEventType.LOCATION_MOVE and location and event.value_after:
            if event.timeline_position is None:
                self._skip("character_in_two_places", "事件缺少 timeline_position，无法判定是否同一时间点。", event_id, location["assertion_id"])
            elif location_time is None:
                self._skip("character_in_two_places", "位置断言缺少可比较时间信息，已显式跳过。", event_id, location["assertion_id"])
            else:
                try:
                    assertion_time = int(location_time["value"])
                except (TypeError, ValueError):
                    self._skip("character_in_two_places", "位置断言时间值不是数字，已显式跳过。", event_id, location["assertion_id"])
                else:
                    if event.timeline_position == assertion_time and location["value"] != event.value_after:
                        found.append(("character_in_two_places", "blocker", "角色在同一时间点同时指向两处位置。", location["assertion_id"]))

        knowledge = assertion("知识状态")
        if event.event_type is TruthEventType.INFO_LEARNED and knowledge and knowledge["value"] in {"未知", "forbidden"} and not event.caused_by:
            found.append(("knows_forbidden_info", "blocker", "角色知晓了尚无来源支撑的信息。", knowledge["assertion_id"]))
        power = assertion("能力等级")
        if event.event_type is TruthEventType.STATE_CHANGE and power and event.value_after and event.value_after.isdigit() and power["value"].isdigit() and int(event.value_after) < int(power["value"]) and not event.caused_by:
            found.append(("power_regression", "major", "能力等级倒退但没有解释性因果来源。", power["assertion_id"]))
        if event.event_type is TruthEventType.RELATION_CHANGE and not event.caused_by:
            found.append(("relation_without_cause", "major", "关系变化没有上游因果事件。", None))
        oath = assertion("誓约") or assertion("红线")
        if event.event_type.value in {"oath", "betrayal"} and oath and event.value_after and oath["value"] != event.value_after:
            found.append(("oath_or_redline_violated", "blocker", "誓约或红线被当前事件违反。", oath["assertion_id"]))
        timeline = assertion("时间线位置")
        if timeline and event.timeline_position is not None:
            try:
                baseline = int(timeline["value"])
            except (TypeError, ValueError):
                self._skip("timeline_contradiction", "时间线断言值不是数字，已显式跳过。", event_id, timeline["assertion_id"])
            else:
                if event.timeline_position < baseline:
                    found.append(("timeline_contradiction", "major", "事件时间线位置早于已生效事实。", timeline["assertion_id"]))
        paid = assertion("伏笔状态")
        pending = set(foreshadow_plan.get("plant", [])) | set(foreshadow_plan.get("payoff", []))
        if paid and paid["value"] in {"已回收", "paid"} and event.predicate in pending:
            found.append(("foreshadow_already_paid", "minor", "已回收伏笔仍被当作未回收处理。", paid["assertion_id"]))

        results: list[dict[str, Any]] = []
        for conflict_type, severity, description, assertion_id in found:
            previous = self._repository.find_conflict(project_id=project_id, chapter_id=chapter_id,
                conflict_type=conflict_type, new_event_id=event_id, existing_assertion_id=assertion_id)
            if previous and previous["resolution"] == "intentional":
                continue
            if previous is None:
                conflict_id = uuid4().hex
                self._repository.create_conflict({"conflict_id": conflict_id, "project_id": project_id,
                    "chapter_id": chapter_id, "conflict_type": conflict_type, "severity": severity,
                    "description": description, "new_event_id": event_id,
                    "existing_assertion_id": assertion_id, "created_at": now})
            else:
                conflict_id = previous["conflict_id"]
            self._last_conflicts.append({"conflict_id": conflict_id, "conflict_type": conflict_type,
                "new_event_id": event_id, "existing_assertion_id": assertion_id,
                "severity": severity, "description": description})
            results.append(Finding(source_agent="fact_validator", category=FindingCategory.FACT,
                severity=FindingSeverity(severity), finding_kind=FindingKind.DEFECT,
                span_start=event.source_span.start, span_end=event.source_span.end,
                description=description, evidence=f"TruthEvent={event_id}; assertion={assertion_id or '无'}",
                suggestion="补充因果来源或将正文改为与已确认事实一致。", auto_fixable=False).model_dump(mode="json"))
        return results

    def mark_intentional(self, conflict_id: str, reason: str) -> None:
        self._repository.mark_conflict_intentional(conflict_id, reason, self._now())
