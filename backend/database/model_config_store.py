"""模型配置写入层。

规格依据：第 3 章（模型配置系统）、第 3.5 节（相关数据表）、
第 25.1.1 节（Base URL 拼接规则）、第 26.1 节（API 清单）。

## 为什么不走 State Manager

State Manager 是 **Canon** 的唯一写入口——Canon 指小说事实
（角色设定、世界规则、伏笔、TruthEvent）。模型配置是**应用设置**，
不是小说内容：`model_providers` 等表没有 `status` 列，不参与
Canon / Plan / Candidate 分层，也不进 ContextPacket。

把它塞进 State Manager 会让那个模块同时负责两类语义完全不同的写入，
反而模糊「只有 State Manager 能写 Canon」这条边界。因此独立成本模块，
两者互不侵犯：

- `state_manager.py`  写小说事实，要求 `confirmed_by`，强制写变更历史
- `model_config_store.py`  写应用设置，无 Canon 语义

架构守卫测试（`test_architecture_guards.py`）检查的是
「`SET status = 'canon'` 只出现在 state_manager.py」，本模块不碰 status，
因此不冲突。

## 明文 Key 的处理

本模块**不接收也不存储明文 Key**。调用方（API 层）先用 SecretStore
加密拿到 `api_key_ref` 与 `api_key_last4`，再传进来。
数据库里永远只有这两个值（规格 19.1、19.3）。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from database.connection import Database
from providers.base import normalize_base_url
from schemas.agent_catalog import is_implemented
from schemas.model_config import (
    CapabilitySlot,
    DiscoveredFrom,
    ModelConfig,
    ProviderConfig,
    ProviderType,
    ResolvedModel,
    validate_extra_body,
)

logger = logging.getLogger("novel_os.model_config_store")


# ============================================================================
# JOIN 收敛（迁移 013）
# ============================================================================
#
# 013 把 wire_model_id 拆到 model_config_identity 副表，读模型配置就要多一个
# JOIN。原本有 6 处查询各自写 SQL，如果每处都自己拼 JOIN，漏一处就会让那条
# 路径拿不到 wire_model_id —— 而这类错误不会立刻报错，会在实际调用上游时
# 表现为「模型不存在」，正是 013 想根除的故障形态。
#
# 因此全部收敛到下面两个常量，任何读模型配置的地方都必须用它们。
# 有一条测试断言所有读取路径都能拿到 wire_model_id。
#
# 为什么用 LEFT JOIN + COALESCE 而不是 INNER JOIN：
# 身份行由 013 为每条既有配置回填，正常不会缺。但 INNER JOIN 遇到缺行会让
# 那条配置**从查询结果里静默消失**——用户会看到「我的模型配置不见了」。
# LEFT JOIN + COALESCE 回落到 model_name，最坏情况退化成 013 之前的行为，
# 不会丢数据。COALESCE 也保证 wire_model_id 在 SQL 层永不为 NULL。

#: 单条/多条模型配置的标准投影。调用方自行追加 WHERE 与 ORDER BY。
MODEL_CONFIG_SELECT_SQL = """
SELECT mc.model_config_id, mc.provider_id, mc.model_name, mc.display_name,
       mc.context_window, mc.max_output_tokens, mc.supports_structured,
       mc.supports_streaming, mc.supports_embedding, mc.embedding_dimensions,
       mc.price_input_per_1m, mc.price_output_per_1m, mc.enabled,
       mc.created_at, mc.updated_at,
       COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
       COALESCE(mci.discovered_from, 'manual')    AS discovered_from,
       mro.extra_body                             AS extra_body,
       COALESCE(mresponse.structured_output_mode, 'json_schema') AS structured_output_mode,
       COALESCE(mresponse.completion_transport, 'default') AS completion_transport
FROM model_configs AS mc
LEFT JOIN model_config_identity AS mci
       ON mci.model_config_id = mc.model_config_id
LEFT JOIN model_request_options AS mro
       ON mro.model_config_id = mc.model_config_id
LEFT JOIN model_response_options AS mresponse
       ON mresponse.model_config_id = mc.model_config_id
"""

#: 解析结果的标准投影：模型配置 + 其 Provider 摊平成一行。
#: ModelResolver 用它，避免解析器自己再写一份 JOIN。
RESOLVED_MODEL_SELECT_SQL = """
SELECT mc.model_config_id, mc.model_name, mc.context_window,
       mc.max_output_tokens, mc.supports_structured, mc.supports_streaming,
       mc.supports_embedding, mc.embedding_dimensions,
       mc.price_input_per_1m, mc.price_output_per_1m,
       COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
       mro.extra_body AS extra_body,
       COALESCE(mresponse.structured_output_mode, 'json_schema') AS structured_output_mode,
       COALESCE(mresponse.completion_transport, 'default') AS completion_transport,
       mp.provider_id, mp.provider_type, mp.base_url, mp.api_key_ref
FROM model_configs AS mc
LEFT JOIN model_config_identity AS mci
       ON mci.model_config_id = mc.model_config_id
LEFT JOIN model_request_options AS mro
       ON mro.model_config_id = mc.model_config_id
LEFT JOIN model_response_options AS mresponse
       ON mresponse.model_config_id = mc.model_config_id
