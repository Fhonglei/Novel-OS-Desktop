"""Prompt 加载与占位符替换（规格 28 章）。

load_prompt() 从 prompts/{agent_id}/{version}.md 读取 prompt 模板，
替换 {{placeholders}}，返回可直接发给模型的文本。

占位符替换顺序（规格 28.3）：
1. 先替换 shared fragments（{{output_format_json}} 等），从 prompts/shared/ 读取
2. 再替换 context variables（{{user_message}} 等），由调用方传入

meta.yaml 处理：
- 读取 prompts/{agent_id}/meta.yaml
- 提取 temperature_hint（可选字段）
- 返回值包含在 load_prompt_metadata() 中
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from prompt_versions import PROMPTS_ROOT, current_prompt_version as _current_prompt_version

_PROMPTS_DIR = PROMPTS_ROOT
_SHARED_DIR = _PROMPTS_DIR / "shared"

# 占位符正则：{{name}}，name 可含字母、数字、下划线
_PLACEHOLDER_PATTERN = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")


def load_prompt(
    agent_id: str,
    context: dict[str, Any],
    version: str = "v1",
) -> str:
    """加载 prompt 并替换占位符。

    Args:
        agent_id: Agent 标识（如 "intent_dispatcher"）
        context: 上下文变量字典（如 {"user_message": "...", "recent_turns": "..."}）
        version: prompt 版本（默认 "v1"）

    Returns:
        替换完占位符的 prompt 文本

    Raises:
        FileNotFoundError: prompt 文件不存在
        ValueError: 替换后仍有未解析的占位符
    """
    prompt_file = _PROMPTS_DIR / agent_id / f"{version}.md"
    if not prompt_file.exists():
        raise FileNotFoundError(
            f"Prompt 文件不存在：{prompt_file}（agent_id={agent_id}, version={version}）"
        )

    template = prompt_file.read_text(encoding="utf-8")

    # 第一步：替换 shared fragments
    template = _replace_shared_fragments(template)

    # 第二步：替换 context variables
    template = _replace_context_variables(template, context)

    # 检查是否还有未替换的占位符
    unresolved = _PLACEHOLDER_PATTERN.findall(template)
    if unresolved:
        raise ValueError(
            f"Prompt 中有未解析的占位符：{unresolved}。"
            f"请检查 context 是否包含这些键，或 shared/ 目录是否缺少对应文件。"
        )

    from agent_customizations import render_customization
    return template + render_customization(agent_id, context)


def load_prompt_metadata(agent_id: str) -> dict[str, Any]:
    """加载 prompt 元数据（meta.yaml）。

    Args:
        agent_id: Agent 标识

    Returns:
        元数据字典，包含 temperature_hint（可选）等字段

    Raises:
        FileNotFoundError: meta.yaml 不存在
    """
    meta_file = _PROMPTS_DIR / agent_id / "meta.yaml"
    if not meta_file.exists():
        raise FileNotFoundError(f"元数据文件不存在：{meta_file}（agent_id={agent_id}）")

    with open(meta_file, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _replace_shared_fragments(template: str) -> str:
    """替换 shared fragments（第一步）。

    遍历 template 中的占位符，如果 prompts/shared/{name}.md 存在，
    就读取并替换。
    """

    def replacer(match: re.Match) -> str:
        name = match.group(1)
        shared_file = _SHARED_DIR / f"{name}.md"
        if shared_file.exists():
            return shared_file.read_text(encoding="utf-8").strip()
        # 不是 shared fragment，保留原样，留给第二步处理
        return match.group(0)

    return _PLACEHOLDER_PATTERN.sub(replacer, template)


def _replace_context_variables(template: str, context: dict[str, Any]) -> str:
    """替换 context variables（第二步）。

    遍历 template 中的占位符，从 context 字典查找并替换。
    """

    def replacer(match: re.Match) -> str:
        name = match.group(1)
        if name in context:
            value = context[name]
            # 确保是字符串
            return str(value) if value is not None else ""
        # 保留原样，最后会被 load_prompt 的检查捕获
        return match.group(0)

    return _PLACEHOLDER_PATTERN.sub(replacer, template)


def current_prompt_version(agent_id: str, usage: str = "default") -> str:
    """按本进程配置的模板根目录选择用途版本。"""
    return _current_prompt_version(agent_id, usage, root=_PROMPTS_DIR)
