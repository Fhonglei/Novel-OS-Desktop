"""Agent 运行审计的追加写入口。

它只记录运行事实，不参与 Canon 写入，故意不依赖 StateManager 或 Repository。
"""

from __future__ import annotations

from uuid import uuid4

from agents.envelope import AgentEnvelope
from database.connection import Database
from database.job_store import JobStore


class AgentRunAuditStore:
    """向既有 agent_runs 表追加一次最终 Agent 运行记录。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def usage_for_job(self, job_id: str) -> dict[str, float]:
        row = self._db.query_one(
            "SELECT COALESCE(SUM(input_tokens), 0) AS tokens_in, "
            "COALESCE(SUM(output_tokens), 0) AS tokens_out, "
            "COALESCE(SUM(cached_tokens), 0) AS cached_tokens, COALESCE(SUM(cost), 0) AS cost "
            "FROM agent_runs WHERE job_id = ?", (job_id,),
        )
        return dict(row)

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
            if envelope.job_id:
                JobStore(self._db).sync_audit_usage(envelope.job_id)
        return run_id
