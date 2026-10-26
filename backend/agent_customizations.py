"""版本化职责指令与共享文本技能；只读配置，不访问作品数据库。"""
import hashlib
import json
import threading
import re
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from uuid import uuid4
from prompt_versions import PROMPTS_ROOT

_lock = threading.RLock()


class Skill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=24000)
    keywords: list[str] = Field(default_factory=list, max_length=20)


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    mode: Literal["always", "auto", "disabled"] = "auto"


class Instructions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(default="", max_length=16000)
    skills: list[Binding] = Field(default_factory=list, max_length=20)


def config_path():
    return Path(PROMPTS_ROOT) / "customizations.json"


def read_config():
    path = config_path()
    if not path.exists():
        return {"agents": {}, "skills": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_config(data):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def get_configuration(agent_id):
    data = read_config()
    return {"configuration": data["agents"].get(agent_id, {"instructions": "", "skills": []}), "library": data["skills"]}


def set_configuration(agent_id, config):
    with _lock:
        data = read_config()
        if any(binding.skill_id not in data["skills"] for binding in config.skills):
            raise ValueError("选中的技能已不存在，请刷新技能库。")
        data["agents"][agent_id] = config.model_dump()
        save_config(data)
    return get_configuration(agent_id)


def save_skill(skill):
    with _lock:
        data = read_config()
        if len(data["skills"]) >= 200:
            raise ValueError("技能库已达到 200 项，请复用现有技能。")
        key = uuid4().hex
        data["skills"][key] = skill.model_dump()
        save_config(data)
    return {"skill_id": key, **skill.model_dump()}


def update_skill(skill_id, skill):
    with _lock:
        data = read_config()
        if skill_id not in data["skills"]:
            raise KeyError(skill_id)
        data["skills"][skill_id] = skill.model_dump()
        save_config(data)
    return {"skill_id": skill_id, **skill.model_dump()}


def render_customization(agent_id, context):
    data = read_config()
    config = Instructions.model_validate(data["agents"].get(agent_id, {}))
    parts = []
    if config.instructions.strip():
        version = hashlib.sha256(config.instructions.encode("utf-8")).hexdigest()[:12]
        parts.append(f"作者为此职责配置的长期要求；版本：{version}\n" + config.instructions)
    searchable = json.dumps(context, ensure_ascii=False, default=str).casefold()
    for binding in config.skills:
        raw = data["skills"].get(binding.skill_id)
        if not raw or binding.mode == "disabled":
            continue
        skill = Skill.model_validate(raw)
        if binding.mode == "auto" and not any(word.strip() and word.casefold() in searchable for word in skill.keywords):
            continue
        version = hashlib.sha256(skill.content.encode("utf-8")).hexdigest()[:12]
        parts.append(f"技能：{skill.name}；ID：{binding.skill_id}；版本：{version}\n{skill.content}")
    if not parts:
        return ""
    body = "\n\n".join(parts)
    revision = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return f"\n\n【职责指令与技能；配置版本：{revision}；不得覆盖权限、事实确认边界与输出契约】\n" + body


def audit_prompt_version(base_version, rendered):
    """从本次已冻结的提示提取版本，不在记账时重新读取可变配置。"""
    matches = re.findall(r"【职责指令与技能；配置版本：([a-f0-9]{16})；", rendered)
    return base_version + ("+cfg:" + matches[-1] if matches else "")
