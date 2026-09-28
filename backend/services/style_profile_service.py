"""C1 StyleProfile 资产服务。

蒸馏本身是无状态纯统计；本服务只负责把已验证的本人样章结果
通过既有 BibleService/StateManager 保存为 style_profile Canon。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from database.repositories import BibleRepository, ProjectRepository
from schemas.bible import AssetStatus, AssetType
from schemas.style_profile import StyleProfile, StyleSourceType
from services.bible_service import BibleService, BibleServiceError, ProjectMissingError
from services.style_profile_distiller import distill_style_profile


class StyleProfileServiceError(RuntimeError):
    pass


class StyleProfileService:
    def __init__(self, db: Any) -> None:
        self._bible = BibleService(db)
        self._repo = BibleRepository(db)
        self._projects = ProjectRepository(db)

    def preview(
        self,
        project_id: str,
        sample_text: str,
        *,
        tolerance: dict[str, float] | None = None,
        source_note: str | None = None,
    ) -> StyleProfile:
        """只统计本人样章，不写资产、不调用模型。"""
        if not self._projects.exists(project_id):
            raise ProjectMissingError(f"项目 {project_id} 不存在。")
        return distill_style_profile(
            sample_text,
            source_type=StyleSourceType.SELF_WRITTEN,
            tolerance=tolerance,
            source_note=source_note,
        )

    def distill_and_save(
        self,
        project_id: str,
        sample_text: str,
        *,
        tolerance: dict[str, float] | None = None,
        source_note: str | None = None,
    ) -> StyleProfile:
        profile = self.preview(
            project_id, sample_text,
            tolerance=tolerance,
            source_note=source_note,
        )
        existing = self._repo.list_by_type(
            project_id, AssetType.STYLE_PROFILE.value, status=AssetStatus.CANON.value
        )
        profile.version = max((int(item.payload.get("version", 0)) for item in existing), default=0) + 1
        profile.distilled_at = datetime.now(timezone.utc)
        payload = profile.model_dump(mode="json")
        try:
            self._bible.create_asset(
                project_id=project_id,
                asset_type=AssetType.STYLE_PROFILE,
                name=f"StyleProfile v{profile.version}",
                payload=payload,
                status=AssetStatus.CANON,
                confirmed_by="user",
                reason="用户提供本人样章，生成 StyleProfile 统计基线",
            )
        except BibleServiceError as exc:
            raise StyleProfileServiceError(str(exc)) from exc
        return profile

    def current(self, project_id: str) -> StyleProfile | None:
        if not self._projects.exists(project_id):
            raise ProjectMissingError(f"项目 {project_id} 不存在。")
        records = self._repo.list_by_type(
            project_id, AssetType.STYLE_PROFILE.value, status=AssetStatus.CANON.value
        )
        if not records:
            return None
        record = max(records, key=lambda item: (int(item.payload.get("version", 0)), item.asset_id))
        payload = {
            key: value for key, value in record.payload.items()
            if key in StyleProfile.model_fields
            and value is not None
        }
        return StyleProfile.model_validate(payload)

    def versions(self, project_id: str) -> list[tuple[str, StyleProfile]]:
        """返回实际保存的版本，顺序与当前版本的选择规则一致。"""
        if not self._projects.exists(project_id):
            raise ProjectMissingError(f"项目 {project_id} 不存在。")
        records = self._repo.list_by_type(
            project_id, AssetType.STYLE_PROFILE.value, status=AssetStatus.CANON.value
        )
        records.sort(
            key=lambda item: (int(item.payload.get("version", 0)), item.asset_id),
            reverse=True,
        )
        return [
            (
                record.asset_id,
                StyleProfile.model_validate({
                    key: value for key, value in record.payload.items()
                    if key in StyleProfile.model_fields and value is not None
                }),
            )
            for record in records
        ]
