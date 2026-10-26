"""职责配置使用现有 Prompt 目录，与模型配置一样在工作台全局生效。"""
from fastapi import APIRouter, HTTPException
from agent_customizations import Instructions, Skill, get_configuration, set_configuration, save_skill, update_skill
from prompt_versions import PROMPTS_ROOT
import re


def build_agent_customizations_router():
    router = APIRouter(prefix="/api/agent-customizations", tags=["agent-customizations"])

    def validate(agent_id):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,80}", agent_id) or not (PROMPTS_ROOT / agent_id).is_dir():
            raise HTTPException(404, detail={"message": "此职责没有可配置的提示词。"})

    @router.get("/{agent_id}")
    def get(agent_id: str):
        validate(agent_id)
        return get_configuration(agent_id)

    @router.put("/{agent_id}")
    def put(agent_id: str, payload: Instructions):
        validate(agent_id)
        try:
            return set_configuration(agent_id, payload)
        except ValueError as exc:
            raise HTTPException(400, detail={"message": str(exc)}) from exc

    @router.post("/skills/import")
    def import_skill(payload: Skill):
        try:
            return save_skill(payload)
        except ValueError as exc:
            raise HTTPException(400, detail={"message": str(exc)}) from exc

    @router.put("/skills/{skill_id}")
    def edit_skill(skill_id: str, payload: Skill):
        try:
            return update_skill(skill_id, payload)
        except KeyError as exc:
            raise HTTPException(404, detail={"message": "技能已不存在，请刷新技能库。"}) from exc

    return router
