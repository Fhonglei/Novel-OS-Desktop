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
    def _event_id(project_id: str, event: TruthEvent, index: int, draft_hash: str = "") -> str:
        """重试稳定键：含章节、序号、主体、谓词、值、时间点与正文 span。"""
        payload = {
            "project_id": project_id, "chapter_id": event.chapter_id, "index": index,
            "draft_hash": draft_hash,
            "caused_by": sorted(event.caused_by),
            "event_type": event.event_type.value, "subject_id": event.subject_id,
            "object_id": event.object_id, "predicate": event.predicate,
            "value_before": event.value_before, "value_after": event.value_after,
            "timeline_position": event.timeline_position,
            "source_span": [event.source_span.start, event.source_span.end],
        }
        # 旧检查点的默认字段不改变重试键，已标记有意为之的旧冲突仍能复用。
        for key in ("source_quote", "state_attribute", "timeline_scope", "local_id"):
            if getattr(event, key) is not None:
                payload[key] = getattr(event, key)
        if event.state_operation != "transition":
            payload["state_operation"] = event.state_operation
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

        物品或新引文事件的宾语不明时不能退化成整个人物的状态。旧的非物品事件
        保留可空宾语兼容，但同样留痕。名字出现只验证指代绑定，不证明动作的语义。
        """
        ids, by_name = self._repository.asset_refs(project_id)
        details = self._repository.asset_details(project_id)

        def resolve(ref: str | None) -> str | None:
            if ref is None:
                return None
            if ref in ids:
                return ref
            return by_name.get(ref.strip())

        usable: list[TruthEvent] = []
        for event in events:
            if event.modality != "asserted" or event.narrative_mode != "current":
                self._skip("non_current_fact", "猜测、传闻、否定、回忆或非当前时间的叙述不作为本章新增事实，也不覆盖当前状态。", event.local_id, None)
                continue
            subject = resolve(event.subject_id)
            if subject is None:
                self._last_skips.append({
                    "conflict_type": "unresolved_subject",
                    "reason": f"事件主语「{event.subject_id}」不是设定库里的实体（或有重名），"
                              "这条候选事实没有写入。",
                    "new_event_id": None, "existing_assertion_id": None,
                })
                continue
            obj = resolve(event.object_id)
            if event.object_id is not None and obj is None:
                self._skip("unresolved_object", f"事件宾语「{event.object_id}」无法唯一归属本作品实体，未用于实体状态比对。", event.local_id, None)
                if event.source_quote is not None or event.event_type in {TruthEventType.ITEM_GAINED, TruthEventType.ITEM_LOST}:
                    continue
            wrong_mention = False
            for ref, mention in ((subject, event.subject_mention), (obj, event.object_mention)):
                if mention is not None and (ref is None or resolve(mention) != ref):
                    self._skip("entity_evidence_mismatch", f"引文中的实体提及「{mention}」与所声明实体不能唯一对应，这条候选事实没有写入。", event.local_id, None)
                    wrong_mention = True
            if wrong_mention:
                continue
            is_item = event.event_type in {TruthEventType.ITEM_GAINED, TruthEventType.ITEM_LOST} or event.state_attribute == "持有状态"
            if is_item and ((obj is not None and (details[obj]["asset_type"] != "item" or details[subject]["asset_type"] != "character"))
                            or (obj is None and details[subject]["asset_type"] != "item")):
                self._skip("invalid_item_binding", "物品事件须为人物主语与物品宾语，或旧契约中物品自身作主语；不能混用其他实体的持有状态。", event.local_id, None)
                continue
            expected = {
                TruthEventType.DEATH: "是否存活", TruthEventType.LOCATION_MOVE: "所在位置",
                TruthEventType.POWER_UP: "能力等级", TruthEventType.ITEM_GAINED: "持有状态",
                TruthEventType.ITEM_LOST: "持有状态", TruthEventType.INFO_LEARNED: "知识状态",
                TruthEventType.RELATION_CHANGE: "关系",
            }.get(event.event_type)
            if expected is not None and event.state_attribute not in (None, expected):
                self._skip("invalid_state_attribute", "提取的状态属性与事件类型不对应，未用该属性建立状态链。", event.local_id, None)
                continue
            if event.state_attribute in {"是否存活", "能力等级", "知识状态", "所在位置"} and details[subject]["asset_type"] != "character":
                self._skip("invalid_state_subject", "人物状态属性不能挂到物品、地点或其他类型的实体上，这条候选事实没有写入。", event.local_id, None)
                continue
            usable.append(event.model_copy(update={
                "subject_id": subject, "object_id": obj,
            }))
        return usable

    def _skip(self, conflict_type: str, reason: str, event_id: str | None, assertion_id: str | None) -> None:
        self._last_skips.append({
            "conflict_type": conflict_type, "reason": reason,
            "new_event_id": event_id, "existing_assertion_id": assertion_id,
        })

    def persist_and_check(self, *, project_id: str, chapter_id: str, chapter_number: int,
                          prose_draft: str, events: list[TruthEvent],
                          foreshadow_plan: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self._repository.review_transaction():
            rows, findings = self._persist_and_check(
                project_id=project_id, chapter_id=chapter_id, chapter_number=chapter_number,
                prose_draft=prose_draft, events=events, foreshadow_plan=foreshadow_plan,
            )
            self._repository.activate_review(
                project_id=project_id, chapter_id=chapter_id,
                draft_hash=hashlib.sha256(prose_draft.encode("utf-8")).hexdigest(),
                event_ids=[row["event_id"] for row in rows],
                conflict_ids=[row["conflict_id"] for row in self._last_conflicts], now=self._now(),
            )
            return rows, findings

    def _persist_and_check(self, *, project_id: str, chapter_id: str, chapter_number: int,
                           prose_draft: str, events: list[TruthEvent],
                           foreshadow_plan: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self._last_conflicts = []
        self._last_skips = []
        now = self._now()
        rows: list[dict[str, Any]] = []
        causes: list[tuple[str, str]] = []
        events = self._resolve_references(project_id, [event.validate_against(prose_draft) for event in events])
        aliases: dict[str, list[str]] = {}
        for index, event in enumerate(events):
            if event.chapter_id != chapter_id:
                raise ValueError("TruthEvent 的 chapter_id 必须与当前草稿章节一致。")
            event_id = self._event_id(project_id, event, index, hashlib.sha256(prose_draft.encode("utf-8")).hexdigest())
            rows.append(event.as_row(event_id, project_id, now))
            if event.local_id:
                aliases.setdefault(event.local_id, []).append(event_id)
            causes.extend((event_id, cause_id) for cause_id in event.caused_by)
        causes = [(owner, aliases[cause][0] if len(aliases.get(cause, [])) == 1 else cause) for owner, cause in causes]
        known = self._repository.existing_event_ids([cause for _, cause in causes], project_id=project_id)
        known |= {row["event_id"] for row in rows}
        sources = self._repository.event_details(list(known), project_id)
        sources.update({row["event_id"]: row for row in rows})
        current = {row["event_id"]: (row, event) for row, event in zip(rows, events, strict=True)}
        event_order = {row["event_id"]: index for index, row in enumerate(rows)}
        accepted_causes: list[tuple[str, str]] = []
        for event_id, cause in causes:
            if cause not in known or cause == event_id:
                continue
            row, event = current[event_id]
            origin = sources[cause]
            related = {row["subject_id"], row.get("object_id")} - {None}
            origin_entities = {origin["subject_id"], origin.get("object_id")} - {None}
            if (event.source_quote is not None or event.state_attribute is not None) and not related.intersection(origin_entities):
                continue
            if cause in current:
                prior_event = current[cause][1]
                if (prior_event.source_span.start > event.source_span.start
                        or (prior_event.source_span.start == event.source_span.start and event_order[cause] >= event_order[event_id])):
                    continue
                if (prior_event.timeline_scope == event.timeline_scope and prior_event.timeline_position is not None
                        and event.timeline_position is not None and prior_event.timeline_position > event.timeline_position):
                    continue
            accepted_causes.append((event_id, cause))
        causes = accepted_causes
        # 检测和落库必须使用同一份有效因果；模型虚构的 ID 不能解除事实冲突。
        checked_events = []
        for row, event in zip(rows, events, strict=True):
            valid = [cause for owner, cause in causes if owner == row["event_id"]]
            requested = {aliases[cause][0] if len(aliases.get(cause, [])) == 1 else cause for cause in event.caused_by}
            if requested - set(valid):
                self._skip("unresolved_cause", "因果来源不存在、归属无关实体、时间在后或引用事件自身，未作为解释依据。", row["event_id"], None)
            checked_events.append(event.model_copy(update={"caused_by": valid}))
        events = checked_events
        self._repository.insert_candidate_events(events=rows, causes=causes)
        assertions = self._repository.list_effective_assertions(project_id, chapter_number)
        findings: list[dict[str, Any]] = []
        prior_states: dict[tuple[str, str | None, str, str | None], tuple[dict[str, Any], TruthEvent]] = {}
        prior_times: dict[tuple[str, str | None], tuple[dict[str, Any], TruthEvent]] = {}
        for row, event in sorted(zip(rows, events, strict=True), key=lambda pair: pair[1].source_span.start):
            key = self._state_key(event)
            previous = prior_states.get(key) if key else None
            # 已被本章明确变化覆盖的属性，后续事件不能再拿开章时的旧值比。
            effective = assertions
            if previous is not None:
                entity = event.object_id if key and key[2] == "持有状态" and event.object_id else event.subject_id
                effective = [item for item in assertions if not (item["entity_id"] == entity and item["attribute"] == key[2])]
            findings.extend(self._detect_event(project_id=project_id, chapter_id=chapter_id,
                event_id=row["event_id"], event=event, assertions=effective,
                foreshadow_plan=foreshadow_plan or {}, now=now, prose=prose_draft))
            findings.extend(self._detect_sequence(project_id=project_id, chapter_id=chapter_id,
                row=row, event=event, previous=previous, assertions=effective,
                previous_time=prior_times.get((event.subject_id, event.timeline_scope)), prose=prose_draft, now=now))
            if key is not None and event.value_after is not None:
                prior_states[key] = (row, event)
            if event.timeline_position is not None:
                prior_times[(event.subject_id, event.timeline_scope)] = (row, event)
        return rows, findings

    @staticmethod
    def _state_key(event: TruthEvent) -> tuple[str, str | None, str, str | None] | None:
        attribute = event.state_attribute or {
            TruthEventType.DEATH: "是否存活", TruthEventType.LOCATION_MOVE: "所在位置",
            TruthEventType.POWER_UP: "能力等级", TruthEventType.ITEM_GAINED: "持有状态",
            TruthEventType.ITEM_LOST: "持有状态", TruthEventType.INFO_LEARNED: "知识状态",
            TruthEventType.RELATION_CHANGE: "关系",
        }.get(event.event_type)
        if attribute is None:
            return None
        return event.subject_id, event.object_id, attribute, event.timeline_scope

    @staticmethod
    def _event_evidence(event_id: str, event: TruthEvent, prose: str) -> str:
        start, end = event.source_span.start, event.source_span.end
        kind = "引文已精确定位" if event.source_quote is not None else "旧事件仅提供区间"
        return (f"TruthEvent={event_id}; chapter={event.chapter_id}; span=[{start},{end}); "
                f"subject={event.subject_id}; object={event.object_id or '无'}; "
                f"attribute={event.state_attribute or event.event_type.value}; "
                f"before={event.value_before!r}; after={event.value_after!r}; "
                f"time={event.timeline_position!r}; quote={prose[start:end]!r}（{kind}）")

    def _baseline_for(self, event: TruthEvent, assertions: list[dict[str, Any]]) -> dict[str, Any] | None:
        """带宾语的状态必须核对归属；不能用另一物品、另一条知识的泛化断言。"""
        key = self._state_key(event)
        if key is None:
            return None
        target = event.object_id if key[2] == "持有状态" and event.object_id else event.subject_id
        matches = [item for item in assertions if item["entity_id"] == target and item["attribute"] == key[2]]
        for item in matches:
            if event.object_id is None:
                return item
            origins = self._repository.event_details(self._repository.list_assertion_sources(item["assertion_id"]), item["project_id"])
            if any(source["subject_id"] == event.subject_id and source.get("object_id") == event.object_id for source in origins.values()):
                return item
            self._skip("unscoped_assertion", "旧断言没有与当前主体、宾语对应的事件来源，不能据此判定物品或知识归属冲突。", event.local_id, item["assertion_id"])
        return None

    def _detect_sequence(self, *, project_id: str, chapter_id: str, row: dict[str, Any],
                         event: TruthEvent, previous: tuple[dict[str, Any], TruthEvent] | None,
                         previous_time: tuple[dict[str, Any], TruthEvent] | None,
                         assertions: list[dict[str, Any]], prose: str, now: str) -> list[dict[str, Any]]:
        """检查提取字段之间的矛盾，不把模型提取或引文命中当作语义真实性。"""
        found: list[dict[str, Any]] = []
        current_evidence = self._event_evidence(row["event_id"], event, prose)

        def report(kind: str, description: str, earlier: str, assertion_id: str | None = None) -> None:
            evidence = f"检查={kind}\n证据一：{earlier}\n证据二：{current_evidence}\n仅核对引文位置及结构化字段，尚需审阅两处语义与省略的过渡。"
            stored_kind = {"chapter_simultaneous_locations": "character_in_two_places",
                           "chapter_timeline_order": "timeline_contradiction"}.get(kind)
            if stored_kind is None:
                # 旧事实冲突表限定九种类型；自由属性的断裂只作为待复核意见，不冒充硬阻断。
                found.append(Finding(source_agent="fact_validator", category=FindingCategory.FACT,
                    severity=FindingSeverity.MAJOR, finding_kind=FindingKind.DEFECT,
                    span_start=event.source_span.start, span_end=event.source_span.end,
                    description=description, evidence=evidence,
                    suggestion="对照两处原文核对状态变化、实体与时间标注；不要据此自动改写正式设定。", auto_fixable=False).model_dump(mode="json"))
                return
            found.extend(self._record_conflict(project_id=project_id, chapter_id=chapter_id,
                event_id=row["event_id"], event=event, conflict_type=stored_kind, severity="major",
                description=description, assertion_id=assertion_id, now=now,
                evidence=evidence))

        # 新格式才声明了明确属性；旧自由谓词不擅自解释成同一个字段。
        if event.state_attribute is not None and event.source_quote is not None:
            expected_before = event.value_before
            if expected_before is None and event.state_operation == "observation":
                expected_before = event.value_after
            if previous is not None:
                old_row, old = previous
                comparable = (old.timeline_position is None or event.timeline_position is None
                              or old.timeline_position <= event.timeline_position)
                if comparable and expected_before is not None and old.value_after is not None and expected_before != old.value_after:
                    report("chapter_state_discontinuity", "本章同一主体、宾语与属性的前后状态不衔接，需核对是否遗漏状态变化或提取有误。",
                           self._event_evidence(old_row["event_id"], old, prose))
                if (event.state_attribute == "所在位置" and old.timeline_position is not None
                        and old.timeline_position == event.timeline_position and old.value_after is not None
                        and event.value_after is not None and old.value_after != event.value_after):
                    report("chapter_simultaneous_locations", "本章同一角色在同一标注时间指向不同地点，需核对时间粒度、移动过程及两处叙述。",
                           self._event_evidence(old_row["event_id"], old, prose))
            elif expected_before is not None:
                baseline = self._baseline_for(event, assertions)
                if baseline is not None and baseline["value"] != expected_before:
                    report("canon_state_before_mismatch", "本章事件声明的变化前状态或观察状态与同一归属的已确认断言不一致，需核对过渡与事件提取。",
                           f"assertion={baseline['assertion_id']}; entity={baseline['entity_id']}; "
                           f"attribute={baseline['attribute']}; value={baseline['value']!r}; "
                           f"有效起始章={baseline['valid_from_chapter']}", baseline["assertion_id"])
        if event.source_quote is not None and previous_time is not None:
            old_row, old = previous_time
            if old.timeline_position is not None and event.timeline_position is not None and event.timeline_position < old.timeline_position:
                report("chapter_timeline_order", "两处均标记当前顺叙事件，但后述事件的时间位置更早；需核对是否倒叙、时间域标注或事件顺序错误。",
                       self._event_evidence(old_row["event_id"], old, prose))
        return found

    def _record_conflict(self, *, project_id: str, chapter_id: str, event_id: str, event: TruthEvent,
                         conflict_type: str, severity: str, description: str, assertion_id: str | None,
                         now: str, evidence: str) -> list[dict[str, Any]]:
        previous = self._repository.find_conflict(project_id=project_id, chapter_id=chapter_id,
            conflict_type=conflict_type, new_event_id=event_id, existing_assertion_id=assertion_id)
        if previous and previous["resolution"] == "intentional":
            return []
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
        return [Finding(source_agent="fact_validator", category=FindingCategory.FACT,
            severity=FindingSeverity(severity), finding_kind=FindingKind.DEFECT,
            span_start=event.source_span.start, span_end=event.source_span.end,
            description=description, evidence=evidence,
            suggestion="核对两侧证据、实体归属与时间；补充实际过渡或修正提取，不自动改写正式设定。", auto_fixable=False).model_dump(mode="json")]

    def _detect_event(self, *, project_id: str, chapter_id: str, event_id: str,
                      event: TruthEvent, assertions: list[dict[str, Any]],
                      foreshadow_plan: dict[str, Any], now: str, prose: str) -> list[dict[str, Any]]:
        matches = [item for item in assertions if item["entity_id"] == event.subject_id]
        by_attribute = {item["attribute"]: item for item in matches}
        found: list[tuple[str, str, str, str | None]] = []
        lower_predicate = event.predicate.lower()
        after = (event.value_after or "").lower()

        def assertion(attribute: str) -> dict[str, Any] | None:
            return by_attribute.get(attribute)

        alive = assertion("是否存活") if event.state_attribute in (None, "是否存活") else None
        if alive and alive["value"] in {"死亡", "dead"} and event.event_type is not TruthEventType.DEATH and after in {"存活", "alive", "复活", "revived"} and not event.caused_by:
            found.append(("dead_revived", "blocker", "已死亡角色未经明确复活因果链重新处于存活状态。", alive["assertion_id"]))
        item_state = assertion("持有状态")
        if event.state_attribute is None and event.event_type is TruthEventType.ITEM_GAINED and item_state and item_state["value"] in {"已失去", "lost"} and "找回" not in lower_predicate:
            found.append(("item_lost_but_used", "blocker", "物品已失去，却被直接再次使用或持有。", item_state["assertion_id"]))

        location = assertion("所在位置")
        location_time = assertion("位置时间点") or assertion("时间点")
        if event.event_type is TruthEventType.LOCATION_MOVE and location and event.value_after:
            if event.timeline_scope is not None:
                self._skip("character_in_two_places", "旧位置断言未记录时间域，不能与本条有明确时间域的时标直接比较。", event_id, location["assertion_id"])
            elif event.timeline_position is None:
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

        knowledge = self._baseline_for(event, assertions) if event.object_id is not None and event.event_type is TruthEventType.INFO_LEARNED else assertion("知识状态")
        if event.event_type is TruthEventType.INFO_LEARNED and knowledge and knowledge["value"] in {"未知", "forbidden"} and not event.caused_by:
            found.append(("knows_forbidden_info", "blocker", "角色知晓了尚无来源支撑的信息。", knowledge["assertion_id"]))
        power = assertion("能力等级") if event.state_attribute in (None, "能力等级") else None
        if event.event_type is TruthEventType.STATE_CHANGE and power and event.value_after and event.value_after.isdigit() and power["value"].isdigit() and int(event.value_after) < int(power["value"]) and not event.caused_by:
            found.append(("power_regression", "major", "能力等级倒退但没有解释性因果来源。", power["assertion_id"]))
        if event.event_type is TruthEventType.RELATION_CHANGE and not event.caused_by:
            found.append(("relation_without_cause", "major", "关系变化没有上游因果事件。", None))
        oath = assertion("誓约") or assertion("红线")
        if event.event_type.value in {"oath", "betrayal"} and oath and event.value_after and oath["value"] != event.value_after:
            found.append(("oath_or_redline_violated", "blocker", "誓约或红线被当前事件违反。", oath["assertion_id"]))
        # 旧库没有时间域；新事件若声明了另一个时间域，不能拿裸数字强行相比。
        timeline = assertion("时间线位置") if event.timeline_scope is None else None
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
            if event.source_quote is not None and severity == "blocker":
                severity = "major"
            baseline = next((item for item in assertions if item["assertion_id"] == assertion_id), None)
            evidence = self._event_evidence(event_id, event, prose)
            evidence += (f"\nassertion={assertion_id}; entity={baseline['entity_id']}; attribute={baseline['attribute']}; value={baseline['value']!r}"
                         if baseline else "\n未找到可用的上游因果证据。")
            evidence += "\n引文定位不等于语义真实性。"
            results.extend(self._record_conflict(project_id=project_id, chapter_id=chapter_id,
                event_id=event_id, event=event, conflict_type=conflict_type, severity=severity,
                description=description, assertion_id=assertion_id, now=now, evidence=evidence))
        return results

    def mark_intentional(self, conflict_id: str, reason: str) -> None:
        self._repository.mark_conflict_intentional(conflict_id, reason, self._now())
