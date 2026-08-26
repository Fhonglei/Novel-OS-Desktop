"""CraftReference 专用服务。

这是用户手填的 E1 基线；读写仍复用 Story Bible 的 Service/StateManager
边界，不创建第二条 Canon 写入路径，也不把它装入 ContextPacket。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from database.repositories import BibleRepository, ProjectRepository
from database.state_manager import CanonWriteError, StateManager
from schemas.bible import AssetStatus, AssetType
from schemas.craft_reference import (
    CraftReference, CraftReferenceResponse, DEFAULT_MAX_SAME_HOOK_TYPE_STREAK,
    DEFAULT_FORESHADOW_TYPICAL_SPAN, DEFAULT_PAYOFF_INTERVAL_WORDS,
    CraftThresholdResolution, HookThresholdResolution,
)
from services.bible_service import BibleService, BibleServiceError, ProjectMissingError


def _craft_payload(payload: dict[str, Any]) -> CraftReference:
    """从 Bible 通用扩展字段中还原严格 E1 DTO。"""
    return CraftReference.model_validate({
        key: value for key, value in payload.items() if key not in {"custom_fields", "notes"}
    })
class CraftReferenceServiceError(RuntimeError):
    pass


class CraftReferenceService:
    def __init__(self, db: Any) -> None:
        self._db = db
        self._bible = BibleService(db)
        self._repo = BibleRepository(db)
        self._projects = ProjectRepository(db)
        self._state = StateManager(db)

    def get_current(self, project_id: str) -> CraftReferenceResponse | None:
        self._require_project(project_id)
        records = self._repo.list_by_type(
            project_id, AssetType.CRAFT_REFERENCE.value, status=AssetStatus.CANON.value
        )
        if not records:
            return None
        record = max(records, key=lambda item: (item.updated_at or "", item.asset_id))
        return self._response(record)

    def save(self, project_id: str, craft_reference: CraftReference, *, reason: str | None = None) -> CraftReferenceResponse:
        self._require_project(project_id)
        payload = craft_reference.model_dump(mode="json", exclude_none=True)
        current = self.get_current(project_id)
        if current is None:
            if craft_reference.version is None:
                payload["version"] = 1
            try:
                asset = self._bible.create_asset(
                    project_id=project_id, asset_type=AssetType.CRAFT_REFERENCE,
                    name="CraftReference", payload=payload, status=AssetStatus.CANON,
                    reason=reason or "用户创建 CraftReference 创作基线", confirmed_by="user",
                )
            except BibleServiceError as exc:
                raise CraftReferenceServiceError(str(exc)) from exc
            return CraftReferenceResponse(
                project_id=project_id, asset_id=asset.asset_id, status=asset.status.value,
                craft_reference=_craft_payload(asset.payload),
                created_at=asset.created_at, updated_at=asset.updated_at,
            )

        next_version = int(current.craft_reference.version or 1) + 1
        payload["version"] = next_version
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        try:
            asset = self._bible.update_asset(
                current.asset_id, payload=payload,
                reason=reason or f"用户更新 CraftReference 至版本 {next_version}",
                confirmed_by="user",
            )
        except BibleServiceError as exc:
            raise CraftReferenceServiceError(str(exc)) from exc
        return CraftReferenceResponse(
            project_id=project_id, asset_id=asset.asset_id, status=asset.status.value,
            craft_reference=_craft_payload(asset.payload),
            created_at=asset.created_at, updated_at=asset.updated_at,
        )

    def pacing_threshold(self, project_id: str) -> CraftThresholdResolution:
        current = self.get_current(project_id)
        value = current.craft_reference.pacing.payoff_interval_words if current else None
        if value is not None:
            return CraftThresholdResolution(value=value, source="craft_reference", reason="使用用户配置的 pacing.payoff_interval_words。")
        return CraftThresholdResolution(value=DEFAULT_PAYOFF_INTERVAL_WORDS, source="explicit_default", reason=f"无 pacing.payoff_interval_words，使用明确默认值 {DEFAULT_PAYOFF_INTERVAL_WORDS}。")

    def hook_threshold(self, project_id: str) -> HookThresholdResolution:
        current = self.get_current(project_id)
        if current is not None and current.craft_reference.hook.max_same_type_streak is not None:
            return HookThresholdResolution(
                value=current.craft_reference.hook.max_same_type_streak,
                source="craft_reference",
                reason="使用用户手填 CraftReference.hook.max_same_type_streak。",
            )
        return HookThresholdResolution(
            value=DEFAULT_MAX_SAME_HOOK_TYPE_STREAK,
            source="explicit_default",
            reason=("无 CraftReference.hook.max_same_type_streak，使用代码明确声明的默认值 3；"
                    "未让 Agent 推断阈值。"),
        )

    def foreshadow_threshold(self, project_id: str) -> CraftThresholdResolution:
        current = self.get_current(project_id)
        value = current.craft_reference.foreshadow.typical_span if current else None
        if value is not None:
            return CraftThresholdResolution(value=value, source="craft_reference", reason="使用用户配置的 foreshadow.typical_span。")
        return CraftThresholdResolution(value=DEFAULT_FORESHADOW_TYPICAL_SPAN, source="explicit_default", reason=f"无 foreshadow.typical_span，使用明确默认值 {DEFAULT_FORESHADOW_TYPICAL_SPAN}。")

    def _require_project(self, project_id: str) -> None:
        if not self._projects.exists(project_id):
            raise ProjectMissingError(f"项目 {project_id} 不存在。")

    @staticmethod
    def _response(record: Any) -> CraftReferenceResponse:
        return CraftReferenceResponse(
            project_id=record.project_id, asset_id=record.asset_id,
            status=record.status, craft_reference=_craft_payload(record.payload),
            created_at=datetime.fromisoformat(record.created_at) if record.created_at else None,
            updated_at=datetime.fromisoformat(record.updated_at) if record.updated_at else None,
        )
