"""Prompt 文件版本管理 API（规格第 28 章）。

本 router 只读写 backend/prompts/ 文件，不访问数据库，也不改变已提交章节。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_AGENT_ID = re.compile(r"^[a-z0-9_]+$")
_VERSION = re.compile(r"^v[0-9]+$")
_REQUIRED_SECTIONS = ("ROLE", "INPUT", "RULES", "OUTPUT", "EXAMPLES")
_MODEL_PROVIDER = re.compile(
    r"\b(?:anthropic|openai|deepseek|ollama|mistral|cohere|"
    r"(?:claude|gpt|gemini|qwen|glm|llama|kimi|doubao|ernie)[-_]?[a-z0-9.]+|"
    r"[a-z]+[-_](?:opus|sonnet|haiku|reasoner)(?:[-_]?\d[\w.-]*)?)\b",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}")
_PLACEHOLDER_NAME = re.compile(r"^[a-zA-Z0-9_]+$")


class PromptVersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    content: str = Field(min_length=1)
    note: str = Field(default="", max_length=500)


class CurrentVersionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str


def _agent_dir(agent_id: str) -> Path:
    if not _AGENT_ID.fullmatch(agent_id):
        raise HTTPException(status_code=400, detail="agent_id 格式不合法")
    directory = _PROMPTS_DIR / agent_id
    if not directory.is_dir():
        raise HTTPException(status_code=404, detail="Prompt agent 目录不存在")
    return directory


def _version_path(agent_id: str, version: str) -> Path:
    directory = _agent_dir(agent_id)
    if not _VERSION.fullmatch(version):
        raise HTTPException(status_code=400, detail="version 必须匹配 vN")
    path = directory / f"{version}.md"
    if path.parent != directory:
        raise HTTPException(status_code=400, detail="非法路径")
    return path


def _meta(directory: Path) -> dict[str, Any]:
    path = directory / "meta.yaml"
    if not path.is_file():
        raise HTTPException(status_code=500, detail="Prompt meta.yaml 不存在")
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise HTTPException(status_code=500, detail="Prompt meta.yaml 无法读取") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=500, detail="Prompt meta.yaml 格式无效")
    return value


def _validate_content(content: str) -> None:
    missing = [section for section in _REQUIRED_SECTIONS if not re.search(rf"^##\s+{section}\s*$", content, re.MULTILINE)]
    if missing:
        raise HTTPException(status_code=400, detail=f"Prompt 缺少必需小节：{', '.join(missing)}")
    if _MODEL_PROVIDER.search(content):
        raise HTTPException(status_code=400, detail="Prompt 不得写死具体模型名或 Provider 名")
    invalid = [match.group(1) for match in _PLACEHOLDER.finditer(content) if not _PLACEHOLDER_NAME.fullmatch(match.group(1))]
    if invalid:
        raise HTTPException(status_code=400, detail="变量注入只能使用 {{变量名}}，变量名仅可含字母、数字和下划线")


def _write_meta(directory: Path, meta: dict[str, Any]) -> None:
    try:
        (directory / "meta.yaml").write_text(
            yaml.safe_dump(meta, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Prompt meta.yaml 写入失败") from exc


def build_prompts_router() -> APIRouter:
    router = APIRouter(prefix="/api/prompts", tags=["prompts"])

    @router.get("")
    def list_prompts() -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for directory in sorted(_PROMPTS_DIR.iterdir()):
            if not directory.is_dir() or not _AGENT_ID.fullmatch(directory.name):
                continue
            if not (directory / "meta.yaml").is_file():
                continue
            meta = _meta(directory)
            result.append({"agent_id": directory.name, "current_version": meta.get("current_version")})
        return result

    @router.get("/{agent_id}")
    def get_prompt_meta(agent_id: str) -> dict[str, Any]:
        directory = _agent_dir(agent_id)
        meta = _meta(directory)
        versions = []
        for item in sorted(directory.glob("v*.md")):
            version = item.stem
            if _VERSION.fullmatch(version):
                versions.append(version)
        return {"agent_id": agent_id, **meta, "versions": versions}

    @router.get("/{agent_id}/versions/{version}")
    def get_prompt_version(agent_id: str, version: str) -> dict[str, str]:
        path = _version_path(agent_id, version)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Prompt 版本不存在")
        return {"agent_id": agent_id, "version": version, "content": path.read_text(encoding="utf-8")}

    @router.post("/{agent_id}/versions", status_code=201)
    def create_prompt_version(agent_id: str, body: PromptVersionCreate) -> dict[str, str]:
        directory = _agent_dir(agent_id)
        path = _version_path(agent_id, body.version)
        if path.exists():
            raise HTTPException(status_code=409, detail="Prompt 版本已存在，禁止覆盖")
        _validate_content(body.content)
        try:
            path.write_text(body.content, encoding="utf-8", newline="")
        except OSError as exc:
            raise HTTPException(status_code=500, detail="Prompt 新版本写入失败") from exc
        meta = _meta(directory)
        versions = list(meta.get("versions") or [])
        versions.append({
            "version": body.version,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "note": body.note,
        })
        meta["versions"] = versions
        _write_meta(directory, meta)
        return {"agent_id": agent_id, "version": body.version, "message": "Prompt 新版本已创建"}

    @router.put("/{agent_id}/current-version")
    def update_current_version(agent_id: str, body: CurrentVersionUpdate) -> dict[str, Any]:
        directory = _agent_dir(agent_id)
        path = _version_path(agent_id, body.version)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="目标 Prompt 版本不存在")
        meta = _meta(directory)
        meta["current_version"] = body.version
        _write_meta(directory, meta)
        return {"agent_id": agent_id, "current_version": body.version}

    return router
