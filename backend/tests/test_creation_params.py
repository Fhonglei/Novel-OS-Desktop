"""规格 29.2 项目级创作参数的完整契约与架构守卫。

覆盖标准（W12）：十个创作参数新建可设、之后可改，且始终是普通配置，
不得成为 Agent 或 Crew 的决策结果。

测试只使用 FastAPI ``TestClient`` 创建的临时运行目录，绝不连接真实运行库
``D:\\Novel-OS-Desktop-Data\\novel_os.db``。
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from main import create_app, generate_launch_token
from schemas.project import ProjectCreateRequest
from tests.test_architecture_guards import (
    TestAgentsCannotAccessDatabase as _AgentsDatabaseGuard,
)
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

BACKEND_ROOT = Path(__file__).resolve().parent.parent
AGENTS_ROOT = BACKEND_ROOT / "agents"

# 规格 29.2 是十个概念参数；scenes_per_chapter 在持久化层拆成上下限两列，
# 因此 API/数据库共有 11 个实际字段。
CREATION_PARAM_FIELDS = (
    "genre",
    "target_total_words",
    "chapter_target_words",
    "chapter_word_tolerance",
    "scenes_per_chapter_min",
    "scenes_per_chapter_max",
    "hook_required",
    "pov_mode",
    "revision_max_rounds",
    "candidate_count",
    "chapter_token_budget",
)

NON_DEFAULT_PARAMS: dict[str, Any] = {
    "genre": "science_fiction",
    "target_total_words": 880_000,
    "chapter_target_words": 3600,
    "chapter_word_tolerance": 0.12,
    "scenes_per_chapter_min": 3,
    "scenes_per_chapter_max": 6,
    "hook_required": False,
    "pov_mode": "first",
    "revision_max_rounds": 4,
    "candidate_count": 3,
    "chapter_token_budget": 90_000,
}

DB_DEFAULTS: dict[str, Any] = {
    "genre": "default",
    "target_total_words": None,
    "chapter_target_words": 3000,
    "chapter_word_tolerance": 0.20,
    "scenes_per_chapter_min": 2,
    "scenes_per_chapter_max": 4,
    "hook_required": True,
    "pov_mode": "third_limited",
    "revision_max_rounds": 2,
    "candidate_count": 1,
    "chapter_token_budget": None,
}

UPDATE_VALUES: dict[str, Any] = {
    "genre": "urban",
    "target_total_words": 1_200_000,
    "chapter_target_words": 4200,
    "chapter_word_tolerance": 0.25,
    "scenes_per_chapter_min": 4,
    "scenes_per_chapter_max": 8,
    "hook_required": True,
    "pov_mode": "third_omniscient",
    "revision_max_rounds": 5,
    "candidate_count": 4,
    "chapter_token_budget": 110_000,
}


@pytest.fixture
def client(temp_data_dir: Path):
    """使用临时目录启动应用生命周期；运行库路径不会进入本测试。"""
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _project_row(client: TestClient, project_id: str) -> dict[str, Any]:
    """直接从当前测试客户端的临时库读项目行，验证真实落库值。"""
    row = client.app.state.db.query_one(
        "SELECT * FROM projects WHERE project_id = ?", (project_id,)
    )
    assert row is not None
    return row


def _normalized_params(row: dict[str, Any]) -> dict[str, Any]:
    """把 SQLite 布尔整数转换成 API 语义，便于逐字段比较。"""
    values = {field: row[field] for field in CREATION_PARAM_FIELDS}
    values["hook_required"] = bool(values["hook_required"])
    return values


# ============================================================================
# (a) 新建可设
# ============================================================================


def test_create_accepts_all_ten_creation_params_and_persists_exact_values(
    client: TestClient,
) -> None:
    """显式传入十个概念参数（11 个字段），逐字段核对真实落库值。"""
    response = client.post(
        "/api/projects", json={"title": "星海余烬", **NON_DEFAULT_PARAMS}
    )

    assert response.status_code == 201
    project_id = response.json()["project_id"]
    assert _normalized_params(_project_row(client, project_id)) == NON_DEFAULT_PARAMS


def test_create_omitting_params_uses_schema_and_database_defaults(
    client: TestClient,
) -> None:
    """全部省略时，schema 的 genre 默认值与数据库其余默认值必须协同生效。"""
    request = ProjectCreateRequest(title="默认参数书")
    assert request.genre == DB_DEFAULTS["genre"]
    assert all(
        getattr(request, field) is None
        for field in CREATION_PARAM_FIELDS
        if field != "genre"
    )

    response = client.post("/api/projects", json={"title": "默认参数书"})

    assert response.status_code == 201
    project_id = response.json()["project_id"]
    assert _normalized_params(_project_row(client, project_id)) == DB_DEFAULTS


# ============================================================================
# (b) 之后可改
# ============================================================================


@pytest.mark.parametrize("field", CREATION_PARAM_FIELDS)
def test_each_creation_param_can_be_updated_without_overwriting_others(
    client: TestClient, field: str
) -> None:
    """逐字段 PUT；目标字段生效，未提交的十个字段保持原值。"""
    created = client.post(
        "/api/projects", json={"title": f"逐项更新-{field}", **NON_DEFAULT_PARAMS}
    )
    assert created.status_code == 201
    project_id = created.json()["project_id"]
    before = _normalized_params(_project_row(client, project_id))

    response = client.put(
        f"/api/projects/{project_id}", json={field: UPDATE_VALUES[field]}
    )

    assert response.status_code == 200, response.text
    after = _normalized_params(_project_row(client, project_id))
    expected = {**before, field: UPDATE_VALUES[field]}
    assert after == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("chapter_target_words", -1),
        ("chapter_word_tolerance", 1.01),
        ("revision_max_rounds", 11),
        ("candidate_count", 6),
        ("pov_mode", "second_person"),
    ],
)
def test_invalid_single_creation_param_update_is_rejected_without_writing(
    client: TestClient, field: str, value: Any
) -> None:
    """五类非法单字段值由 Pydantic 返回 422，且临时库内容不变。"""
    created = client.post(
        "/api/projects", json={"title": f"非法值-{field}", **NON_DEFAULT_PARAMS}
    )
    project_id = created.json()["project_id"]
    before = _normalized_params(_project_row(client, project_id))

    response = client.put(f"/api/projects/{project_id}", json={field: value})

    assert response.status_code == 422
    assert _normalized_params(_project_row(client, project_id)) == before


def test_update_rejects_scene_min_above_existing_max_with_chinese_error(
    client: TestClient,
) -> None:
    """局部更新也必须对合并后的场景范围校验，并返回明确中文错误。"""
    created = client.post(
        "/api/projects", json={"title": "场景范围", **NON_DEFAULT_PARAMS}
    )
    project_id = created.json()["project_id"]
    before = _normalized_params(_project_row(client, project_id))

    response = client.put(
        f"/api/projects/{project_id}", json={"scenes_per_chapter_min": 7}
    )

    assert response.status_code == 400
    message = response.json()["detail"]["message"]
    assert "场景数下限" in message and "大于上限" in message
    assert _normalized_params(_project_row(client, project_id)) == before


def test_partial_update_does_not_reset_non_nullable_genre_default(
    client: TestClient,
) -> None:
    """回归守卫：只改单章字数时，genre 不得被父模型默认值覆盖。"""
    created = client.post(
        "/api/projects", json={"title": "题材保持", "genre": "mystery"}
    )
    project_id = created.json()["project_id"]

    response = client.put(
        f"/api/projects/{project_id}", json={"chapter_target_words": 3900}
    )

    assert response.status_code == 200
    assert response.json()["genre"] == "mystery"
    assert _project_row(client, project_id)["genre"] == "mystery"


# ============================================================================
# (c) 架构守卫：普通配置，不是 Agent 决策
# ============================================================================


def _agent_python_files() -> list[Path]:
    return sorted(
        path
        for path in AGENTS_ROOT.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _exact_identifiers_and_strings(path: Path) -> set[str]:
    """收集 AST 标识符与完整字符串值，避免 substring 扫描误报。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    found.update(
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    )
    found.update(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    return found


def _declared_agent_output_models() -> set[type[BaseModel]]:
    """从 Agent 构造器的 ``output_schema=...`` 实参解析实际输出模型。"""
    models: set[type[BaseModel]] = set()
    for path in _agent_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports: dict[str, tuple[str, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    imports[alias.asname or alias.name] = (node.module, alias.name)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "output_schema" or not isinstance(keyword.value, ast.Name):
                    continue
                imported = imports.get(keyword.value.id)
                if imported is None:
                    continue
                module_name, object_name = imported
                candidate = getattr(importlib.import_module(module_name), object_name)
                if isinstance(candidate, type) and issubclass(candidate, BaseModel):
                    models.add(candidate)
    return models


def _model_types(annotation: Any) -> set[type[BaseModel]]:
    """从 ``list[Model]``、Union 等任意类型注解中递归找 Pydantic 模型。"""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {annotation}
    found: set[type[BaseModel]] = set()
    for argument in get_args(annotation):
        found.update(_model_types(argument))
    return found


def _recursive_model_field_names(model: type[BaseModel]) -> set[str]:
    """递归收集 Pydantic 输出模型及其嵌套模型的声明字段。"""
    found: set[str] = set()
    pending = [model]
    seen: set[type[BaseModel]] = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        found.update(current.model_fields)
        for field in current.model_fields.values():
            pending.extend(_model_types(field.annotation))
    return found


# 规格 29.3：「prompt 中把目标字数作为软约束给出」。写手必须知道用户设的
# 单章目标，否则会被按一个它没见过的数字判成「没写完」（见
# test_prose_writer_knows_target_words.py）。这是**输入约束**，不是决策字段：
# Agent 不能改这个数，也不能把它写进输出 Schema。扫描因此排除这两个名字，
# 输出侧仍由下面那条 `test_agent_output_schemas_exclude_all_creation_param_fields`
# 钉死。
_INPUT_CONSTRAINT_FIELDS = frozenset({
    "chapter_target_words",
    "chapter_word_tolerance",
})


def test_agents_do_not_reference_creation_params_as_decision_fields() -> None:
    """agents/ 实现不得把 29.2 配置项当成自己的决策结果。

    输入侧允许写手读目标字数（规格 29.3）；输出侧任何字段都不许出现十参数。
    """
    violations: list[str] = []
    forbidden = (set(CREATION_PARAM_FIELDS) | {"scenes_per_chapter"}) - _INPUT_CONSTRAINT_FIELDS
    for path in _agent_python_files():
        hits = forbidden & _exact_identifiers_and_strings(path)
        if hits:
            relative = path.relative_to(BACKEND_ROOT).as_posix()
            violations.append(f"{relative}: {sorted(hits)}")

    assert not violations, (
        "29.2 创作参数是普通配置项，不得成为 Agent 的输入决策字段或返回字段：\n"
        + "\n".join(f"  - {item}" for item in violations)
    )


def test_agent_output_schemas_exclude_all_creation_param_fields() -> None:
    """实际传给 Agent 的 Pydantic 输出 Schema（含嵌套模型）不得含十参数。"""
    output_models = _declared_agent_output_models()
    assert output_models, "agents/ 中没有解析到任何 output_schema，扫描路径可能已失效"

    forbidden = set(CREATION_PARAM_FIELDS) | {"scenes_per_chapter"}
    violations = {
        model.__name__: sorted(forbidden & _recursive_model_field_names(model))
        for model in output_models
        if forbidden & _recursive_model_field_names(model)
    }
    assert not violations, (
        "Agent 输出 Schema 不得把 29.2 普通配置项变成模型决策结果："
        f"{violations}"
    )


def test_output_schema_guard_detects_nested_creation_param_field() -> None:
    """守卫自检：嵌套模型里的配置字段也必须被抓到。

    与 ``test_architecture_guards.py`` 的 ``test_guard_detects_violation``
    同理——永远通过的守卫比没有守卫更危险。规格 29.2 的参数如果被塞进
    Agent 输出，最可能的位置正是嵌套的提案条目而不是顶层模型。
    """

    class _NestedDecision(BaseModel):
        pov_mode: str

    class _AgentOutput(BaseModel):
        items: list[_NestedDecision]

    fields = _recursive_model_field_names(_AgentOutput)

    assert "pov_mode" in fields, "递归扫描没能深入嵌套模型，守卫会漏报"
    assert set(CREATION_PARAM_FIELDS) & fields


def test_creation_param_write_path_is_router_to_project_service_to_state_manager() -> None:
    """项目参数唯一生产写链必须是 Router → ProjectService → StateManager。"""
    expected_callers = {
        "api/projects_router.py",
        "services/project_service.py",
    }
    caller_files: set[str] = set()
    forbidden_callers: list[str] = []

    for path in BACKEND_ROOT.rglob("*.py"):
        if ".venv" in path.parts or "__pycache__" in path.parts or "tests" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        relative = path.relative_to(BACKEND_ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {"create_project", "update_project"}:
                continue
            caller_files.add(relative)
            if relative not in expected_callers:
                forbidden_callers.append(
                    f"{relative}:{node.lineno} 调用了 {node.func.attr}()"
                )

    assert caller_files == expected_callers
    assert not forbidden_callers, (
        "创作参数写入不得绕过 ProjectService，也不得经过 Agent/Crew：\n"
        + "\n".join(f"  - {item}" for item in forbidden_callers)
    )

    state_text = (BACKEND_ROOT / "database" / "state_manager.py").read_text(
        encoding="utf-8"
    )
    assert "INSERT INTO projects" in state_text
    assert "UPDATE projects SET" in state_text


def test_agents_and_crews_database_access_guard_is_reused() -> None:
    """复用全局架构守卫：agents/ 与 workflows/crews/ 不得访问数据库。

    直接调用 ``tests/test_architecture_guards.py`` 的
    ``TestAgentsCannotAccessDatabase.test_no_forbidden_imports``，
    不重写同一套扫描逻辑。别名导入是为了避免 pytest 把被复用的类
    在本文件里重复收集一遍。
    """
    _AgentsDatabaseGuard().test_no_forbidden_imports()
