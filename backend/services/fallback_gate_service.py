"""备用模型确认闸门（迁移 015 的运行时那一半）。

## 这个闸门做什么

任务因模型调用失败而停下时，它回答两个问题：

1. **是哪个 Agent 失败的、失败在哪个节点** —— 答案已经记在 `agent_runs` 里，
   不必改工作流状态机去额外记一份。
2. **这个 Agent 的槽位登记了哪些备用候选** —— 用户选一个之后，写一条
   任务级模型覆盖（`agent_run_overrides`，规格 3.2 优先级第 1 级），
   再从检查点续跑。续跑会跳过已完成节点，只重跑失败那一个。

## 为什么不改 resolver、也不改状态机

`ModelResolver` 刻意不做 fallback。改它就等于自动降级——不同章节被不同模型
写而用户不知情，几十章后表现为文风漂移且极难追查。

这里走的是既有的第 1 级覆盖：**用户点了才写覆盖**，写完之后 resolver 按它
原本的规则解析，一行不改。重跑产生的新 `agent_runs` 行会记下实际用的模型，
所以「这一段是哪个模型写的」事后可查——这是「弹确认」这个设计能成立的前提，
不然它就退化成了心理安慰。

## 为什么只对 model_error 提供候选

四态里只有 `model_error`（调不通上游）换模型才可能有用。
`schema_error` 是模型回了东西但不合契约，换一个模型也可能同样不合——
但那属于 prompt 或契约问题，换模型是碰运气。`blocked` 是被前置条件拦下，
与模型无关。把这两种也提供候选，会把用户引向无穷重试。
"""

from __future__ import annotations

import logging
from typing import Any

from database.connection import Database
from database.model_config_store import ModelConfigError, ModelConfigStore
from schemas.model_config import CapabilitySlot

logger = logging.getLogger("novel_os.services.fallback_gate")


class FallbackGateError(RuntimeError):
    """可映射为 4xx 的闸门领域错误。面向用户的信息必须是中文（规格 23.1）。"""


