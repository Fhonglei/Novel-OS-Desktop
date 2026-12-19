"""Prompt 文件版本管理 API（规格第 28 章）。

本 router 只读写 backend/prompts/ 文件，不访问数据库，也不改变已提交章节。
"""

from __future__ import annotations

import re
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from prompt_versions import PROMPTS_ROOT, VERSION_PATTERN, current_versions, version_output, version_usage
from prompt_registry import ALL_PROMPT_VARIABLES

_PROMPTS_DIR = PROMPTS_ROOT
_AGENT_ID = re.compile(r"^[a-z0-9_]+$")
_VERSION = VERSION_PATTERN
_WRITE_LOCK = threading.RLock()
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
    based_on: str | None = None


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
    if re.search(r'sk-[A-Za-z0-9]{16,}|\b(?:api[_-]?key|secret[_-]?key|access[_-]?token)\s*[:=]|\b(?:base[_-]?url|endpoint)\s*[:=]\s*https?://', content, re.IGNORECASE):
        raise HTTPException(status_code=400, detail='Prompt 不得包含凭据或写死的服务地址，请移除后重试。')
    invalid = [match.group(1) for match in _PLACEHOLDER.finditer(content) if not _PLACEHOLDER_NAME.fullmatch(match.group(1))]
    if invalid:
        raise HTTPException(status_code=400, detail="变量注入只能使用 {{变量名}}，变量名仅可含字母、数字和下划线")
    unknown = [m.group(1) for m in _PLACEHOLDER.finditer(content) if m.group(1) not in ALL_PROMPT_VARIABLES]
    if unknown:
        raise HTTPException(status_code=400, detail=f'Prompt 包含未注册的变量：{", ".join(sorted(set(unknown)))}。请使用本用途已有的输入变量。')


def _write_meta(directory: Path, meta: dict[str, Any]) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory, prefix='.meta-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            output.write(yaml.safe_dump(meta, allow_unicode=True, sort_keys=False))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, directory / 'meta.yaml')
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Prompt meta.yaml 写入失败") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def _write_lock(directory: Path):
    """同线程、同进程和跨服务实例都串行写元数据，避免两个新版本互相丢记录。"""
    with _WRITE_LOCK, (directory / '.write.lock').open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise HTTPException(status_code=409, detail='Prompt 正在由另一个窗口保存，请稍后重试。') from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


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
        return {"agent_id": agent_id, **meta, "versions": versions,
                "current_versions": current_versions(agent_id, meta),
                "version_usages": {version: version_usage(agent_id, version, meta) for version in versions}}

    @router.get("/{agent_id}/versions/{version}")
    def get_prompt_version(agent_id: str, version: str) -> dict[str, str]:
        path = _version_path(agent_id, version)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Prompt 版本不存在")
        return {"agent_id": agent_id, "version": version, "content": path.read_text(encoding="utf-8")}

    @router.post("/{agent_id}/versions", status_code=201)
    def create_prompt_version(agent_id: str, body: PromptVersionCreate) -> dict[str, str]:
        directory = _agent_dir(agent_id)
        if not re.fullmatch(r'v[0-9]+', body.version):
            raise HTTPException(status_code=400, detail='新版本名称必须使用 vN。')
        path = _version_path(agent_id, body.version)
        _validate_content(body.content)
        with _write_lock(directory):
            if path.exists():
                raise HTTPException(status_code=409, detail="Prompt 版本已存在，禁止覆盖")
            meta = _meta(directory)
            source = body.based_on or str(meta.get('current_version') or 'v1')
            if not _version_path(agent_id, source).is_file():
                raise HTTPException(status_code=404, detail='来源版本不存在，请重新读取后创建。')
            try:
                with path.open('x', encoding='utf-8', newline='') as output:
                    output.write(body.content); output.flush(); os.fsync(output.fileno())
            except FileExistsError as exc:
                raise HTTPException(status_code=409, detail='Prompt 版本已存在，禁止覆盖') from exc
            except OSError as exc:
                path.unlink(missing_ok=True)
                raise HTTPException(status_code=500, detail="Prompt 新版本写入失败") from exc
            versions = list(meta.get("versions") or [])
            entry = {"version": body.version, "created_at": datetime.now(timezone.utc).isoformat(),
                     "note": body.note, "based_on": source, "usage": version_usage(agent_id, source, meta)}
            # 输出形式随来源版本继承（正文写手 v1 json / v2 纯文本），见 prompt_versions.version_output。
            output = version_output(source, meta)
            if output is not None:
                entry["output"] = output
            versions.append(entry)
            meta["versions"] = versions
            try:
                _write_meta(directory, meta)
            except HTTPException:
                path.unlink(missing_ok=True)
                raise
        return {"agent_id": agent_id, "version": body.version, "message": "Prompt 新版本已创建"}

    @router.put("/{agent_id}/current-version")
    def update_current_version(agent_id: str, body: CurrentVersionUpdate) -> dict[str, Any]:
        directory = _agent_dir(agent_id)
        path = _version_path(agent_id, body.version)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="目标 Prompt 版本不存在")
        with _write_lock(directory):
            meta = _meta(directory)
            usage = version_usage(agent_id, body.version, meta)
            selected = current_versions(agent_id, meta)
            selected[usage] = body.version
            if usage == 'default':
                meta["current_version"] = body.version
            meta['current_versions'] = selected
            _write_meta(directory, meta)
        return {"agent_id": agent_id, "current_version": meta.get('current_version'), 'usage': usage, 'current_versions': selected}

    return router
