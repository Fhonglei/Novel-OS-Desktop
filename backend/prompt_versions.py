"""Prompt 用途与生效版本。用途分开，避免把工具回复模板用于结构化调用。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

PROMPTS_ROOT = Path(os.environ.get('NOVEL_OS_PROMPTS_DIR', str(Path(__file__).parent / 'prompts')))
VERSION_PATTERN = re.compile(r'^v[0-9]+(?:_continue)?$')
VARIANT_BASES: dict[str, dict[str, str]] = {
    'conversation_responder': {'tool': 'v2'},
    'prose_writer': {'continue': 'v1_continue'},
    'character_keeper': {'planning': 'v2'},
    'worldbuilding_keeper': {'planning': 'v2'},
    'pacing_controller': {'planning': 'v2'},
    'foreshadow_tracker': {'planning': 'v2'},
    'reviewer_reader': {'editorial': 'v2'},
    'reviewer_professional': {'editorial': 'v2'},
    'reviewer_editor': {'editorial': 'v2'},
}

def version_usage(agent_id: str, version: str, meta: dict[str, Any]) -> str:
    for item in meta.get('versions') or []:
        if isinstance(item, dict) and item.get('version') == version and isinstance(item.get('usage'), str):
            return item['usage']
    for usage, baseline in VARIANT_BASES.get(agent_id, {}).items():
        if baseline == version:
            return usage
    return 'default'

def current_versions(agent_id: str, meta: dict[str, Any]) -> dict[str, str]:
    result = {'default': str(meta.get('current_version') or 'v1'), **VARIANT_BASES.get(agent_id, {})}
    configured = meta.get('current_versions')
    if isinstance(configured, dict):
        result.update({key: value for key, value in configured.items() if isinstance(key, str) and isinstance(value, str)})
    # 旧客户端写 current_version 的行为仍能更新默认用途。
    result['default'] = str(meta.get('current_version') or 'v1')
    return result

def current_prompt_version(agent_id: str, usage: str = 'default', *, root: Path | None = None) -> str:
    directory = (root or PROMPTS_ROOT) / agent_id
    metadata = directory / 'meta.yaml'
    if not metadata.is_file():
        # 保留仅含 v1 的测试 Agent 与旧模板行为；实际读取不存在的模板仍会明确失败。
        return VARIANT_BASES.get(agent_id, {}).get(usage, 'v1')
    meta = yaml.safe_load(metadata.read_text(encoding='utf-8'))
    if not isinstance(meta, dict):
        raise ValueError(f'{agent_id} 的 Prompt 元数据格式不合法。')
    version = current_versions(agent_id, meta).get(usage)
    if not version or not VERSION_PATTERN.fullmatch(version) or not (directory / f'{version}.md').is_file():
        raise ValueError(f'{agent_id} 的「{usage}」用途没有有效的生效模板，请检查 Prompt 配置。')
    if version_usage(agent_id, version, meta) != usage:
        raise ValueError(f'{agent_id} 的生效模板用途不匹配，请在 Prompt 编辑器中重新选择。')
    return version
