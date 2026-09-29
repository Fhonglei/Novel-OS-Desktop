"""Agent 注册表与模型绑定的只读访问。

从原 `database/repositories.py` 按领域拆出，行为不变；设计约束见包的 `__init__.py`。
"""

from __future__ import annotations

from typing import Any

from database.connection import Database


class AgentRepository:
    """Agent 注册表与模型绑定的只读访问（规格 3.2、3.5）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, agent_id: str) -> dict[str, Any] | None:
        row = self._db.query_one("SELECT * FROM agents WHERE agent_id = ?", (agent_id,))
        return dict(row) if row else None

    def list_all(self) -> list[dict[str, Any]]:
        rows = self._db.query_all("SELECT * FROM agents ORDER BY agent_group, agent_id")
        return [dict(row) for row in rows]

    def list_capability_bindings(self) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            """
            SELECT cb.capability_slot, cb.model_config_id, cb.context_budget,
                   mc.model_name, mc.provider_id, mp.display_name AS provider_name
            FROM capability_bindings AS cb
            LEFT JOIN model_configs AS mc ON mc.model_config_id = cb.model_config_id
            LEFT JOIN model_providers AS mp ON mp.provider_id = mc.provider_id
            ORDER BY cb.capability_slot
            """
        )
        return [dict(row) for row in rows]

    def list_unbound_slots(self) -> list[str]:
        """未绑定模型的槽位。

        规格 18.5：未绑定必需槽位时相关功能按钮置灰并提示需要先配置，
        不得静默失败或回退到任何内置模型。`GET /api/readiness` 用这个。
        """
        rows = self._db.query_all(
            "SELECT capability_slot FROM capability_bindings WHERE model_config_id IS NULL"
        )
        return [row["capability_slot"] for row in rows]