class FallbackGateService:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._store = ModelConfigStore(db)

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def last_failure(self, job_id: str) -> dict[str, Any] | None:
        """这个任务最近一次未成功的调用。

        取 `agent_runs` 的最后一条非 ok 记录，而不是让工作流额外上报一份：
        那张表本来就为审计而存在，再记一份就有了两个可能不一致的真相。
        """
        row = self._db.query_one(
            """
            SELECT r.run_id, r.agent_id, r.node_name, r.capability_slot,
                   r.model_name, r.provider, r.status, r.error_type,
                   r.error_detail, r.retry_count, r.created_at,
                   a.agent_name
            FROM agent_runs AS r
            LEFT JOIN agents AS a ON a.agent_id = r.agent_id
            WHERE r.job_id = ? AND r.status != 'ok'
            ORDER BY r.created_at DESC, r.rowid DESC
            LIMIT 1
            """,
            (job_id,),
        )
        return dict(row) if row else None

    def offer(self, job_id: str, job_status: str) -> dict[str, Any]:
        """给这个任务组装一份「要不要换模型重试」的待确认信息。

        `can_retry` 为假时一定伴随 `message` 说清为什么。闸门最容易出的错
        不是取不到数，而是给出一个点了没用的按钮。
        """
        failure = self.last_failure(job_id)

        if failure is None:
            return self._nothing(
                job_id,
                "这个任务没有失败的模型调用记录。"
                "如果它停在失败状态，原因不是模型调不通——去创作日志里看具体哪一步。",
            )

        # 只有 model_error 换模型才可能有用。见模块文档。
        if failure["status"] != "model_error":
            label = {
                "schema_error": "模型返回的内容不合契约",
                "blocked": "调用被前置条件拦下",
            }.get(str(failure["status"]), str(failure["status"]))
            return self._nothing(
                job_id,
                f"上次失败是「{label}」，不是调不通上游，换模型未必有用。"
                "换模型只对「调用失败」这一种有意义。",
                failure=failure,
            )

        slot = CapabilitySlot(str(failure["capability_slot"]))
        candidates = [
            item for item in self._store.list_fallbacks(slot) if bool(item["enabled"])
        ]
        if not candidates:
            return self._nothing(
                job_id,
                f"槽位 {slot.value} 还没有登记可用的备用候选。"
                "到「模型与设置 → 备用策略」里登记之后，下次失败时这里就能选。",
                failure=failure,
            )

        # 终态任务不能续跑（executor 的终态守卫会拒绝），所以按钮不该可点。
        if job_status in {"completed", "cancelled"}:
            return self._nothing(
                job_id,
                f"任务已经是终态（{job_status}），不能续跑。",
                failure=failure,
                candidates=candidates,
            )
        if job_status != "failed":
            return self._nothing(
                job_id,
                f"任务当前状态是 {job_status}，只有失败任务可以换用备用模型。",
                failure=failure,
                candidates=candidates,
            )
        job = self._db.query_one('SELECT current_node FROM jobs WHERE job_id = ?', (job_id,))
        if job is not None and job['current_node'] and failure.get('node_name') != job['current_node']:
            return self._nothing(job_id, '最近的模型错误不属于当前失败节点，请查看任务日志。',
                                 failure=failure, candidates=candidates)

        return {
            "job_id": job_id,
            "can_retry": True,
            "failure": failure,
            "candidates": candidates,
            "message": (
                f"{failure.get('agent_name') or failure['agent_id']} 调用失败。"
                f"可以换成下面 {len(candidates)} 个候选之一重试这一个节点——"
                "换哪个由你决定，系统不会自己换。重试会记下实际用的模型。"
            ),
        }

    @staticmethod
    def _nothing(
        job_id: str,
        message: str,
        *,
        failure: dict[str, Any] | None = None,
        candidates: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return {
            "job_id": job_id,
            "can_retry": False,
            "failure": failure,
            "candidates": candidates or [],
            "message": message,
        }

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------

    def prepare_retry(self, job_id: str, fallback_id: str, *, validate_only: bool = False) -> dict[str, Any]:
        """写下任务级模型覆盖，返回这次要用的模型信息。

        **只写覆盖，不跑图。** 续跑由调用方接着调 executor 完成——
        把「改配置」与「跑起来」分成两步，是为了让写覆盖失败时不会留下
        一个已经在跑、但用的还是旧模型的任务。

        覆盖按 (job_id, agent_id) 唯一（`INSERT OR REPLACE`），所以连续换两次
        候选不会叠加，最后一次生效。
        """
        job = self._db.query_one('SELECT status, current_node FROM jobs WHERE job_id = ?', (job_id,))
        if job is None or job['status'] != 'failed':
            raise FallbackGateError('只有失败任务可以换用备用模型，请先读取任务的最新状态。')
        failure = self.last_failure(job_id)
        if failure is None:
            raise FallbackGateError("这个任务没有失败的模型调用记录，无从重试。")
        if failure["status"] != "model_error":
            raise FallbackGateError(
                "上次失败不是「调用失败」，换模型未必有用。"
                "换模型只对调不通上游这一种有意义。"
            )
        if job['current_node'] and failure.get('node_name') != job['current_node']:
            raise FallbackGateError('最近的模型错误不属于当前失败节点，不能借历史错误替换模型。')

        candidate = self._store.get_fallback(fallback_id)
        if candidate is None:
            raise FallbackGateError(f"备用候选 {fallback_id} 不存在。")

        slot = str(failure["capability_slot"])
        if str(candidate["capability_slot"]) != slot:
            # 跨槽位用错候选会让这次重试用上一个完全不相干的模型。
            raise FallbackGateError(
                f"这个候选属于槽位 {candidate['capability_slot']}，"
                f"而失败的调用在槽位 {slot}。两者必须一致。"
            )

        model = self._store.get_model_config(str(candidate["model_config_id"]))
        if model is None:
            raise FallbackGateError("这个候选指向的模型配置已经不存在了，请重新登记。")
        if not model.enabled:
            raise FallbackGateError(
                f"模型 {model.wire_model_id} 当前是停用状态，不能用它重试。"
                "先在「模型管理」里启用它。"
            )

        try:
            if not validate_only:
                self._store.set_run_override(
                    job_id=job_id,
                    agent_id=str(failure["agent_id"]),
                    model_config_id=model.model_config_id,
                )
        except ModelConfigError as exc:
            raise FallbackGateError(str(exc)) from exc

        if not validate_only:
            logger.info(
                "[fallback] job=%s agent=%s 用户选择改用 %s 重试",
                job_id, failure["agent_id"], model.wire_model_id,
            )
        return {
            "job_id": job_id,
            "agent_id": str(failure["agent_id"]),
            "node_name": failure.get("node_name"),
            "model_config_id": model.model_config_id,
            "wire_model_id": model.wire_model_id,
            "message": (
                f"已把这一次任务里 {failure.get('agent_name') or failure['agent_id']} "
                f"用的模型临时改为 {model.wire_model_id}，正在重跑失败的节点。"
                "这次运行会记进创作日志，可以事后核对实际用了哪个模型。"
            ),
        }


__all__ = ["FallbackGateError", "FallbackGateService"]
