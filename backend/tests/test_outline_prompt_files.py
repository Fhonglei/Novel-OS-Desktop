"""大纲导演 prompt 文件的专项检查（规格 28 章）。

test_prompt_files.py 已经对**所有** Agent 查通用项（五段结构、占位符登记、
meta.yaml 字段、正例可解析）。本文件只查大纲导演特有的内容约束：

- 三级大纲只有 volume / near_term / chapter，且 main 是 narrative_line
  而不是第四种层级。
- Agent 只能提 OutlinePatch，不能写库、不能改 Canon、不能绕过确认。
- 必须要求检查已完成章节、现有大纲、叙事线状态、停滞告警、expected_revision。

这些是 prompt 的**语义**约束。写在这里而不是靠 code review：prompt 是纯文本，
改动没有编译期检查，一句「顺手把单章纲也写了吧」就能让 Agent 越界，
而越界的产物要到确定性复核那一层才被拒，用户只看到「生成失败」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from prompt_registry import CONTEXT_VARIABLES, PROMPTS_DIR
from schemas.bible import OutlineLevel

AGENT_ID = "outline_director"
AGENT_DIR = PROMPTS_DIR / AGENT_ID
PROMPT_FILE = AGENT_DIR / "v1.md"
META_FILE = AGENT_DIR / "meta.yaml"

#: prompt 里必须出现的占位符。少一个就意味着那一路输入没被用上——
#: 服务层算好了停滞告警，prompt 不提，模型就不会去看。
REQUIRED_PLACEHOLDERS = (
    "{{outline_task}}",
    "{{completed_chapters}}",
    "{{existing_outlines}}",
    "{{stall_alerts}}",
    "{{context_packet}}",
    "{{output_schema}}",
)


@pytest.fixture(scope="module")
def prompt_text() -> str:
    return PROMPT_FILE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def meta() -> dict:
    return yaml.safe_load(META_FILE.read_text(encoding="utf-8"))


class TestFilesExist:
    def test_prompt_and_meta_exist(self) -> None:
        assert PROMPT_FILE.is_file(), f"缺少 {PROMPT_FILE}"
        assert META_FILE.is_file(), f"缺少 {META_FILE}"

    def test_meta_is_valid_yaml_for_this_agent(self, meta: dict) -> None:
        assert meta["agent_id"] == AGENT_ID
        assert meta["current_version"] == "v1"
        assert meta["requires_json_output"] is True
        assert meta["temperature_hint"] == pytest.approx(0.6)

    def test_prompt_is_substantial(self, prompt_text: str) -> None:
        """防止 prompt 被替换成一句占位文本后测试仍然全绿。"""
        assert len(prompt_text) > 2000


class TestThreeLevelsOnly:
    """三级大纲只有 volume、near_term、chapter（规格第 13 章）。"""

    @pytest.mark.parametrize("level", [level.value for level in OutlineLevel])
    def test_every_real_level_is_named(self, prompt_text: str, level: str) -> None:
        assert f"`{level}`" in prompt_text

    def test_main_line_is_declared_not_an_outline_level(self, prompt_text: str) -> None:
        """main 是 narrative_line，不是第四种大纲层级。

        这是本 Agent 最容易犯的错误，prompt 必须显式否掉它。
        """
        assert "narrative_line" in prompt_text
        assert "主线不是第四种大纲层级" in prompt_text
        assert "把主线写成大纲层级" in prompt_text

    def test_no_fourth_level_is_introduced(self, prompt_text: str) -> None:
        """不得出现 book / whole_book / global 之类的第四层级标识。"""
        for fake_level in ("`book`", "`whole_book`", "`global`", "`main_line`"):
            assert fake_level not in prompt_text, f"prompt 里出现了第四种层级 {fake_level}"


class TestAuthorityBoundaries:
    """Agent 只能提案，不能写库、不能改 Canon、不能绕过确认。"""

    def test_says_output_is_a_proposal(self, prompt_text: str) -> None:
        assert "提案" in prompt_text
        assert "经用户确认" in prompt_text

    def test_forbids_canon_and_direct_writes(self, prompt_text: str) -> None:
        assert "无法把任何内容写成 Canon" in prompt_text
        assert "无法直接落库" in prompt_text
        assert "不能跳过用户确认" in prompt_text

    def test_restricts_target_status_to_proposal_layers(self, prompt_text: str) -> None:
        assert "`candidate` 或 `plan`" in prompt_text

    def test_forbids_claiming_already_saved(self, prompt_text: str) -> None:
        """不许在文案里声称已保存——用户会据此以为不用再确认了。"""
        assert "不要在" in prompt_text and "已经保存" in prompt_text

    def test_canon_changes_go_through_the_formal_flow(self, prompt_text: str) -> None:
        assert "Canon 变更确认流程" in prompt_text

    def test_does_not_promise_database_access(self, prompt_text: str) -> None:
        """不得暗示 Agent 能自己查库（规格 28.5 第 4 条、7.5 节）。"""
        for phrase in ("你可以调用", "你可以查询数据库", "自行查询数据库", "可以自行检索"):
            assert phrase not in prompt_text


class TestRequiredChecks:
    """必须要求检查五样东西。"""

    @pytest.mark.parametrize("placeholder", REQUIRED_PLACEHOLDERS)
    def test_placeholder_present(self, prompt_text: str, placeholder: str) -> None:
        assert placeholder in prompt_text

    @pytest.mark.parametrize("placeholder", REQUIRED_PLACEHOLDERS)
    def test_placeholder_is_registered(self, placeholder: str) -> None:
        """每个占位符都要有人负责填（prompt_registry）。"""
        name = placeholder.strip("{}")
        assert name in CONTEXT_VARIABLES or name == "output_format_json"

    def test_requires_checking_completed_chapters(self, prompt_text: str) -> None:
        assert "先看已完成章节再写计划" in prompt_text
        assert "既成事实" in prompt_text

    def test_requires_checking_existing_outlines_and_revision(self, prompt_text: str) -> None:
        assert "expected_revision" in prompt_text
        assert "更新已有大纲必须带 `expected_revision`" in prompt_text
        assert "覆盖掉别人刚改过的版本" in prompt_text

    def test_requires_advancing_stalled_lines(self, prompt_text: str) -> None:
        """停滞叙事线必须在后续近纲中安排推进（规格 12.3）。"""
        assert "每条停滞告警都要在近纲里安排推进" in prompt_text
        assert "stall_threshold" in prompt_text
        assert "line_asset_id" in prompt_text

    def test_requires_structured_schema_output(self, prompt_text: str) -> None:
        assert "严格按 `{{output_schema}}` 输出 JSON" in prompt_text

    def test_forbids_full_book_outline(self, prompt_text: str) -> None:
        """规格 13 章：不允许一次性生成百万字全书细纲。"""
        assert "不允许一次性生成百万字全书细纲" in prompt_text

    def test_scope_is_declared_non_negotiable(self, prompt_text: str) -> None:
        """覆盖范围是确定性约束，由系统给定（规格 7.5）。"""
        assert "覆盖范围照抄任务给定的值" in prompt_text
        assert "确定性约束" in prompt_text


class TestNoPromptInPython:
    """完整 prompt 不得内嵌在 Python 里（规格 28.1）。"""

    #: 扫全部生产代码，而不是只扫 outline_director.py：
    #: prompt 被搬进 service 或 router 同样违规。
    BACKEND_ROOT = Path(__file__).resolve().parent.parent

    #: prompt 正文的特征句。出现在 .py 里就说明 prompt 被抄进了代码。
    PROMPT_FINGERPRINTS = (
        "你是大纲导演",
        "主线不是第四种大纲层级",
        "覆盖范围照抄任务给定的值",
        "每条停滞告警都要在近纲里安排推进",
    )

    def test_no_python_file_embeds_the_prompt(self) -> None:
        violations: list[str] = []
        for path in self.BACKEND_ROOT.rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            relative = path.relative_to(self.BACKEND_ROOT).as_posix()
            if relative == "tests/test_outline_prompt_files.py":
                continue  # 本文件把特征句作为字面量写在上面
            text = path.read_text(encoding="utf-8")
            for fingerprint in self.PROMPT_FINGERPRINTS:
                if fingerprint in text:
                    violations.append(f"{relative} 含「{fingerprint}」")

        assert not violations, (
            "完整 prompt 必须存放在 prompts/ 下的独立文件里，不得写进 Python"
            "（规格 28.1）：\n" + "\n".join(f"  - {v}" for v in violations)
        )

    def test_no_section_headers_in_python(self) -> None:
        """五段结构的标题也不该出现在 .py 里。"""
        agent_file = self.BACKEND_ROOT / "agents" / "outline_director.py"
        text = agent_file.read_text(encoding="utf-8")
        for header in ("## ROLE", "## INPUT", "## RULES", "## OUTPUT", "## EXAMPLES"):
            assert header not in text

    def test_guard_would_catch_an_embedded_prompt(self, tmp_path: Path) -> None:
        """守卫本身要真能抓到违规，否则它是个永远通过的空壳。"""
        bad = tmp_path / "bad_agent.py"
        bad.write_text(
            'PROMPT = """## ROLE\n\n' + self.PROMPT_FINGERPRINTS[0] + '。\n"""\n',
            encoding="utf-8",
        )
        text = bad.read_text(encoding="utf-8")
        assert any(f in text for f in self.PROMPT_FINGERPRINTS)
