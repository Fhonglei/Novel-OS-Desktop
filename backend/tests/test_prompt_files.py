"""Prompt 文件的静态检查（规格第 28 章）。

这些检查全部是静态可查的：五段结构、占位符与 INPUT 段的一致性、
meta.yaml 与数据库 Agent 注册表的一致性、正例 JSON 能否被输出契约解析。

为什么静态查：这几类错误都在**加载期或运行期**才炸，而那时的表现难以
反查。最典型的是「prompt 里用了一个没人注入的变量」——渲染后
`{{context_packet}}` 字面量原样进模型，模型看到它会自己编内容，
从输出里几乎看不出根因。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from prompt_registry import (
    ALL_PROMPT_VARIABLES,
    CONTEXT_VARIABLES,
    PROMPTS_DIR,
    REQUIRED_META_FIELDS,
    REQUIRED_SECTIONS,
    SHARED_DIR,
    SHARED_FRAGMENTS,
    agent_prompt_dirs,
    fragment_path,
)
from schemas.chat import ConversationReply, IntentResult, SettingProposal
from schemas.commit import MemoryPatchProposal
from schemas.compact_workflow import ChapterPlanBundle, ComprehensiveReviewReport
from schemas.outline import OutlinePatch
from schemas.writing import (
    AiStyleReport,
    ChapterSummary,
    ChapterBlueprint,
    ConstraintPlan,
    ForeshadowPlan,
    PacingPlan,
    ProseDraft,
    ReviewReport,
    RevisionPatch,
)
from tests.conftest_db import make_test_db

#: agent_id → 该 Agent 的输出契约。正例 JSON 用它校验。
OUTPUT_CONTRACTS = {
    "plot_planner": ChapterBlueprint,
    "narrative_line_keeper": ChapterBlueprint,
    "intent_dispatcher": IntentResult,
    #: 对话回复 Agent（迁移 019）。承载规格 3.1 `conversation_reasoning`
    #: 槽位四项职责里的前三项（对话、问设定、剧情讨论）——
    #: 第四项「自然语言控制」由 intent_dispatcher 承载。
    "conversation_responder": ConversationReply,
    "setting_structurer": SettingProposal,
    "outline_director": OutlinePatch,
    "pacing_controller": PacingPlan,
    "foreshadow_tracker": ForeshadowPlan,
    "character_keeper": ConstraintPlan,
    "worldbuilding_keeper": ConstraintPlan,
    "reviewer_reader": ReviewReport,
    "reviewer_professional": ReviewReport,
    "reviewer_editor": ReviewReport,
    "continuity_checker": ReviewReport,
    "redline_checker": ReviewReport,
    "prose_writer": ProseDraft,
    "ai_style_detector": AiStyleReport,
    "reviser": RevisionPatch,
    #: 摘要 Agent（规格 7.4）。结果只回给界面展示，不写 chapters.summary
    #: ——那个字段是已提交正文的派生物（最高原则 13：草稿不是事实）。
    "summarizer": ChapterSummary,
    #: 记忆 Agent（规格 5.4、17.3）。产出的是候选，落 `memory_patches` 表，
    #: 由用户在设定变更确认界面逐条确认后才可能成为 Canon（最高原则 12、13）。
    "memory_extractor": MemoryPatchProposal,
}

#: 占位符：严格模式（只匹配小写下划线命名）。
STRICT_PLACEHOLDER = re.compile(r"\{\{([a-z_][a-z0-9_]*)\}\}")

#: 占位符：宽松模式（匹配任何 {{...}} 结构，用于捕获命名风格变体）。
LOOSE_PLACEHOLDER = re.compile(r"\{\{[^{}]+\}\}")

#: 向后兼容：test_every_variable_is_known 和 test_every_variable_declared_in_input_section 用这个。
_VARIABLE_PATTERN = STRICT_PLACEHOLDER

#: 二级标题。
_SECTION_PATTERN = re.compile(r"^## (.+)$", re.MULTILINE)

#: 带信息串的围栏代码块。`json` 是要校验的正例，`json-bad` 是故意写错的
#: 反例，不校验。
#:
#: 用围栏信息串而不是匹配中文标题里有没有「反例」二字：标题措辞将来会改，
#: 而措辞一改，匹配就静默失效——那种失效的表现是「反例被当成正例校验」
#: 或更糟的「正例被当成反例跳过」，两者都不会让测试变红。
_FENCE_PATTERN = re.compile(r"^```(json|json-bad)\n(.*?)^```", re.MULTILINE | re.DOTALL)

#: 工具参数正例的围栏：`json-args-<工具名>`。
#:
#: ## 为什么工具参数不能标成 `json`
#:
#: `OUTPUT_CONTRACTS` 的前提是「一个 Agent 一个输出契约，正例展示那个输出」。
#: 工具对话不满足这个前提：它一轮的产出是**某个工具的调用参数**，而九个工具
#: 各有自己的参数模型。标成 `json` 会让这些例子被拿去校验
#: `ConversationReply`，必然失败。
#:
#: 而标成 `json-bad`（跳过校验）是错的：那个标签的含义是「这是反面示范」，
#: 用它藏起正例会让读者以为例子写错了，也让例子真的失去校验 ——
#: 按本文件开头那句话，没人校验的正例比反例有害。
#:
#: 所以给它自己的标签，并在下面单独校验：每个块按围栏里写的工具名找到对应的
#: 参数模型。这比标 `json` 覆盖得更准 —— 校验的是真正的目标契约。
_TOOL_ARGS_FENCE = re.compile(
    r"^```json-args-([a-z_]+)\n(.*?)^```", re.MULTILINE | re.DOTALL
)

#: agent_id → 校验正例前需要补上的「调用方拥有」字段。
#:
#: 有些契约字段模型无从得知（正文的 SHA-256、本机时间），prompt 里明确写了
#: 「由系统填写，你给的值会被忽略」，生产代码在校验**之前**注入它们。
#: 于是那份正例单独拿出来并不是一个完整的契约实例——它就该不是。
#:
#: 补什么由生产代码的常量说话（`CALLER_OWNED_FIELDS`），不在这里抄字段名：
#: 抄的那份在生产改动后会静默过期，表现为「prompt 与契约已经对不上，
#: 而这条测试照旧全绿」。值只需合法，不需要真实——这里验的是形状。
_CALLER_OWNED_STUBS: dict[str, dict[str, Any]] = {
    "reviser": {
        "base_draft_hash": "0" * 64,
        "created_at": "2026-01-01T00:00:00Z",
    },
}


def _fill_caller_owned(agent_id: str, payload: Any) -> Any:
    """把生产代码会注入的字段补上，其余原样返回。"""
    stub = _CALLER_OWNED_STUBS.get(agent_id)
    if stub is None or not isinstance(payload, dict):
        return payload
    return {**stub, **payload}


def _version_files(agent_dir: Path) -> list[Path]:
    return sorted(agent_dir.glob("v*.md"))


def _agent_ids() -> list[str]:
    return [path.name for path in agent_prompt_dirs()]


def _load_meta(agent_dir: Path) -> dict:
    return yaml.safe_load((agent_dir / "meta.yaml").read_text(encoding="utf-8"))


class TestPromptDirectoryLayout:
    """规格 28.1 的目录结构。"""

    def test_prompts_dir_exists(self) -> None:
        assert PROMPTS_DIR.is_dir()

    def test_at_least_one_agent_prompt(self) -> None:
        """W3 落盘两个 Agent 的 prompt。0 个说明扫描路径错了。"""
        assert len(agent_prompt_dirs()) >= 2

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_agent_dir_has_meta_and_version(self, agent_id: str) -> None:
        agent_dir = PROMPTS_DIR / agent_id
        assert (agent_dir / "meta.yaml").is_file(), f"{agent_id} 缺 meta.yaml"
        assert _version_files(agent_dir), f"{agent_id} 没有任何 v*.md 版本文件"

    def test_shared_fragments_match_disk_both_ways(self) -> None:
        """磁盘 ↔ 登记表双向一致。

        两个方向各防一类错误：磁盘有而登记表没有 = 建了片段却无法引用；
        登记表有而磁盘没有 = 引用了不存在的片段，加载期才炸。

        注意这条**不检查**「片段是否被某个 prompt 引用」。登记表是
        「可用片段」的清单，允许存在暂时无人引用的片段（规格 28.1 明列了
        三个文件）。「谁必须引用哪个片段」由 test_prose_craft_wiring.py
        单独钉——`style_reminder` 曾长期无人引用，那份测试防的就是它退回
        那个状态。
        """
        on_disk = {path.name for path in SHARED_DIR.glob("*.md")}
        registered = set(SHARED_FRAGMENTS.values())
        assert on_disk == registered

    def test_two_fill_sources_are_disjoint(self) -> None:
        """Context Builder 供给的变量与加载器供给的片段不得重叠。

        重叠会让两类故障混成一个报错：查「Context Builder 有没有供上
        所有变量」时会跟它要 shared 片段，而它不该知道那些存在。
        """
        assert not (CONTEXT_VARIABLES & set(SHARED_FRAGMENTS))

    @pytest.mark.parametrize("variable", sorted(SHARED_FRAGMENTS))
    def test_fragment_file_is_not_empty(self, variable: str) -> None:
        assert fragment_path(variable).read_text(encoding="utf-8").strip()


class TestPromptStructure:
    """规格 28.2 的五段结构。"""

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_five_sections_in_spec_order(self, agent_id: str) -> None:
        """含且仅含五个二级标题，顺序与 28.2 一致，无缺无增。"""
        for version_file in _version_files(PROMPTS_DIR / agent_id):
            text = version_file.read_text(encoding="utf-8")
            sections = tuple(m.group(1).strip() for m in _SECTION_PATTERN.finditer(text))
            assert sections == REQUIRED_SECTIONS, (
                f"{agent_id}/{version_file.name} 的段落是 {sections}，"
                f"规格 28.2 要求 {REQUIRED_SECTIONS}"
            )

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_placeholders_are_known(self, agent_id: str) -> None:
        """每个 `{{变量}}` 必须属于两个填充源之一，且必须是严格命名。

        先用宽松正则找出所有 {{...}} 结构，然后检查：
        1. 每个都能被严格正则匹配（捕获空格/大写/驼峰/短横线变体）
        2. 提取出的变量名都在 ALL_PROMPT_VARIABLES 里（有人负责填充）

        不在任何集合里的变量没人负责填，渲染后原样进模型。
        """
        for version_file in _version_files(PROMPTS_DIR / agent_id):
            text = version_file.read_text(encoding="utf-8")

            # 用宽松正则找出所有 {{...}} 结构
            all_placeholders = LOOSE_PLACEHOLDER.findall(text)

            # 每个都必须能被严格正则匹配
            malformed = []
            for placeholder in all_placeholders:
                if not STRICT_PLACEHOLDER.fullmatch(placeholder):
                    malformed.append(placeholder)

            assert not malformed, (
                f"{agent_id}/{version_file.name} 含非标准命名的占位符 {malformed}。"
                "占位符必须是 {{lowercase_underscore}} 格式，"
                "不能有空格、大写、驼峰或短横线。"
            )

            # 提取严格匹配的变量名，检查是否都已登记
            used = {m.group(1) for m in _VARIABLE_PATTERN.finditer(text)}
            unknown = used - ALL_PROMPT_VARIABLES
            assert not unknown, (
                f"{agent_id}/{version_file.name} 用了未登记的变量 {sorted(unknown)}。"
                "要么加进 prompt_registry 的对应集合，要么是拼写错误。"
            )

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_every_variable_declared_in_input_section(self, agent_id: str) -> None:
        """每个变量都要在 INPUT 段里声明过。

        防的是「prompt 里用了一个没人注入的变量」——渲染期表现为占位符
        原样进模型，模型看到字面量后会自己编内容，最难从输出反查。
        """
        for version_file in _version_files(PROMPTS_DIR / agent_id):
            text = version_file.read_text(encoding="utf-8")
            input_section = self._section_body(text, "INPUT")
            declared = {m.group(1) for m in _VARIABLE_PATTERN.finditer(input_section)}
            used = {m.group(1) for m in _VARIABLE_PATTERN.finditer(text)}
            missing = used - declared
            assert not missing, (
                f"{agent_id}/{version_file.name} 用了 {sorted(missing)} "
                "但没在 INPUT 段声明。INPUT 段是这份 prompt 的输入契约，"
                "漏声明意味着注入方不知道要供这个变量。"
            )

    @staticmethod
    def _section_body(text: str, name: str) -> str:
        matches = list(_SECTION_PATTERN.finditer(text))
        for index, match in enumerate(matches):
            if match.group(1).strip() != name:
                continue
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            return text[start:end]
        raise AssertionError(f"找不到 ## {name} 段")


class TestPromptExamples:
    """规格 28.2 的 EXAMPLES 段：正例必须真能被输出契约解析。"""

    def test_output_contracts_cover_all_agents(self) -> None:
        """OUTPUT_CONTRACTS 必须覆盖所有已落盘的 Agent。

        新增 Agent 后如果忘了在 OUTPUT_CONTRACTS 里加对应契约，
        该 Agent 的正例 JSON 永远不会被校验——而没人校验的正例比反例有害。
        """
        assert set(OUTPUT_CONTRACTS.keys()) == set(_agent_ids()), (
            "OUTPUT_CONTRACTS 与磁盘上的 Agent 目录不一致。"
            "新增 Agent 后必须在 OUTPUT_CONTRACTS 里添加对应的输出契约。"
        )

    def test_caller_owned_stubs_match_production(self) -> None:
        """补的字段必须与生产代码实际注入的字段完全一致。

        少补一个：正例过不了校验，测试变红——这种失效看得见。
        多补一个：正例里少写的那个字段被测试悄悄补上，于是「模型必须提供
        某字段」这条约束再也没人验证，而测试全绿——这种失效看不见，
        所以要正面钉住。
        """
        from agents.draft_revisor import CALLER_OWNED_FIELDS

        assert set(_CALLER_OWNED_STUBS["reviser"]) == set(CALLER_OWNED_FIELDS), (
            "reviser 的调用方字段清单与 draft_revisor.CALLER_OWNED_FIELDS 不一致。"
            "生产代码改了注入哪些字段时，这里要跟着改。"
        )

    @pytest.mark.parametrize("agent_id", sorted(OUTPUT_CONTRACTS))
    def test_positive_examples_validate(self, agent_id: str) -> None:
        """标为 `json` 的块必须通过该 Agent 的输出契约。

        一份解析期就被拒的「正例」比反例有害：反例标了「这是错的」，
        正例标了「照这样做」。

        校验前先补上生产代码会注入的调用方字段（见 `_CALLER_OWNED_STUBS`）：
        prompt 让模型别给这些值，正例也就不该有。
        """
        checked = 0

        for version_file in _version_files(PROMPTS_DIR / agent_id):
            from prompt_versions import version_usage

            usage = version_usage(agent_id, version_file.stem, _load_meta(PROMPTS_DIR / agent_id))
            contract = (
                ChapterPlanBundle if agent_id == "plot_planner" and usage == "compact"
                else ComprehensiveReviewReport if agent_id == "reviewer_editor" and usage == "comprehensive"
                else OUTPUT_CONTRACTS[agent_id]
            )
            text = version_file.read_text(encoding="utf-8")
            for info, block in _FENCE_PATTERN.findall(text):
                if info != "json":
                    continue
                payload = _fill_caller_owned(agent_id, json.loads(block))
                contract.model_validate(payload)
                checked += 1

        # 断言真的校验过东西。少了这一句，将来有人改了标记形式会让
        # 这条测试扫出 0 个块然后「通过」，比没有这条测试更危险。
        assert checked >= 1, (
            f"{agent_id} 的 prompt 里没有找到任何标为 ```json 的正例块。"
            "要么 EXAMPLES 段缺正例，要么围栏信息串的写法变了。"
        )

    @pytest.mark.parametrize("agent_id", sorted(OUTPUT_CONTRACTS))
    def test_negative_examples_are_marked_not_json(self, agent_id: str) -> None:
        """反例必须标成 `json-bad`，不能标成 `json`。

        规格 28.2 说反例是「必要时加 1 个」，不强制每个文件都有，
        所以这里不要求存在。但存在的反例不得被当成正例校验。

        注意不能用「解析失败即反例」来推断：intent_dispatcher 的反例
        （挑了最像的意图、confidence 给 0.88）结构完全合法，
        错在语义。靠解析结果分类会把它误判成正例。
        """
        for version_file in _version_files(PROMPTS_DIR / agent_id):
            text = version_file.read_text(encoding="utf-8")
            blocks = _FENCE_PATTERN.findall(text)
            for info, block in blocks:
                if info != "json-bad":
                    continue
                # 反例只要求是合法 JSON（否则读者也看不懂它在示范什么），
                # 不要求通过契约。
                json.loads(block)


class TestToolArgumentExamples:
    """工具对话的正例必须通过对应工具的参数模型。

    围栏标签是 `json-args-<工具名>`（见 `_TOOL_ARGS_FENCE` 的说明）。
    """

    def test_every_tool_arg_example_validates(self) -> None:
        from schemas.chat_tools import TOOL_ARGS, ToolName

        checked = 0
        unknown: list[str] = []
        for agent_id in _agent_ids():
            for version_file in _version_files(PROMPTS_DIR / agent_id):
                text = version_file.read_text(encoding="utf-8")
                for tool_name, block in _TOOL_ARGS_FENCE.findall(text):
                    if tool_name not in {n.value for n in ToolName}:
                        unknown.append(f"{version_file.name}:{tool_name}")
                        continue
                    TOOL_ARGS[ToolName(tool_name)].model_validate(json.loads(block))
                    checked += 1
        assert not unknown, (
            f"围栏里写了不存在的工具名：{unknown}。"
            "要么拼错了，要么工具已经改名而例子没跟上。"
        )
        assert checked >= 1, (
            "没有找到任何 `json-args-<工具名>` 围栏。"
            "工具对话的正例必须用这个标签，才能被对应的参数模型校验。"
        )

    def test_json_fences_are_not_used_for_tool_args(self) -> None:
        """工具参数不得标成 `json`。

        那会让它们被拿去校验 Agent 的输出契约（对 `conversation_responder`
        来说是 `ConversationReply`），必然失败；而失败信息指向「正例不合法」，
        真正的原因却是标签用错了。这条把原因钉在标签上。
        """
        from schemas.chat_tools import TOOL_ARGS, ToolName

        # 启发式：块里有工具参数独有的字段（fills / rationale / items）
        # 却标成了 json。宁可漏报也不要误报普通正例。
        tool_only_keys = {"fills", "rationale"}
        leaked: list[str] = []
        for agent_id in _agent_ids():
            for version_file in _version_files(PROMPTS_DIR / agent_id):
                text = version_file.read_text(encoding="utf-8")
                for info, block in _FENCE_PATTERN.findall(text):
                    if info != "json":
                        continue
                    try:
                        payload = json.loads(block)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if tool_only_keys & payload.keys() or (
                        "items" in payload and "options" in str(payload)
                    ) or "fills" in json.dumps(payload, ensure_ascii=False):
                        leaked.append(version_file.name)
        assert not leaked, (
            f"这些文件把工具参数标成了 ```json：{leaked}。"
            "应改为 ```json-args-<工具名>，否则会被拿去校验输出契约。"
        )


class TestMetaYaml:
    """规格 28.1 的 meta.yaml 字段，以及与数据库注册表的一致性。"""

    @staticmethod
    @pytest.fixture(scope="class")
    def agents_table(tmp_path_factory) -> dict[str, dict]:
        """从库里读 Agent 注册表。

        不在测试里另抄一份 agent_id / temperature 清单：抄的那份迟早与
        003_seed_agents.sql 不一致，而那时测试会「通过」，掩盖分歧。
        """
        database = make_test_db(tmp_path_factory.mktemp("meta"))
        try:
            return {
                row["agent_id"]: dict(row)
                for row in database.query_all(
                    "SELECT agent_id, capability_slot, temperature, "
                    "requires_structured_output FROM agents"
                )
            }
        finally:
            database.close()

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_required_fields_present(self, agent_id: str) -> None:
        meta = _load_meta(PROMPTS_DIR / agent_id)
        for field in REQUIRED_META_FIELDS:
            assert field in meta, f"{agent_id}/meta.yaml 缺字段 {field}"

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_agent_id_matches_directory(self, agent_id: str) -> None:
        """目录名即 agent_id（规格 28.1「每个 agent_id 一个目录」）。"""
        assert _load_meta(PROMPTS_DIR / agent_id)["agent_id"] == agent_id

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_agent_id_is_registered_in_database(
        self, agent_id: str, agents_table: dict[str, dict]
    ) -> None:
        """规格第 27 章末：新增 Agent 必须在数据库注册表里有记录。"""
        assert agent_id in agents_table, (
            f"{agent_id} 有 prompt 目录但不在 agents 表里。"
            "规格 27 章末要求同时更新第 7 章表格、第 27 章命名表与数据库注册表。"
        )

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_temperature_hint_matches_database(
        self, agent_id: str, agents_table: dict[str, dict]
    ) -> None:
        """meta.yaml 的建议温度必须等于 agents.temperature。

        两处给出不同温度不会让任何代码报错，只会让实际行为取决于
        哪一处被读到。
        """
        meta = _load_meta(PROMPTS_DIR / agent_id)
        assert meta["temperature_hint"] == pytest.approx(
            agents_table[agent_id]["temperature"]
        ), f"{agent_id}：meta.yaml 与 003_seed_agents.sql 的温度不一致"

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_requires_json_output_matches_database(
        self, agent_id: str, agents_table: dict[str, dict]
    ) -> None:
        """requires_structured_output=1 的 Agent，其 meta 必须要求 JSON。"""
        meta = _load_meta(PROMPTS_DIR / agent_id)
        expected = bool(agents_table[agent_id]["requires_structured_output"])
        assert meta["requires_json_output"] is expected

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_current_version_is_consistent(self, agent_id: str) -> None:
        """current_version 三方一致：文件存在、在 versions 列表里、有版本号。

        三者任一缺失都是加载期才炸的错误，静态可查就静态查。
        """
        agent_dir = PROMPTS_DIR / agent_id
        meta = _load_meta(agent_dir)
        current = meta["current_version"]

        assert (agent_dir / f"{current}.md").is_file(), (
            f"{agent_id}：current_version 是 {current}，但磁盘上没有 {current}.md"
        )
        listed = {entry["version"] for entry in meta["versions"]}
        assert current in listed, (
            f"{agent_id}：current_version 是 {current}，但它不在 versions 列表 {sorted(listed)} 里"
        )

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_every_version_file_is_listed(self, agent_id: str) -> None:
        """磁盘上的每个版本文件都要在 versions 里登记。

        规格 28.4：修改 prompt 必须新建版本文件、不覆盖旧版本。
        漏登记的版本在 UI 的版本切换里看不到。
        """
        agent_dir = PROMPTS_DIR / agent_id
        meta = _load_meta(agent_dir)
        listed = {entry["version"] for entry in meta["versions"]}
        on_disk = {path.stem for path in _version_files(agent_dir)}
        assert on_disk == listed

    @pytest.mark.parametrize("agent_id", _agent_ids())
    def test_version_entries_have_required_keys(self, agent_id: str) -> None:
        """规格 28.1：versions 每项含 version / created_at / note。"""
        for entry in _load_meta(PROMPTS_DIR / agent_id)["versions"]:
            assert {"version", "created_at", "note"} <= set(entry)
