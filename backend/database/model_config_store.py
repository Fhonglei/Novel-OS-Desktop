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

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from database.connection import Database
from providers.base import normalize_base_url
from schemas.model_config import (
    CapabilitySlot,
    ModelConfig,
    ProviderConfig,
    ProviderType,
)

logger = logging.getLogger("novel_os.model_config_store")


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
        display_name: str | None = None,
        max_output_tokens: int | None = None,
        supports_structured: bool = False,
        supports_streaming: bool = False,
        supports_embedding: bool = False,
        embedding_dimensions: int | None = None,
        price_input_per_1m: float | None = None,
        price_output_per_1m: float | None = None,
        enabled: bool = True,
    ) -> ModelConfig:
        """新增模型配置（规格 26.1 `POST /api/models`）。"""
        if self.get_provider(provider_id) is None:
            raise ModelConfigError(
                f"Provider {provider_id} 不存在，无法为其添加模型配置。"
            )

        model_config_id = _new_id()
        now = _utcnow_iso()

        with self._db.transaction():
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

        stored = self.get_model_config(model_config_id)
        if stored is None:
            raise ModelConfigError("新增模型配置后回读失败。")

        logger.info(
            "已新增模型配置 %s，Provider %s，上下文 %s",
            model_config_id, provider_id, context_window,
        )
        return stored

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

        allowed = {
            "model_name", "display_name", "context_window", "max_output_tokens",
            "supports_structured", "supports_streaming", "supports_embedding",
            "embedding_dimensions", "price_input_per_1m", "price_output_per_1m",
            "enabled",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ModelConfigError(f"不支持修改的字段：{sorted(unknown)}")

        updates = {
            key: (int(value) if isinstance(value, bool) else value)
            for key, value in changes.items()
            if value is not None or key in {"display_name", "max_output_tokens",
                                            "embedding_dimensions",
                                            "price_input_per_1m", "price_output_per_1m"}
        }
        if not updates:
            return existing, None

        dimension_change: EmbeddingDimensionChange | None = None
        new_dimensions = changes.get("embedding_dimensions")
        dimensions_changed = (
            "embedding_dimensions" in changes
            and new_dimensions != existing.embedding_dimensions
        )

        updates["updated_at"] = _utcnow_iso()
        assignments = ", ".join(f"{column} = ?" for column in updates)

        with self._db.transaction():
            self._db.execute(
                f"UPDATE model_configs SET {assignments} WHERE model_config_id = ?",
                [*updates.values(), model_config_id],
            )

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

    def _enqueue_vector_rebuild(self, model_config_id: str) -> int:
        """embedding 维度变化后，把全部可向量化内容排入重建队列。

        规格 3.4 + 16 章第 7 项：向量库只是派生索引，
        维度变了就整体重建。这里只排队，实际重建由后台 worker 做（Phase 9）。
        """
        now = _utcnow_iso()
        rows: list[tuple[Any, ...]] = []

        # 已提交的章节
        for row in self._db.query_all(
            "SELECT project_id, chapter_id FROM chapters WHERE status = 'committed'"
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
            "SELECT * FROM model_configs WHERE model_config_id = ?", (model_config_id,)
        )
        return _row_to_model_config(row) if row else None

    def list_model_configs(self, *, provider_id: str | None = None) -> list[ModelConfig]:
        if provider_id is None:
            rows = self._db.query_all("SELECT * FROM model_configs ORDER BY created_at")
        else:
            rows = self._db.query_all(
                "SELECT * FROM model_configs WHERE provider_id = ? ORDER BY created_at",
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
        """
        if model_config_id is not None and self.get_model_config(model_config_id) is None:
            raise ModelConfigError(f"模型配置 {model_config_id} 不存在，无法绑定。")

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


def _row_to_model_config(row: Any) -> ModelConfig:
    return ModelConfig(
        model_config_id=row["model_config_id"],
        provider_id=row["provider_id"],
        model_name=row["model_name"],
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
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )
