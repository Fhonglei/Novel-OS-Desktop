"""Editorial Review Crew 的 workflow 端口适配。"""

from __future__ import annotations

import json
import logging
from typing import Any

from schemas.writing import Finding, ReviewReport
from workflows.crew_prompts import prepare_prompt, flush_audits
from workflows.crews.editorial_review_crew import EDITORIAL_REVIEW_MEMBERS, build_editorial_review_crew
from workflows.ports import ContextPacketBridgePort, WorkflowDomainError
from utils.json_text import strip_json_fence

logger = logging.getLogger(__name__)

#: 输出格式不合规时整组重跑的总次数（含第一次）。与 BaseAgent 的 3 次同口径。
#:
#: 只重试**格式**错误：JSON 解析不了、不是列表、字段不合约定。这类错误换一次
#: prompt（附上错在哪）有可能改好，规格 17.5 要求附带错误信息重试。任务数量、
#: 执行者、工具调用对不上是结构性问题，重跑也不会变，照旧直接报。
#: 下层 NovelOSCrewLLM 不做重试，只有调用次数上限，两层不重叠。
MAX_FORMAT_ATTEMPTS = 3


class CrewOutputFormatError(WorkflowDomainError):
    """审校成员的输出格式不合规。可以带着错误信息重跑。"""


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

    成员 LLM 逐次保留用量与实际模板版本，本适配器校验后提交审计。
    """

    # review 仅在完整三项 Task 输出均通过校验后返回，节点随后才记录这组成员。
    # 使用不可变声明，避免共享适配器的并行任务互相覆盖本轮来源；空意见也算已审。
    reviewed_agent_ids = tuple(member.agent_id for member in EDITORIAL_REVIEW_MEMBERS)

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
        llms = {
            member.agent_id: self._llm_factory(agent_id=member.agent_id, job_id=job_id)
            for member in EDITORIAL_REVIEW_MEMBERS
        }
        accepted = False
        error = None
        try:
            resolved = self._with_packet(context)
            schema = json.dumps({'type': 'array', 'items': Finding.model_json_schema()}, ensure_ascii=False)
            last_format_error: CrewOutputFormatError | None = None
            for attempt in range(1, MAX_FORMAT_ATTEMPTS + 1):
                # 重跑时把上一次错在哪写进输出要求：真实模型实测里一次缺逗号的 JSON
                # 就让整章在第二轮审校失败，前面写好的正文与调用全部作废。
                output_schema = schema if last_format_error is None else (
                    f"{schema}\n\n【上一次输出未通过校验】{last_format_error}\n"
                    "请只输出一个合法的 JSON 数组，字段名与类型严格按上面的 Schema，不要附加说明。"
                )
                for member in EDITORIAL_REVIEW_MEMBERS:
                    prepare_prompt(llms[member.agent_id], {
                        'prose_draft': str(resolved.get('prose_draft') or resolved.get('content') or ''),
                        'chapter_blueprint': json.dumps(resolved.get('chapter_blueprint') or resolved.get('blueprint') or {}, ensure_ascii=False),
                        'context_packet': resolved['context_packet'],
                        'output_schema': output_schema,
                    }, 'editorial', node_name)
                crew = self._crew_builder(llms=llms, context=resolved)
                try:
                    findings = self._collect(crew.kickoff(), llms)
                except CrewOutputFormatError as exc:
                    last_format_error = exc
                    logger.warning("审校 Crew 第 %d 次输出格式不合规：%s", attempt, exc)
                    continue
                accepted = True
                return findings
            assert last_format_error is not None
            raise WorkflowDomainError(
                f"审校 Crew 连续 {MAX_FORMAT_ATTEMPTS} 次输出格式不合规，最后一次：{last_format_error}"
            ) from last_format_error
        except Exception as caught:
            error = str(caught)
            raise
        finally:
            flush_audits(llms, accepted=accepted, error=error)

    def _collect(self, result: Any, llms: dict[str, Any]) -> list[dict[str, Any]]:
        """把三个 TaskOutput 校验成 Finding 列表。格式问题抛可重试的错误。"""
        # CrewOutput.raw 只有末任务结果；三视角必须从真实 TaskOutput 分别收集。
        outputs = getattr(result, "tasks_output", None)
        members = {member.agent_id: member for member in EDITORIAL_REVIEW_MEMBERS}
        if not isinstance(outputs, list) or len(outputs) != len(members):
            raise WorkflowDomainError("审校 Crew 未返回完整的三个任务结果，不能确认本轮审校已完成。")

        findings_by_member: dict[str, list[dict[str, Any]]] = {}
        for output in outputs:
            task_name = getattr(output, "name", None)
            member = members.get(task_name) if isinstance(task_name, str) else None
            if member is None or member.agent_id in findings_by_member:
                raise WorkflowDomainError("审校 Crew 的任务标识缺失、重复或未注册，无法核对意见来源。")
            # name 与 agent 都由 CrewAI 执行层写入，正文里的 source_agent 无权覆盖。
            if getattr(output, "agent", None) != member.role:
                raise WorkflowDomainError(f"{member.role}的实际执行者与任务不符，无法核对意见来源。")
            if getattr(output, "tool_failures", None):
                raise WorkflowDomainError(f"{member.role}存在未完成的工具调用，不能确认本轮审校已完成。")

            raw = getattr(output, "raw", None)
            try:
                payload = json.loads(strip_json_fence(raw)) if isinstance(raw, str) else raw
            except (TypeError, ValueError) as exc:
                raise CrewOutputFormatError(f"{member.role}输出不是合法 JSON：{exc}") from exc
            if isinstance(payload, dict) and "findings" in payload:
                payload = payload["findings"]
            if not isinstance(payload, list):
                raise CrewOutputFormatError(f"{member.role}输出必须是 Finding 列表。")

            owned_findings: list[dict[str, Any]] = []
            for item in payload:
                if not isinstance(item, dict):
                    raise CrewOutputFormatError(f"{member.role}的审校意见必须是 JSON 对象。")
                try:
                    owned_findings.append(Finding.model_validate({
                        **item, "source_agent": member.agent_id,
                    }).model_dump(mode="json"))
                except (TypeError, ValueError) as exc:
                    raise CrewOutputFormatError(f"{member.role}的审校意见不符合约定：{exc}") from exc
            findings_by_member[member.agent_id] = owned_findings
            accept = getattr(llms[member.agent_id], 'accept_task_output', None)
            if callable(accept):
                accept(ReviewReport(
                    perspective=member.agent_id,
                    findings=[Finding.model_validate(item) for item in owned_findings],
                    summary="",
                ))

        return [
            finding
            for member in EDITORIAL_REVIEW_MEMBERS
            for finding in findings_by_member[member.agent_id]
        ]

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