JOIN model_providers AS mp ON mp.provider_id = mc.provider_id
"""


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    import uuid

    return uuid.uuid4().hex


class ModelConfigError(RuntimeError):
    """模型配置操作失败。面向用户的错误信息必须是中文（规格 23.1）。"""


@dataclass(frozen=True)
class EmbeddingDimensionChange:
    """embedding 维度变更记录。

    规格 3.4：embedding 模型维度变化时，必须重建向量索引。
    检测到变化就往 `vector_outbox` 写全量重建任务。
    """

    model_config_id: str
    old_dimensions: int | None
    new_dimensions: int | None
    rebuild_tasks_enqueued: int


class ModelConfigStore:
    """Provider、模型配置、能力槽位绑定的写入口。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    # ========================================================================
    # Provider
    # ========================================================================

    def create_provider(
        self,
        *,
        display_name: str,
        provider_type: ProviderType,
        base_url: str,
        api_key_ref: str | None = None,
        api_key_last4: str | None = None,
        enabled: bool = True,
    ) -> ProviderConfig:
        """新增 Provider（规格 26.1 `POST /api/providers`）。

        Base URL 在写入前规范化，写入后立即回读校验（规格 25.1.1 第 3 条）。
        """
        normalized = self._normalize_and_validate_url(base_url)
        provider_id = _new_id()
        now = _utcnow_iso()

        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO model_providers
                    (provider_id, display_name, provider_type, base_url,
                     api_key_ref, api_key_last4, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (provider_id, display_name, provider_type.value, normalized,
                 api_key_ref, api_key_last4, int(enabled), now, now),
            )

        # 规格 25.1.1 第 3 条：保存后立即回读校验。
        stored = self.get_provider(provider_id)
        if stored is None:
            raise ModelConfigError("新增 Provider 后回读失败，数据库可能异常。")
        if stored.base_url != normalized:
            raise ModelConfigError(
                f"Base URL 回读校验失败：写入 {normalized}，读回 {stored.base_url}。"
            )

        logger.info(
            "已新增 Provider %s（%s），Base URL %s，Key 尾 4 位 %s",
            provider_id, provider_type.value, normalized, api_key_last4 or "<未配置>",
        )
        return stored

    def update_provider(
        self,
        provider_id: str,
        *,
        display_name: str | None = None,
        base_url: str | None = None,
        api_key_ref: str | None = None,
        api_key_last4: str | None = None,
        clear_api_key: bool = False,
        enabled: bool | None = None,
    ) -> ProviderConfig:
        """修改 Provider（规格 26.1 `PUT /api/providers/{id}`）。

        只更新传入的字段。`clear_api_key=True` 会把 ref 与 last4 一并清空——
        这是「删除 Key」与「不改 Key」的区分方式。
        """
        existing = self.get_provider(provider_id)
        if existing is None:
            raise ModelConfigError(f"Provider {provider_id} 不存在。")

        updates: dict[str, Any] = {}

        if display_name is not None:
            updates["display_name"] = display_name
        if base_url is not None:
            updates["base_url"] = self._normalize_and_validate_url(base_url)
        if enabled is not None:
            updates["enabled"] = int(enabled)

        if clear_api_key:
            updates["api_key_ref"] = None
            updates["api_key_last4"] = None
        elif api_key_ref is not None:
            updates["api_key_ref"] = api_key_ref
            updates["api_key_last4"] = api_key_last4

        if not updates:
            return existing

        updates["updated_at"] = _utcnow_iso()
        assignments = ", ".join(f"{column} = ?" for column in updates)

        with self._db.transaction():
            self._db.execute(
                f"UPDATE model_providers SET {assignments} WHERE provider_id = ?",
                [*updates.values(), provider_id],
            )

        stored = self.get_provider(provider_id)
        if stored is None:
            raise ModelConfigError("修改 Provider 后回读失败。")
        if base_url is not None and stored.base_url != updates["base_url"]:
            raise ModelConfigError(
                f"Base URL 回读校验失败：写入 {updates['base_url']}，读回 {stored.base_url}。"
            )

        logger.info("已修改 Provider %s，字段 %s", provider_id, sorted(updates))
        return stored

    def delete_provider(self, provider_id: str) -> str | None:
        """删除 Provider（规格 26.1 `DELETE /api/providers/{id}`）。

        Returns:
            被删 Provider 的 `api_key_ref`，供调用方顺带删除密文文件。
            没有 Key 则返回 None。

        级联影响（由 schema 的外键定义，见 001 迁移）：
        - `model_configs` 随之删除（ON DELETE CASCADE）
        - `capability_bindings.model_config_id` 置 NULL（ON DELETE SET NULL）——
          删模型不能连带删掉槽位定义，应变成未绑定并阻断相关功能（规格 3.2）
        - `agent_runs.model_config_id` 置 NULL——历史运行记录必须保留
        """
        existing = self.get_provider(provider_id)
        if existing is None:
            raise ModelConfigError(f"Provider {provider_id} 不存在。")

        with self._db.transaction():
            self._db.execute(
                "DELETE FROM model_providers WHERE provider_id = ?", (provider_id,)
            )

        logger.info("已删除 Provider %s，其下模型配置与绑定已按外键级联处理", provider_id)
        return existing.api_key_ref

    def get_provider(self, provider_id: str) -> ProviderConfig | None:
        row = self._db.query_one(
            "SELECT * FROM model_providers WHERE provider_id = ?", (provider_id,)
        )
        return _row_to_provider(row) if row else None

    def list_providers(self) -> list[ProviderConfig]:
        rows = self._db.query_all("SELECT * FROM model_providers ORDER BY created_at")
        return [_row_to_provider(row) for row in rows]

    def _normalize_and_validate_url(self, raw: str) -> str:
        """规范化 Base URL 并校验。

        规格 25.1.1 第 1、3 条：只写协议加主机，末尾不加 `/`，也不加 `/v1`；
        写入前做一次规范化。
        """
        try:
            normalized = normalize_base_url(raw)
        except ValueError as exc:
            raise ModelConfigError(f"Base URL 无效：{exc}") from exc

        if not normalized.startswith(("http://", "https://")):
            raise ModelConfigError(
                f"Base URL 必须以 http:// 或 https:// 开头，当前是 {normalized}。"
            )
        return normalized

    # ========================================================================
    # 模型配置
    # ========================================================================

    def create_model_config(
        self,
        *,
        provider_id: str,
        model_name: str,
        context_window: int,
        wire_model_id: str | None = None,
        discovered_from: DiscoveredFrom = DiscoveredFrom.MANUAL,
        display_name: str | None = None,
        max_output_tokens: int | None = None,
        supports_structured: bool = False,
        supports_streaming: bool = False,
        supports_embedding: bool = False,
        embedding_dimensions: int | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        enabled: bool = True,
        extra_body: dict[str, Any] | None = None,
        structured_output_mode: str = 'json_schema',
        completion_transport: str = 'default',
    ) -> ModelConfig:
        """新增模型配置（规格 26.1 `POST /api/models`）。

        Args:
            wire_model_id: 发给上游的精确 model ID（迁移 013）。缺省等于
                `model_name`。两者必须同值——`model_name` 是历史字段，
                只保留为副本，不允许出现两个不同的值。
        """
        if self.get_provider(provider_id) is None:
            raise ModelConfigError(
                f"Provider {provider_id} 不存在，无法为其添加模型配置。"
            )

        wire = (wire_model_id or model_name).strip()
        if not wire:
            raise ModelConfigError("模型 ID 不能为空。请填写上游要求的精确 model ID。")

        # 显示名兜底放在这一层而不是只放在 API 层：store 也是公开入口
        # （测试与将来的导入功能会直接调它），不变式必须在每个入口都成立，
        # 否则 UI 会拿到 None 而显示空白。
        display_name = (display_name or "").strip() or wire
        if wire != model_name:
            raise ModelConfigError(
                f"model_name（{model_name}）必须与 wire_model_id（{wire}）相同。"
                "model_name 已降级为历史字段，两者不允许存不同的值。"
            )

        extra_body = _checked_extra_body(extra_body)
        self._check_response_options(structured_output_mode, completion_transport, supports_streaming)
        model_config_id = _new_id()
        now = _utcnow_iso()

        # 两张表必须在同一个事务里写：只写了 model_configs 而 identity 缺行，
        # 会让这条配置的 wire_model_id 悄悄回落到 model_name。
        with self._db.transaction():
            self._require_unique_model_name(provider_id, wire)
            self._db.execute(
                """
                INSERT INTO model_configs
                    (model_config_id, provider_id, model_name, display_name,
                     context_window, max_output_tokens, supports_structured,
                     supports_streaming, supports_embedding, embedding_dimensions,
                     price_input_per_1m, price_output_per_1m, enabled,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (model_config_id, provider_id, model_name, display_name,
                 context_window, max_output_tokens, int(supports_structured),
                 int(supports_streaming), int(supports_embedding), embedding_dimensions,
                 price_input_per_1m, price_output_per_1m, int(enabled), now, now),
            )
            self._db.execute(
                """
                INSERT INTO model_config_identity
                    (model_config_id, wire_model_id, discovered_from, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (model_config_id, wire, DiscoveredFrom(discovered_from).value, now),
            )
            if extra_body is not None:
                self._write_extra_body(model_config_id, extra_body, now)
            self._write_response_options(model_config_id, structured_output_mode, completion_transport, now)

        stored = self.get_model_config(model_config_id)
        if stored is None:
            raise ModelConfigError("新增模型配置后回读失败。")

        logger.info(
            "已新增模型配置 %s，Provider %s，上下文 %s",
            model_config_id, provider_id, context_window,
        )
        return stored

    def _require_unique_model_name(
        self, provider_id: str, wire_model_id: str, excluding_id: str = ""
    ) -> None:
        """在写事务内校验同站模型唯一性，避免重复录入变成未处理的 500。"""
        duplicate = self._db.query_one(
            "SELECT model_config_id FROM model_configs "
            "WHERE provider_id = ? AND model_name = ? AND model_config_id != ?",
            (provider_id, wire_model_id, excluding_id),
        )
        if duplicate is not None:
            raise ModelConfigError(
                f"这个服务商已配置模型「{wire_model_id}」。"
                "请编辑已有配置，或填写不同的模型 ID；显示名不能代替模型 ID。"
            )

    def update_model_config(
        self, model_config_id: str, **changes: Any
    ) -> tuple[ModelConfig, EmbeddingDimensionChange | None]:
        """修改模型配置。

        Returns:
            (更新后的配置, embedding 维度变更记录或 None)

        规格 3.4：embedding 模型维度变化时必须重建向量索引。
        检测到变化就往 `vector_outbox` 写全量重建任务，并把变更信息返回，
        让 API 层能提示用户。
        """
        existing = self.get_model_config(model_config_id)
        if existing is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在。")

        # wire_model_id 与 discovered_from 落在副表，先摘出来单独处理。
        identity_changes = {
            key: changes.pop(key)
            for key in ("wire_model_id", "discovered_from")
            if key in changes
        }
        # 额外请求参数同样在副表（迁移 026）。键在而值为 None 表示清除。
        extra_body_given = "extra_body" in changes
        new_extra_body = _checked_extra_body(changes.pop("extra_body", None))
        response_given = bool({'structured_output_mode', 'completion_transport'} & changes.keys())
        structured_mode = changes.pop('structured_output_mode', None) or existing.structured_output_mode
        completion_transport = changes.pop('completion_transport', None) or existing.completion_transport
        self._check_response_options(structured_mode, completion_transport,
            changes.get('supports_streaming') if changes.get('supports_streaming') is not None else existing.supports_streaming)

        allowed = {
            "model_name", "display_name", "context_window", "max_output_tokens",
            "supports_structured", "supports_streaming", "supports_embedding",
            "embedding_dimensions", "price_input_per_1m", "price_output_per_1m",
            "enabled",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ModelConfigError(f"不支持修改的字段：{sorted(unknown)}")

        # 改 wire ID 必须同步改 model_name，否则两列漂移。
        new_wire = identity_changes.get("wire_model_id")
        if new_wire is not None:
            new_wire = str(new_wire).strip()
            if not new_wire:
                raise ModelConfigError("模型 ID 不能为空。")
            identity_changes["wire_model_id"] = new_wire
            explicit_name = changes.get("model_name")
            if explicit_name is not None and explicit_name != new_wire:
                raise ModelConfigError(
                    f"model_name（{explicit_name}）必须与 wire_model_id（{new_wire}）相同。"
                )
            changes["model_name"] = new_wire

        updates = {
            key: (int(value) if isinstance(value, bool) else value)
            for key, value in changes.items()
            if value is not None or key in {"display_name", "max_output_tokens",
                                            "embedding_dimensions",
                                            "price_input_per_1m", "price_output_per_1m"}
        }
        if not updates and not identity_changes and not extra_body_given and not response_given:
            return existing, None

        dimension_change: EmbeddingDimensionChange | None = None
        new_dimensions = changes.get("embedding_dimensions")
        dimensions_changed = (
            "embedding_dimensions" in changes
            and new_dimensions != existing.embedding_dimensions
        )

        now = _utcnow_iso()
        updates["updated_at"] = now

        with self._db.transaction():
            if len(updates) > 1:  # 除 updated_at 之外还有真实变更
                if "model_name" in updates:
                    self._require_unique_model_name(
                        existing.provider_id, str(updates["model_name"]), model_config_id
                    )
                assignments = ", ".join(f"{column} = ?" for column in updates)
                self._db.execute(
                    f"UPDATE model_configs SET {assignments} WHERE model_config_id = ?",
                    [*updates.values(), model_config_id],
                )

            if identity_changes:
                # 013 之前建的配置可能还没有身份行（正常情况下 013 已回填，
                # 但外部直接写库的场景要兜住），所以用 upsert 而不是 UPDATE。
                self._db.execute(
                    """
                    INSERT INTO model_config_identity
                        (model_config_id, wire_model_id, discovered_from, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(model_config_id) DO UPDATE SET
                        wire_model_id   = excluded.wire_model_id,
                        discovered_from = excluded.discovered_from,
                        updated_at      = excluded.updated_at
                    """,
                    (
                        model_config_id,
                        identity_changes.get("wire_model_id", existing.wire_model_id),
                        DiscoveredFrom(
                            identity_changes.get("discovered_from", existing.discovered_from)
                        ).value,
                        now,
                    ),
                )

            if extra_body_given:
                if new_extra_body is None:
                    self._db.execute(
                        "DELETE FROM model_request_options WHERE model_config_id = ?",
                        (model_config_id,),
                    )
                else:
                    self._write_extra_body(model_config_id, new_extra_body, now)
            if response_given:
                self._write_response_options(model_config_id, structured_mode, completion_transport, now)

            if dimensions_changed:
                enqueued = self._enqueue_vector_rebuild(model_config_id)
                dimension_change = EmbeddingDimensionChange(
                    model_config_id=model_config_id,
                    old_dimensions=existing.embedding_dimensions,
                    new_dimensions=new_dimensions,
                    rebuild_tasks_enqueued=enqueued,
                )

        stored = self.get_model_config(model_config_id)
        if stored is None:
            raise ModelConfigError("修改模型配置后回读失败。")

        if dimension_change is not None:
            logger.warning(
                "模型配置 %s 的 embedding 维度由 %s 变为 %s，已排入 %s 个向量索引重建任务",
                model_config_id, dimension_change.old_dimensions,
                dimension_change.new_dimensions, dimension_change.rebuild_tasks_enqueued,
            )

        return stored, dimension_change

    @staticmethod
    def _check_response_options(mode, transport, supports_streaming):
        if mode not in {'json_schema', 'json_object'} or transport not in {'default', 'stream'}:
            raise ModelConfigError('结构化格式或完整回复接收方式无效。')
        if transport == 'stream' and not supports_streaming:
            raise ModelConfigError('使用流式接收完整回复前，请先确认模型支持流式输出。')

    def _write_response_options(self, model_config_id, mode, transport, now):
        self._db.execute('''INSERT INTO model_response_options
            (model_config_id, structured_output_mode, completion_transport, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(model_config_id) DO UPDATE SET structured_output_mode=excluded.structured_output_mode,
                completion_transport=excluded.completion_transport, updated_at=excluded.updated_at''',
            (model_config_id, mode, transport, now))

    def _write_extra_body(
        self, model_config_id: str, extra_body: dict[str, Any], now: str
    ) -> None:
        self._db.execute(
            """
            INSERT INTO model_request_options (model_config_id, extra_body, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(model_config_id) DO UPDATE SET
                extra_body = excluded.extra_body,
                updated_at = excluded.updated_at
            """,
            (model_config_id, json.dumps(extra_body, ensure_ascii=False, sort_keys=True), now),
        )

    def _enqueue_vector_rebuild(self, model_config_id: str) -> int:
        """embedding 维度变化后，把全部可向量化内容排入重建队列。

        规格 3.4 + 16 章第 7 项：向量库只是派生索引，
        维度变了就整体重建。这里只排队，实际重建由后台 worker 做（Phase 9）。
        """
        now = _utcnow_iso()
        rows: list[tuple[Any, ...]] = []

        # 已提交的章节
        for row in self._db.query_all(
            "SELECT project_id, chapter_id FROM active_chapters WHERE status = 'committed'"
        ):
            rows.append((_new_id(), row["project_id"], "chapter", row["chapter_id"],
                         "upsert", "pending", now, now))

        # Canon 资产
        for row in self._db.query_all(
            "SELECT project_id, asset_id FROM bible_assets WHERE status = 'canon'"
        ):
            rows.append((_new_id(), row["project_id"], "bible_asset", row["asset_id"],
                         "upsert", "pending", now, now))

        # 启用的 Lorebook 条目
        for row in self._db.query_all(
            "SELECT project_id, entry_id FROM lorebook_entries WHERE enabled = 1"
        ):
            rows.append((_new_id(), row["project_id"], "lorebook", row["entry_id"],
                         "upsert", "pending", now, now))

        if not rows:
            return 0

        self._db.execute_many(
            """
            INSERT INTO vector_outbox
                (outbox_id, project_id, source_type, source_id, operation,
                 status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        return len(rows)

    def delete_model_config(self, model_config_id: str) -> None:
        existing = self.get_model_config(model_config_id)
        if existing is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在。")

        with self._db.transaction():
            self._db.execute(
                "DELETE FROM model_configs WHERE model_config_id = ?", (model_config_id,)
            )
        logger.info("已删除模型配置 %s", model_config_id)

    def get_model_config(self, model_config_id: str) -> ModelConfig | None:
        row = self._db.query_one(
            f"{MODEL_CONFIG_SELECT_SQL} WHERE mc.model_config_id = ?",
            (model_config_id,),
        )
        return _row_to_model_config(row) if row else None

    def list_model_configs(self, *, provider_id: str | None = None) -> list[ModelConfig]:
        if provider_id is None:
            rows = self._db.query_all(f"{MODEL_CONFIG_SELECT_SQL} ORDER BY mc.created_at")
        else:
            rows = self._db.query_all(
                f"{MODEL_CONFIG_SELECT_SQL} WHERE mc.provider_id = ? ORDER BY mc.created_at",
                (provider_id,),
            )
        return [_row_to_model_config(row) for row in rows]

    def load_resolved_model(self, model_config_id: str) -> ResolvedModel | None:
        """按 id 取「可直接用于调用」的模型信息，含其 Provider。

        只返回 enabled 的模型且其 Provider 也 enabled 的组合，查不到返回 None
        （调用方决定这是「没配」还是「配了但坏了」——语义区分在 ModelResolver）。

        ModelResolver 走这个方法而不是自己写 JOIN：013 之后读模型配置要联
        identity 副表，散落的 SQL 会漏。
        """
        row = self._db.query_one(
            f"""
            {RESOLVED_MODEL_SELECT_SQL}
            WHERE mc.model_config_id = ? AND mc.enabled = 1 AND mp.enabled = 1
            """,
            (model_config_id,),
        )
        return _row_to_resolved_model(row) if row else None

    def count_model_configs(self, provider_id: str) -> int:
        """某 Provider 下的模型配置数量。供 ProviderView 显示。"""
        return int(
            self._db.query_scalar(
                "SELECT COUNT(*) FROM model_configs WHERE provider_id = ?",
                (provider_id,),
            )
            or 0
        )

    def list_enabled_model_configs(self, provider_id: str) -> list[ModelConfig]:
        """某 Provider 下所有启用的模型配置。

        「一个 Key 多模型」的读取入口：不再有「只取第一个 enabled」的行为，
        调用方拿到全部并自行选择。
        """
        rows = self._db.query_all(
            f"""
            {MODEL_CONFIG_SELECT_SQL}
            WHERE mc.provider_id = ? AND mc.enabled = 1
            ORDER BY mc.created_at
            """,
            (provider_id,),
        )
        return [_row_to_model_config(row) for row in rows]

    # ========================================================================
    # 绑定
    # ========================================================================

    def bind_capability_slot(
        self,
        slot: CapabilitySlot,
        *,
        model_config_id: str | None,
        context_budget: int | None = None,
    ) -> None:
        """绑定能力槽位到模型（规格 26.1 `PUT /api/capability-bindings/{slot}`）。

        `model_config_id=None` 表示解除绑定。解除后相关功能必须被阻断
        并提示用户配置，不得回退到任何内置模型（规格 3.2）。

        ## embedding 槽位的硬拦为什么放在这一层

        `capability_bindings` 有两个写入口：这里（通用槽位端点，「任务分配」页
        的九个下拉都走它）与 `services/memory_service.bind_embedding_model`
        （记忆系统页，它还要管向量索引）。后者一直会拒绝没勾
        「支持 embedding」的模型并返回 409，前者原先只检查「模型存在」——
        于是同一个聊天模型走记忆系统页被拒、走任务分配页能绑上。

        这个洞的症状是延迟的：`ModelResolver` 解析得出来（模型存在且启用），
        请求打到上游才发现端点不对，或者更糟——检索悄悄什么都找不到。
        memory_service 里那条注释说的就是这件事：「错误会在几十章之后表现为
        『检索不到东西』」。所以校验下沉到这个咽喉点，两条路都过同一道闸。
        """
        if model_config_id is not None:
            config = self.get_model_config(model_config_id)
            if config is None:
                raise ModelConfigError(f"模型配置 {model_config_id} 不存在，无法绑定。")
            if slot is CapabilitySlot.EMBEDDING and not config.supports_embedding:
                # 文案与 memory_service 那条保持一致：同一件事在两个入口
                # 说两句不同的话，用户会以为是两种不同的问题。
                raise ModelConfigError(
                    f"模型「{config.wire_model_id}」没有勾选「支持 embedding」，"
                    "不能绑定到向量检索。请确认这是一个 embedding 模型。"
                )

        with self._db.transaction():
            affected = self._db.execute(
                """
                UPDATE capability_bindings
                SET model_config_id = ?, context_budget = ?, updated_at = ?
                WHERE capability_slot = ?
                """,
                (model_config_id, context_budget, _utcnow_iso(), slot.value),
            )

        if affected == 0:
            # 槽位行由 003 迁移预置。缺行说明迁移没跑或被人删了。
            raise ModelConfigError(
                f"能力槽位 {slot.value} 在数据库中不存在。"
                "请确认数据库迁移已执行（003_seed_agents.sql 会预置 9 个槽位）。"
            )

        logger.info(
            "能力槽位 %s 已%s",
            slot.value,
            f"绑定到模型配置 {model_config_id}" if model_config_id else "解除绑定",
        )

    # ------------------------------------------------------------------
    # 能力槽位的备用候选（迁移 015）
    #
    # 这些方法**不参与模型解析**。`ModelResolver` 一行不改——候选只给
    # 「主模型调用失败时弹确认」那个闸门看。自动降级会让不同章节被不同模型
    # 写而用户不知情，几十章后表现为文风漂移且极难追查。
    # ------------------------------------------------------------------

    def list_fallbacks(self, slot: CapabilitySlot) -> list[dict[str, Any]]:
        """某个槽位的备用候选，按优先级。

        wire ID 必须经 `model_config_identity` 取（迁移 013 把它拆到了副表）。
        直接读 `model_configs.model_name` 会在用户改过 wire ID 后拿到旧值——
        那正是本轮 503 故障的根因。
        """
        rows = self._db.query_all(
            """
            SELECT f.fallback_id, f.capability_slot, f.model_config_id,
                   f.priority, f.note, f.created_at, f.updated_at,
                   mc.display_name, mc.enabled, mc.provider_id,
                   COALESCE(mci.wire_model_id, mc.model_name) AS wire_model_id,
                   mp.display_name AS provider_display_name
            FROM capability_fallbacks AS f
            JOIN model_configs AS mc ON mc.model_config_id = f.model_config_id
            LEFT JOIN model_config_identity AS mci
                   ON mci.model_config_id = mc.model_config_id
            JOIN model_providers AS mp ON mp.provider_id = mc.provider_id
            WHERE f.capability_slot = ?
            ORDER BY f.priority, f.rowid
            """,
            (slot.value,),
        )
        return [dict(row) for row in rows]

    def get_fallback(self, fallback_id: str) -> dict[str, Any] | None:
        row = self._db.query_one(
            "SELECT * FROM capability_fallbacks WHERE fallback_id = ?", (fallback_id,)
        )
        return dict(row) if row else None

    def add_fallback(
        self, slot: CapabilitySlot, *, model_config_id: str, note: str | None = None
    ) -> str:
        """给槽位追加一个备用候选。返回 fallback_id。"""
        if self.get_model_config(model_config_id) is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在，无法登记为备用。")

        primary = self._db.query_scalar(
            "SELECT model_config_id FROM capability_bindings WHERE capability_slot = ?",
            (slot.value,),
        )
        if primary == model_config_id:
            # 主模型自己不能当自己的备用：失败时给出的选项应该是「换成别的」。
            raise ModelConfigError(
                "这个模型已经是该槽位的主模型，不能同时登记为它自己的备用。"
            )
        if self._db.query_scalar(
            "SELECT fallback_id FROM capability_fallbacks "
            "WHERE capability_slot = ? AND model_config_id = ?",
            (slot.value, model_config_id),
        ):
            raise ModelConfigError("这个模型已经是该槽位的备用候选，不必重复登记。")

        now = _utcnow_iso()
        fallback_id = _new_id()
        with self._db.transaction():
            next_priority = self._db.query_scalar(
                "SELECT COALESCE(MAX(priority), 0) + 1 FROM capability_fallbacks "
                "WHERE capability_slot = ?",
                (slot.value,),
            ) or 1
            self._db.execute(
                """
                INSERT INTO capability_fallbacks
                    (fallback_id, capability_slot, model_config_id, priority, note,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (fallback_id, slot.value, model_config_id, int(next_priority),
                 (note or "").strip() or None, now, now),
            )
        logger.info("能力槽位 %s 新增备用候选 %s", slot.value, model_config_id)
        return fallback_id

    def move_fallback(self, fallback_id: str, priority: int) -> CapabilitySlot:
        """改一个候选的优先级。返回它所属的槽位。"""
        row = self.get_fallback(fallback_id)
        if row is None:
            raise ModelConfigError(f"备用候选 {fallback_id} 不存在。")
        slot = CapabilitySlot(row["capability_slot"])
        with self._db.transaction():
            self._db.execute(
                "UPDATE capability_fallbacks SET priority = ?, updated_at = ? "
                "WHERE fallback_id = ?",
                (max(1, priority), _utcnow_iso(), fallback_id),
            )
            self._renumber_fallbacks(slot, moved=fallback_id)
        return slot

    def remove_fallback(self, fallback_id: str) -> CapabilitySlot:
        row = self.get_fallback(fallback_id)
        if row is None:
            raise ModelConfigError(f"备用候选 {fallback_id} 不存在。")
        slot = CapabilitySlot(row["capability_slot"])
        with self._db.transaction():
            self._db.execute(
                "DELETE FROM capability_fallbacks WHERE fallback_id = ?", (fallback_id,)
            )
            self._renumber_fallbacks(slot)
        return slot

    def _renumber_fallbacks(
        self, slot: CapabilitySlot, *, moved: str | None = None
    ) -> None:
        """把优先级归一化成 1..n。必须在事务内调用。

        `priority` 没有唯一约束（见迁移 015），所以插入或移动后可能重复。
        `moved` 是刚被移动的那一条：同优先级时它排在前面，
        否则「往上移一位」会因为 rowid 更大而看不出效果。
        """
        rows = self._db.query_all(
            "SELECT fallback_id, priority, rowid FROM capability_fallbacks "
            "WHERE capability_slot = ? ORDER BY priority, rowid",
            (slot.value,),
        )
        ordered = sorted(
            rows,
            key=lambda row: (
                int(row["priority"]),
                0 if moved is not None and row["fallback_id"] == moved else 1,
                int(row["rowid"]),
            ),
        )
        for index, row in enumerate(ordered, start=1):
            if int(row["priority"]) != index:
                self._db.execute(
                    "UPDATE capability_fallbacks SET priority = ? WHERE fallback_id = ?",
                    (index, row["fallback_id"]),
                )

    def bind_agent_model(self, agent_id: str, *, model_config_id: str | None) -> None:
        """Agent 级模型覆盖（规格 26.1 `PUT /api/agents/{agent_id}/binding`）。

        `model_config_id=None` 表示清除覆盖，回落到能力槽位绑定。
        """
        agent_row = self._db.query_one(
            "SELECT agent_id, allow_user_override FROM agents WHERE agent_id = ?", (agent_id,)
        )
        if agent_row is None:
            raise ModelConfigError(
                f"Agent {agent_id} 不存在。合法的 agent_id 见规格第 27 章命名表。"
            )
        # 未实现的 Agent 不接受新的覆盖：编排图不调用它，绑了也不会生效，
        # 接受下来只会让用户以为配好了。清除（None）仍然放行——库里已有的
        # 绑定是用户当初的选择，不替他删，但要给他删掉的路。
        if model_config_id is not None and not is_implemented(agent_id):
            raise ModelConfigError(
                f"Agent {agent_id} 尚未实现，编排图不会调用它，单独绑定模型不会生效。"
                "需要改模型请在它所属的能力槽位上改。"
            )
        if not agent_row["allow_user_override"] and model_config_id is not None:
            raise ModelConfigError(
                f"Agent {agent_id} 不允许用户覆盖模型（allow_user_override=0）。"
            )

        if model_config_id is not None and self.get_model_config(model_config_id) is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在，无法绑定。")

        now = _utcnow_iso()
        with self._db.transaction():
            if model_config_id is None:
                self._db.execute(
                    "DELETE FROM agent_model_bindings WHERE agent_id = ?", (agent_id,)
                )
            else:
                self._db.execute(
                    """
                    INSERT OR REPLACE INTO agent_model_bindings
                        (agent_id, model_config_id, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (agent_id, model_config_id, now),
                )

        logger.info(
            "Agent %s 的模型覆盖已%s",
            agent_id,
            f"设为 {model_config_id}" if model_config_id else "清除",
        )

    def update_agent_limits(
        self,
        agent_id: str,
        *,
        max_cost: float | None = None,
        max_retries: int | None = None,
        clear_max_cost: bool = False,
    ) -> dict[str, float | int | None]:
        """改单个 Agent 的运行限制（`agents.max_cost` / `max_retries`，规格 3.3）。

        ## 为什么需要这条写入路径

        这两列从迁移 001 起就存在，但 `003_seed_agents.sql` 不写它们，也没有
        任何接口能改。于是 `max_cost` 对全部 31 个 Agent 恒为 NULL，
        `BaseAgent` 里那道成本闸门**永远不可能触发**——代码是真的，只是
        用户没有任何办法把值填进去。这类「存了但没接线」的缺陷不会报错，
        只会让用户以为自己设了防线。

        ## 为什么清空要用单独的开关

        `max_cost=None` 有两种意思：「这次不改」与「取消上限」。用同一个值
        表达两件事，取消上限就没法通过接口做到——而「以为取消了实际还在」
        比「没有上限」更糟。`max_retries` 不需要这个开关：它 NOT NULL，
        没有「取消」这个状态。

        Returns:
            改完之后的两个值，供接口回显。不回显请求里的值：真正生效的是
            库里的，两者不一致时（比如夹过边界）用户该看到后者。
        """
        row = self._db.query_one(
            "SELECT agent_id FROM agents WHERE agent_id = ?", (agent_id,)
        )
        if row is None:
            raise ModelConfigError(
                f"Agent {agent_id} 不存在。合法的 agent_id 见规格第 27 章命名表。"
            )

        if max_cost is not None and clear_max_cost:
            raise ModelConfigError(
                "不能同时给出成本上限又要求清空。请二选一。"
            )
        if max_cost is not None and max_cost <= 0:
            raise ModelConfigError(
                "成本上限必须大于 0。要取消上限请改用清空，而不是填 0——"
                "填 0 意味着「一分钱都不许花」，那不是上限而是禁用。"
            )
        if max_retries is not None and max_retries < 1:
            raise ModelConfigError(
                "总尝试次数至少为 1：0 意味着一次都不许调用，那不是重试策略"
                "而是禁用，本表没有表达禁用的意图。"
            )

        assignments: list[str] = []
        params: list[object] = []
        if clear_max_cost:
            assignments.append("max_cost = NULL")
        elif max_cost is not None:
            assignments.append("max_cost = ?")
            params.append(float(max_cost))
        if max_retries is not None:
            assignments.append("max_retries = ?")
            params.append(int(max_retries))

        if assignments:
            params.append(agent_id)
            with self._db.transaction():
                self._db.execute(
                    f"UPDATE agents SET {', '.join(assignments)} WHERE agent_id = ?",
                    tuple(params),
                )
            logger.info("Agent %s 的运行限制已更新：%s", agent_id, ", ".join(assignments))

        current = self._db.query_one(
            "SELECT max_cost, max_retries FROM agents WHERE agent_id = ?", (agent_id,)
        )
        assert current is not None  # 上面已确认存在，且本方法不删行
        return {
            "max_cost": None if current["max_cost"] is None else float(current["max_cost"]),
            "max_retries": int(current["max_retries"]),
        }

    def set_run_override(
        self, *, job_id: str, agent_id: str, model_config_id: str
    ) -> str:
        """为单次任务临时指定模型（规格 3.2 优先级第 1 级）。"""
        if self.get_model_config(model_config_id) is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在。")

        override_id = _new_id()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT OR REPLACE INTO agent_run_overrides
                    (override_id, job_id, agent_id, model_config_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (override_id, job_id, agent_id, model_config_id, _utcnow_iso()),
            )
        return override_id

    # ========================================================================
    # 模型发现缓存（迁移 013）
    # ========================================================================

    def replace_model_listings(
        self, provider_id: str, entries: list[tuple[str, str | None]]
    ) -> int:
        """整体替换某 Provider 的模型列表缓存。

        Args:
            entries: [(wire_model_id, owned_by), ...]，顺序即上游返回顺序。

        Returns:
            写入的条数。

        整体替换而非增量合并：上游下架了某个模型时，增量合并会让它永远留在
        列表里，用户选到一个已经不存在的模型 —— 又回到 503 那类故障。
        """
        now = _utcnow_iso()
        with self._db.transaction():
            self._db.execute(
                "DELETE FROM provider_model_listings WHERE provider_id = ?",
                (provider_id,),
            )
            if entries:
                self._db.execute_many(
                    """
                    INSERT INTO provider_model_listings
                        (listing_id, provider_id, wire_model_id, owned_by,
                         raw_index, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (_new_id(), provider_id, wire, owned_by, index, now)
                        for index, (wire, owned_by) in enumerate(entries)
                    ],
                )
        logger.info("Provider %s 的模型列表缓存已更新，%s 条", provider_id, len(entries))
        return len(entries)

    def list_model_listings(self, provider_id: str) -> list[dict[str, Any]]:
        """读某 Provider 的模型列表缓存。纯读库，不发网络请求。"""
        rows = self._db.query_all(
            """
            SELECT wire_model_id, owned_by, raw_index, fetched_at
            FROM provider_model_listings
            WHERE provider_id = ?
            ORDER BY raw_index
            """,
            (provider_id,),
        )
        return [
            {
                "wire_model_id": row["wire_model_id"],
                "owned_by": row["owned_by"],
                "raw_index": row["raw_index"],
                "fetched_at": row["fetched_at"],
            }
            for row in rows
        ]

    def configured_wire_ids(self, provider_id: str) -> set[str]:
        """某 Provider 下已建过配置的 wire ID 集合。UI 用它在列表里去重。"""
        rows = self._db.query_all(
            f"{MODEL_CONFIG_SELECT_SQL} WHERE mc.provider_id = ?",
            (provider_id,),
        )
        return {row["wire_model_id"] for row in rows}

    # ========================================================================
    # 连接测试结果
    # ========================================================================

    def record_test_result(
        self,
        *,
        provider_id: str,
        model_config_id: str | None,
        success: bool,
        latency_ms: int | None = None,
        request_url: str | None = None,
        http_status: int | None = None,
        error_type: str | None = None,
        error_detail: str | None = None,
    ) -> str:
        """记录连接测试结果（规格 3.5 `model_test_results`）。

        `request_url` 必须记录：规格 25.1.1 第 5 条要求 404 时能给出
        实际请求 URL，这是一类高频误诊来源。
        """
        test_id = _new_id()
        with self._db.transaction():
            self._db.execute(
                """
                INSERT INTO model_test_results
                    (test_id, provider_id, model_config_id, success, latency_ms,
                     request_url, http_status, error_type, error_detail, tested_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (test_id, provider_id, model_config_id, int(success), latency_ms,
                 request_url, http_status, error_type, error_detail, _utcnow_iso()),
            )
        return test_id


# ============================================================================
# 行转换
# ============================================================================


def _row_to_provider(row: Any) -> ProviderConfig:
    return ProviderConfig(
        provider_id=row["provider_id"],
        display_name=row["display_name"],
        provider_type=ProviderType(row["provider_type"]),
        base_url=row["base_url"],
        api_key_ref=row["api_key_ref"],
        api_key_last4=row["api_key_last4"],
        enabled=bool(row["enabled"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_resolved_model(row: Any) -> ResolvedModel:
    """把 RESOLVED_MODEL_SELECT_SQL 的一行转成 ResolvedModel。

    放在本模块而非 resolver.py：这样「SQL 投影」与「行转换」始终成对，
    改投影时不会漏改转换。
    """
    return ResolvedModel(
        model_config_id=row["model_config_id"],
        model_name=row["model_name"],
        wire_model_id=row["wire_model_id"],
        provider_id=row["provider_id"],
        provider_type=ProviderType(row["provider_type"]),
        base_url=row["base_url"],
        api_key_ref=row["api_key_ref"],
        context_window=row["context_window"],
        max_output_tokens=row["max_output_tokens"],
        supports_structured=bool(row["supports_structured"]),
        supports_streaming=bool(row["supports_streaming"]),
        supports_embedding=bool(row["supports_embedding"]),
        embedding_dimensions=row["embedding_dimensions"],
        price_input_per_1m=row["price_input_per_1m"],
        price_output_per_1m=row["price_output_per_1m"],
        extra_body=_parse_extra_body(row),
        structured_output_mode=row['structured_output_mode'],
        completion_transport=row['completion_transport'],
    )


def _checked_extra_body(value: Any) -> dict[str, Any] | None:
    """store 也是公开入口（测试、导入会直调），校验不能只放在 API 层。"""
    try:
        return validate_extra_body(value)
    except ValueError as exc:
        raise ModelConfigError(str(exc)) from exc


def _parse_extra_body(row: Any) -> dict[str, Any] | None:
    """副表里存的 JSON 文本转回对象。

    解析失败（有人直接改了库）按未填处理并记一条日志，而不是让读模型配置
    整体 500——那会让模型设置页打不开，连改正它的入口都没有。
    """
    # 直接取列、不做「列不存在就当没填」的兜底：两个标准投影都带这一列，
    # 缺列说明有人绕开了投影自己写 SQL——那应当当场报错，而不是让参数
    # 静默失效、上游照旧返回空内容。
    raw = row["extra_body"]
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        logger.warning("模型配置 %s 的额外请求参数不是合法 JSON，已忽略", row["model_config_id"])
        return None
    return value if isinstance(value, dict) and value else None


def _row_to_model_config(row: Any) -> ModelConfig:
    return ModelConfig(
        model_config_id=row["model_config_id"],
        provider_id=row["provider_id"],
        model_name=row["model_name"],
        wire_model_id=row["wire_model_id"],
        discovered_from=DiscoveredFrom(row["discovered_from"]),
        display_name=row["display_name"],
        context_window=row["context_window"],
        max_output_tokens=row["max_output_tokens"],
        supports_structured=bool(row["supports_structured"]),
        supports_streaming=bool(row["supports_streaming"]),
        supports_embedding=bool(row["supports_embedding"]),
        embedding_dimensions=row["embedding_dimensions"],
        price_input_per_1m=row["price_input_per_1m"],
        price_output_per_1m=row["price_output_per_1m"],
        enabled=bool(row["enabled"]),
        extra_body=_parse_extra_body(row),
        structured_output_mode=row['structured_output_mode'],
        completion_transport=row['completion_transport'],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )
