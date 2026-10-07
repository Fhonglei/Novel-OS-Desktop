"""「哪些 Agent 未实现」这份清单必须与代码事实一致。

`schemas/agent_catalog.py` 的 `UNIMPLEMENTED_AGENT_IDS` 是手写常量（为什么不在
运行时读 prompt 目录，见那个文件头）。手写清单的风险是漂移：将来实现了其中
某一个，加了 prompt 目录、接进了编排图，却忘了从清单里删——那个 Agent 就会
一直被 UI 藏在「规划中」，它的绑定入口也被后端拒掉，用户没法给它单独配模型。

所以这里把清单双向钉在两条代码事实上：

1. **prompt 目录**：清单内的一个都没有 `prompts/<agent_id>/`，清单外的每一个都有。
   Planning Crew 的 `plot_planner`、`narrative_line_keeper` 属于后者——它们在用，
   也有 prompt 目录，判据不能误伤它们。
2. **生产代码引用**：清单内的 agent_id 不出现在 `agents/`、`workflows/`、`main.py`
   的字符串字面量里，也不在开写预检清单 `REQUIRED_GENERATION_AGENT_IDS` 里。
   有人用到了它，它就不再是「未实现」。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from schemas.agent_catalog import UNIMPLEMENTED_AGENT_IDS, is_implemented
from tests.conftest_db import make_test_db

_BACKEND = Path(__file__).resolve().parent.parent
#: 源码树里的 prompt 目录。刻意不用 `prompt_versions.PROMPTS_ROOT`：那个可以被
#: 环境变量改到别处，而这里要验的是「代码里有没有」，不是「这次运行指向哪」。
_PROMPTS = _BACKEND / "prompts"


@pytest.fixture
def seeded_agent_ids(tmp_path: Path) -> set[str]:
    db = make_test_db(tmp_path)
    try:
        return {row["agent_id"] for row in db.query_all("SELECT agent_id FROM agents")}
    finally:
        db.close()


def _prompt_dir_ids() -> set[str]:
    return {
        path.name
        for path in _PROMPTS.iterdir()
        if path.is_dir() and path.name != "shared" and (path / "meta.yaml").is_file()
    }


def test_unimplemented_list_only_names_seeded_agents(seeded_agent_ids: set[str]) -> None:
    """清单里的 id 必须真的在 agents 表里。拼错一个等于那一个没被标出来。"""
    unknown = UNIMPLEMENTED_AGENT_IDS - seeded_agent_ids
    assert not unknown, f"UNIMPLEMENTED_AGENT_IDS 里有不存在的 agent_id：{sorted(unknown)}"


def test_unimplemented_agents_have_no_prompt_dir() -> None:
    """清单内的 Agent 有了 prompt 目录，说明有人开始实现它了，清单该更新。"""
    with_prompt = UNIMPLEMENTED_AGENT_IDS & _prompt_dir_ids()
    assert not with_prompt, (
        f"{sorted(with_prompt)} 已经有 prompts/<agent_id>/ 目录，却还在 "
        "schemas/agent_catalog.py 的 UNIMPLEMENTED_AGENT_IDS 里。实现了就从清单删掉，"
        "否则 UI 会一直把它藏在「规划中」，绑定入口也会被后端拒绝。"
    )


def test_every_implemented_agent_has_a_prompt_dir(seeded_agent_ids: set[str]) -> None:
    """清单外的每个 Agent 都要有 prompt 目录。

    反方向的守卫：种子表新加了一个 Agent 却没有实现（没有 prompt），又没进清单，
    UI 就会把它当成可用的 Agent 显示、算进分母——正是这份清单要消除的误导。
    """
    missing = {
        agent_id
        for agent_id in seeded_agent_ids
        if is_implemented(agent_id)
    } - _prompt_dir_ids()
    assert not missing, (
        f"{sorted(missing)} 不在 UNIMPLEMENTED_AGENT_IDS 里，却没有 prompts/<agent_id>/ 目录。"
        "要么补上实现，要么把它加进 schemas/agent_catalog.py 的清单。"
    )


def test_crew_members_are_not_misclassified() -> None:
    """Planning Crew 的成员在用，不能被判成未实现。

    它们没有独立的 Agent 类（由 Crew 构造），最容易被「有没有 Agent 类」
    这类判据误伤，所以单独钉住。
    """
    for agent_id in ("plot_planner", "narrative_line_keeper"):
        assert is_implemented(agent_id)
        assert (_PROMPTS / agent_id / "meta.yaml").is_file()


def _string_literals(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_unimplemented_agents_are_not_referenced_by_production_paths() -> None:
    """编排图、Agent 实现、Crew、应用装配里不出现这些 agent_id。

    看字符串字面量而不是 grep 全文：注释与 docstring 里提到它们（例如解释
    「本次没跑可能是 Router 的判断」）不算用到。docstring 也是字符串常量，
    所以只认**恰好等于** agent_id 的那种字面量——那才是构造或查表用的。
    """
    files = [
        *(_BACKEND / "agents").rglob("*.py"),
        *(_BACKEND / "workflows").rglob("*.py"),
        *(_BACKEND / "runtime").rglob("*.py"),
        _BACKEND / "main.py",
    ]
    offenders: dict[str, list[str]] = {}
    for path in files:
        hits = UNIMPLEMENTED_AGENT_IDS & _string_literals(path)
        if hits:
            offenders[str(path.relative_to(_BACKEND))] = sorted(hits)
    assert not offenders, (
        f"生产代码用到了清单里的 Agent：{offenders}。它不再是未实现，"
        "请从 schemas/agent_catalog.py 的 UNIMPLEMENTED_AGENT_IDS 里删掉。"
    )


def test_preflight_list_excludes_unimplemented_agents() -> None:
    from services.chapter_operations_service import REQUIRED_GENERATION_AGENT_IDS

    overlap = UNIMPLEMENTED_AGENT_IDS & set(REQUIRED_GENERATION_AGENT_IDS)
    assert not overlap, f"开写预检要求这些 Agent 可解析，但它们在未实现清单里：{sorted(overlap)}"
