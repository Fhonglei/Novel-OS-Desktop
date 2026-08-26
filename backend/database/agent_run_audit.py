"""Agent 运行审计的追加写入口。

它只记录运行事实，不参与 Canon 写入，故意不依赖 StateManager 或 Repository。
"""

from __future__ import annotations

from uuid import uuid4

from agents.envelope import AgentEnvelope
from database.connection import Database


class AgentRunAuditStore:
    """向既有 agent_runs 表追加一次最终 Agent 运行记录。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record(self, envelope: AgentEnvelope[object]) -> str:
        record = envelope.to_agent_run_dict()
        run_id = str(uuid4())
        record["run_id"] = run_id
        columns = ", ".join(record)
        placeholders = ", ".join(f":{key}" for key in record)
        with self._db.transaction():
            self._db.execute(
                f"INSERT INTO agent_runs ({columns}) VALUES ({placeholders})", record
            )
        return run_id
