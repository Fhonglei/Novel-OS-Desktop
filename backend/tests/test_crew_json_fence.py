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


class TestPlanningCrewRetriesFormatErrors:
    """蓝图格式不合规时带着错误信息整组重跑（规格 17.5），与审校 Crew 同口径。"""

    def _run(self, raws: list[str], monkeypatch: pytest.MonkeyPatch):
        from types import SimpleNamespace

        import workflows.adapters as adapters_module
        from workflows.adapters import PlanningCrewAdapter

        kicks: list[str] = []

        def fake_build(*, llms, task_descriptions, expected_output):
            kicks.append(expected_output)
            return SimpleNamespace(kickoff=lambda: SimpleNamespace(raw=raws[min(len(kicks), len(raws)) - 1]))

        monkeypatch.setattr(adapters_module, "build_planning_crew", fake_build)
        adapter = PlanningCrewAdapter(lambda **kwargs: object(), bridge=None)
        return adapter, kicks

    def test_malformed_then_valid_succeeds_and_tells_the_model_what_was_wrong(self, monkeypatch) -> None:
        good = json.dumps(TestBlueprintExtraFields()._blueprint(), ensure_ascii=False)
        adapter, kicks = self._run(['{"scene_list": [] "key_beats": []}', good], monkeypatch)

        blueprint = adapter.plan_chapter(context={"context_packet_id": None}, job_id="j", node_name="plan_chapter")

        assert blueprint["chapter_goal"] == "推进主线"
        assert len(kicks) == 2
        assert "上一次输出未通过校验" not in kicks[0]
        assert "上一次输出未通过校验" in kicks[1] and "不是合法 JSON" in kicks[1]

    def test_gives_up_after_three_attempts(self, monkeypatch) -> None:
        from workflows.adapters import PlanningCrewBlueprintError

        adapter, kicks = self._run(["不是 JSON"], monkeypatch)

        with pytest.raises(PlanningCrewBlueprintError):
            adapter.plan_chapter(context={"context_packet_id": None}, job_id="j", node_name="plan_chapter")
        assert len(kicks) == 3


class TestTextAfterTheClosingFence:
    """代码块之后还有说明文字：收尾 ``` 与说明不能留在正文里。

    真实模型长跑第 5 章：大纲导演三次输出都是「```json … ``` + 一段说明」，旧写法只在
    末行是 ``` 时才去掉收尾，于是 json.loads 在 JSON 结束的下一行第 1 列报 Extra data，
    三次重试全是这个错，整章失败。
    """

    def test_commentary_after_the_fence_is_dropped(self) -> None:
        raw = "```json\n" + json.dumps(PAYLOAD) + "\n```\n\n以上是本次更新，主要调整了节奏。"
        assert json.loads(strip_json_fence(raw)) == PAYLOAD

    def test_every_agent_uses_the_shared_helper(self) -> None:
        """旧写法不能在任何 Agent 里再长出来：十二份拷贝里只要剩一份，就是下一次整章失败。"""
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        offenders = [
            str(path.relative_to(root))
            for folder in ("agents", "workflows", "services")
            for path in (root / folder).rglob("*.py")
            if 'lines[-1].strip().startswith("```")' in path.read_text(encoding="utf-8")
        ]
        assert offenders == [], f"这些文件还在用只认末行收尾的旧写法：{offenders}"

    def test_outline_director_parses_it(self) -> None:
        from agents.outline_director import OutlineDirectorAgent

        payload = {"patch_id": "p", "project_id": "x", "items": [], "reason": "r"}
        raw = "```json\n" + json.dumps(payload) + "\n```\n说明：本章无需调整。"
        assert OutlineDirectorAgent._parse_json_object(raw) == payload
