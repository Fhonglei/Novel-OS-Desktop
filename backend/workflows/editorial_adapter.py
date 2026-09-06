"""Editorial Review Crew 的 workflow 端口适配。"""

from __future__ import annotations

import json
import logging
from typing import Any

from schemas.writing import Finding
from workflows.crews.editorial_review_crew import build_editorial_review_crew
from workflows.ports import ContextPacketBridgePort, WorkflowDomainError

logger = logging.getLogger(__name__)


class EditorialReviewCrewAdapter:
    """把三视角审校收敛为单一 Editorial Review Crew 调用。

    ## 为什么这里要解析 ContextPacket

    三个成员的 backstory 都写着「只依据注入的正文和 ContextPacket」，而节点
    传下来的 `context` 里只有 `context_packet_id`——一个字符串。Crew 构造时
    对整个 context 做 `json.dumps`，于是模型收到的是那串 id，不是包的内容。

    后果不是「审校变弱」，是**提示词对模型说了假话**：它被告知手里有 Canon，
    实际没有，而 `Finding.category` 允许 `redline` / `fact` / `character` /
    `naming`——全是必须有 Canon 才判得了的类别。一个被要求查事实一致性、
    手里却没有事实的审校者，只能凭空编。规格 11.2 第 1 项要求红线「永远注入，
    不可裁剪」，这条路径上它一次都没注入过。

    （红线本身仍有专门的红线检测 Agent 把关，走 `AgentCheckerAdapter`，
    那条路一直是对的。所以这不是「红线失守」，是这三个成员在无据判断。）

    解析放在适配器而不是 Crew 里：`backend/workflows/crews/` 不得访问数据库
    （架构红线，`test_architecture_guards.py` 静态强制）。Crew 只接纯数据，
    取包由适配器做——`AgentReviewerAdapter` 已经是这个形状，照它对齐。

    ## 已知缺口：这条链不进 `agent_runs`

    与 `PlanningCrewAdapter` 同一个：Crew 走 `kickoff()`，拿不到
    `AgentEnvelope`，所以三个成员的调用都不进 `agent_runs`，那部分花费在成本
    统计里不存在。补它要先定「聚合 usage 怎么归属到成员」的规则，见
    `workflows/adapters.py::PlanningCrewAdapter` 文档里那一节。
    """

    def __init__(
        self,
        llm_factory: Any,
        crew_builder: Any = build_editorial_review_crew,
        bridge: ContextPacketBridgePort | None = None,
    ) -> None:
        self._llm_factory = llm_factory
        self._crew_builder = crew_builder
        self._bridge = bridge

    def review(self, *, context: dict[str, Any], job_id: str, node_name: str) -> list[dict[str, Any]]:
        from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS

        llms = {
            member.agent_id: self._llm_factory(agent_id=member.agent_id, job_id=job_id)
            for member in EDITORIAL_REVIEW_MEMBERS
        }
        crew = self._crew_builder(llms=llms, context=self._with_packet(context))
        result = crew.kickoff()
        raw = getattr(result, "raw", result)
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError) as exc:
            raise WorkflowDomainError(f"Editorial Review Crew 输出不是合法 JSON：{exc}") from exc
        if isinstance(payload, dict) and "findings" in payload:
            payload = payload["findings"]
        if not isinstance(payload, list):
            raise WorkflowDomainError("Editorial Review Crew 输出必须是 Finding 列表。")
        return [Finding.model_validate(item).model_dump(mode="json") for item in payload]

    def _with_packet(self, context: dict[str, Any]) -> dict[str, Any]:
        """把 `context_packet_id` 换成渲染后的包正文。

        id 本身对模型毫无用处：Agent 不得访问数据库（最高原则 12 的同源约束），
        它没有任何办法拿着 id 去查内容。所以这里换成正文，并保留 id 供溯源。

        取包失败时**不抛**：审校是质量环节，因为取不到上下文而让整章生成失败，
        代价比少一轮审校大。但要留下明确日志，且往 context 里写一条模型看得见
        的说明——否则模型仍会以为自己手里有 Canon（backstory 那句话是写死的），
        继续无据判断。这比静默降级重要：静默降级会产出看起来有依据的假意见。
        """
        resolved = dict(context)
        packet_id = resolved.get("context_packet_id")
        if self._bridge is None or not packet_id:
            resolved["context_packet"] = (
                "（本次未能注入 ContextPacket。没有设定依据时，"
                "不要给出 fact / redline / character / naming 类别的意见。）"
            )
            logger.warning(
                "审校 Crew 未注入 ContextPacket（bridge=%s packet_id=%s），"
                "本轮审校缺少设定依据。",
                "无" if self._bridge is None else "有",
                packet_id or "无",
            )
            return resolved
        try:
            packet = self._bridge.get(
                packet_id=packet_id, project_id=resolved.get("project_id")
            )
            resolved["context_packet"] = packet.render()
        except Exception:
            resolved["context_packet"] = (
                "（本次未能注入 ContextPacket。没有设定依据时，"
                "不要给出 fact / redline / character / naming 类别的意见。）"
            )
            logger.warning(
                "审校 Crew 取 ContextPacket 失败（packet=%s），本轮审校缺少设定依据。",
                str(packet_id)[:12],
                exc_info=True,
            )
        return resolved
