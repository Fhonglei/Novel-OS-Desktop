"""Crew 成员把 JSON 包进 Markdown 代码块时照样能解析。

2026-09-29 真实整章实测：三位审校里两位输出 ```json ... ```，`json.loads` 在第 1 个
字符失败，整章随之失败、正文丢失。非 Crew 的 Agent 各自有剥代码块的逻辑，Crew 那两条
路没有。
"""

from __future__ import annotations

import json

import pytest

from utils.json_text import strip_json_fence

PAYLOAD = [{"category": "style", "severity": "major"}]


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps(PAYLOAD),
        "```json\n" + json.dumps(PAYLOAD, indent=2) + "\n```",
        "```\n" + json.dumps(PAYLOAD) + "\n```",
        "  ```json\n" + json.dumps(PAYLOAD) + "\n```  \n",
        "```json\n" + json.dumps(PAYLOAD),  # 截断：没有收尾的 ```
    ],
)
def test_fenced_and_bare_both_parse(raw: str) -> None:
    assert json.loads(strip_json_fence(raw)) == PAYLOAD


def test_prose_around_json_is_not_guessed() -> None:
    """只剥外壳，不从说明文字里「找」JSON：那会把示例当成结果。"""
    with pytest.raises(ValueError):
        json.loads(strip_json_fence("以下是审校意见：\n" + json.dumps(PAYLOAD)))


def test_editorial_adapter_uses_it() -> None:
    """两条 Crew 路都要过这一步——漏一条就是下一次真实实测的失败点。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "workflows"
    for name in ("editorial_adapter.py", "adapters.py"):
        assert "strip_json_fence(" in (root / name).read_text(encoding="utf-8"), name


class TestBlueprintExtraFields:
    """规划 Crew 多写了契约外字段：丢掉后通过；真正的契约违例仍然拒绝。"""

    def _blueprint(self) -> dict:
        return {
            "scene_list": [{"scene_id": 1, "summary": "开场"}],
            "key_beats": ["主角发现线索"],
            "chapter_goal": "推进主线",
            "reader_pull": {
                "opening_hook": "发现线索", "central_question": "线索指向何处",
                "question_resolution": "partial", "ending_hook": "出现新线索",
                "hook_type": "suspense", "expectation_curve": "逐步上升",
            },
        }

    def _validate(self, payload: dict):
        from types import SimpleNamespace

        from workflows.adapters import PlanningCrewAdapter

        return PlanningCrewAdapter._validate_blueprint(
            SimpleNamespace(raw="```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```")
        )

    def test_extra_nested_field_is_dropped(self) -> None:
        payload = self._blueprint()
        payload["reader_pull"]["expectation_management_note"] = "模型多写的一段说明"
        payload["unexpected_top"] = 1
        result = self._validate(payload)
        assert "expectation_management_note" not in result["reader_pull"]
        assert "unexpected_top" not in result

    def test_real_contract_violation_still_fails(self) -> None:
        from workflows.adapters import PlanningCrewBlueprintError

        payload = self._blueprint()
        payload["reader_pull"]["expectation_management_note"] = "多写的"
        payload["scene_list"] = "不是列表"
        with pytest.raises(PlanningCrewBlueprintError, match="不符合契约"):
            self._validate(payload)
