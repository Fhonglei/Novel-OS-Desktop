"""在工作流边界注入成员模板并提交审计，Crew 内部仍不能访问数据库。"""
from __future__ import annotations
from typing import Any


def prepare_prompt(llm: Any, context: dict[str, Any], usage: str, node_name: str) -> str | None:
    configure = getattr(llm, 'configure_prompt', None)
    return configure(context, usage, node_name) if callable(configure) else None


def flush_audits(llms: dict[str, Any], *, accepted: bool, error: str | None = None) -> None:
    for llm in llms.values():
        flush = getattr(llm, 'flush_audit', None)
        if callable(flush):
            flush(accepted=accepted, error=error)
