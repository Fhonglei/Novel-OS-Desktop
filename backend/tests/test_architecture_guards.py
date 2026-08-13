"""架构守卫测试。

规格依据：
- 最高原则 11：State Manager 是唯一 Canon 写入口。
- 最高原则 12：Agent 不能直接修改正式数据库 Canon。
- 第 7.5 节：所有 Agent 只能读取 Context Builder 提供的 ContextPacket，
  不得自行查库。
- 第 9.7 节第 3、5 条：不用 CrewAI 的 Tools 让 Agent 自行查库；不让 Crew 写数据库。
- docs/phase-0-design.md 第 14 项风险 3 的应对措施 2。

## 为什么要有这种测试

「只有 State Manager 能写 Canon」是架构约定，语言本身不强制。
项目有 30 个 Agent、20+ 工作流节点、40+ API 接口，任何一处图省事直接写库，
就破坏了整个可信性基础——而且这种错误不会立刻报错，
会在几十章之后表现为「设定莫名其妙变了」，届时极难追查。

这条测试在每次 pytest 时都跑，比 code review 可靠。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parent.parent

#: Agent 与 Crew 实现所在目录。这些目录下的代码不得直接访问数据库。
RESTRICTED_DIRS = (
    BACKEND_ROOT / "agents",
    BACKEND_ROOT / "workflows" / "crews",
)

#: 禁止导入的模块。Agent 只读 ContextPacket，由节点在外部组装好。
FORBIDDEN_IMPORTS = frozenset({
    "sqlite3",
    "database",
    "database.connection",
    "database.state_manager",
    "database.repositories",
    "database.search",
    "database.migrations",
})

#: 禁止出现的模块内属性名，覆盖 `from database import state_manager` 这种写法。
FORBIDDEN_NAMES = frozenset({
    "StateManager",
    "Database",
    "ChapterRepository",
    "BibleRepository",
    "FactRepository",
})


def _python_files(directory: Path) -> list[Path]:
    """目录下所有 .py 文件。目录不存在则返回空列表。"""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _collect_imports(tree: ast.AST) -> set[str]:
    """收集模块里的全部导入名。"""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
                # 同时记录顶层包：import database.state_manager -> database
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module)
                found.add(node.module.split(".")[0])
                # from database import state_manager -> database.state_manager
                for alias in node.names:
                    found.add(f"{node.module}.{alias.name}")
    return found


def _imported_names(tree: ast.AST) -> set[str]:
    """收集 from X import Name 里的 Name。"""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def _restricted_files() -> list[Path]:
    files: list[Path] = []
    for directory in RESTRICTED_DIRS:
        files.extend(_python_files(directory))
    return files


def _scannable_files(
    *, skip_tests: bool = True, skip: set[str] | None = None
) -> list[tuple[Path, str]]:
    """backend/ 下值得扫描的 .py 文件，返回 (绝对路径, 相对路径) 对。

    跳过 __pycache__、.venv，可选跳过 tests/ 与指定的白名单文件。
    """
    skip = skip or set()
    results: list[tuple[Path, str]] = []

    for path in BACKEND_ROOT.rglob("*.py"):
        if "__pycache__" in path.parts or ".venv" in path.parts:
            continue
        relative = path.relative_to(BACKEND_ROOT).as_posix()
        if skip_tests and relative.startswith("tests/"):
            continue
        if relative in skip:
            continue
        results.append((path, relative))

    return results


def _sql_string_constants(path: Path) -> list[str]:
    """提取文件里所有**非文档字符串**的字符串常量。

    SQL 语句在 Python 里一定是字符串常量。用 ast 提取而非全文正则，
    好处是自动排除注释与文档字符串——否则守卫会把「解释自己不违规」
    的说明文字当成违规（早期版本就踩了这个坑）。

    做法：先收集所有模块、类、函数的文档字符串节点，
    再遍历全部字符串常量并排除它们。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    # 收集文档字符串节点的 id，稍后排除。
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = getattr(node, "body", None)
            if not body:
                continue
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstring_nodes.add(id(first.value))

    constants: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstring_nodes
        ):
            constants.append(node.value)

    return constants


class TestAgentsCannotAccessDatabase:
    """Agent 与 Crew 不得直接访问数据库。"""

    def test_restricted_dirs_exist(self) -> None:
        """agents/ 必须存在。

        workflows/crews/ 在 Phase 8 落地 Crew 时创建，此时可以不存在。
        """
        assert (BACKEND_ROOT / "agents").is_dir(), "backend/agents/ 目录不存在"

    def test_no_forbidden_imports(self) -> None:
        violations: list[str] = []

        for path in _restricted_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imports = _collect_imports(tree)

            for forbidden in FORBIDDEN_IMPORTS & imports:
                violations.append(
                    f"{path.relative_to(BACKEND_ROOT)} 导入了 {forbidden}"
                )

            for forbidden in FORBIDDEN_NAMES & _imported_names(tree):
                violations.append(
                    f"{path.relative_to(BACKEND_ROOT)} 导入了 {forbidden}"
                )

        assert not violations, (
            "以下文件违反了架构约定：Agent 与 Crew 只能读 ContextPacket，"
            "不得自行查库或写库（规格 7.5、9.7 第 3、5 条、最高原则 11、12）。\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫本身必须真的能抓到违规。

        没有这条测试，上面那条可能因为解析逻辑写错而永远通过——
        一个永远通过的守卫比没有守卫更危险。
        """
        bad_file = tmp_path / "bad_agent.py"
        bad_file.write_text(
            "from database.state_manager import StateManager\n"
            "def run(): return StateManager\n",
            encoding="utf-8",
        )

        tree = ast.parse(bad_file.read_text(encoding="utf-8"))
        imports = _collect_imports(tree)
        names = _imported_names(tree)

        assert FORBIDDEN_IMPORTS & imports, "守卫没能识别出被禁止的模块导入"
        assert FORBIDDEN_NAMES & names, "守卫没能识别出被禁止的名字导入"

    def test_guard_allows_clean_agent(self, tmp_path: Path) -> None:
        """正常的 Agent 写法不应被误报。"""
        good_file = tmp_path / "good_agent.py"
        good_file.write_text(
            "from schemas.context import ContextPacket\n"
            "from providers.base import ModelProvider\n"
            "def run(packet: ContextPacket, provider: ModelProvider): ...\n",
            encoding="utf-8",
        )

        tree = ast.parse(good_file.read_text(encoding="utf-8"))
        assert not (FORBIDDEN_IMPORTS & _collect_imports(tree))
        assert not (FORBIDDEN_NAMES & _imported_names(tree))


class TestStateManagerIsSoleWriter:
    """只有 State Manager 能把 status 写成 canon。"""

    def test_only_state_manager_writes_canon_status(self) -> None:
        """找出把 status **写成** 'canon' 的 SQL。

        只查写入形态，不查读取：
        - `SET status = 'canon'`         UPDATE 写入 -> 违规
        - `WHERE status = 'canon'`       读取过滤   -> 允许（Repository 要按 Canon 筛）

        允许出现写入的位置只有 database/state_manager.py。

        **扫的是 SQL 字符串常量，不是原始文本。** 早期版本直接扫全文，
        结果把 model_config_store.py 文档字符串里「本模块不碰
        `SET status = 'canon'`」这句说明当成了违规——守卫匹配到了
        解释自己不违规的文字。用 ast 提取字符串常量能避开注释与文档字符串。
        """
        allowed_files = {"database/state_manager.py"}
        write_patterns = ("set status = 'canon'", "set status='canon'")

        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True, skip=allowed_files):
            for sql in _sql_string_constants(path):
                normalized = " ".join(sql.lower().split())
                for pattern in write_patterns:
                    if pattern in normalized:
                        violations.append(f"{relative} 含 {pattern!r}")

        assert not violations, (
            "以下文件出现了把 status 写成 'canon' 的语句，"
            "但只有 State Manager 能写 Canon（规格最高原则 11）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_canon_insert_only_in_state_manager(self) -> None:
        """INSERT 时直接写 'canon' 的语句也只能在 State Manager 里。

        判据：**同一条** SQL 字符串里同时含 `INSERT INTO` 与 `'canon'`。

        早期版本的判据是「同一文件里同时出现」，太宽——
        model_config_store.py 有 `INSERT INTO vector_outbox`（应用设置）
        与 `WHERE status = 'canon'`（读取 Canon 资产来排重建任务），
        两者毫无关系却被判为违规。收紧到单条语句级别后既不误报，
        又仍能抓住真正的越权写入：真要绕过 State Manager 写 Canon，
        `INSERT` 与 `'canon'` 必然在同一条语句里。
        """
        allowed_files = {"database/state_manager.py"}

        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True, skip=allowed_files):
            for sql in _sql_string_constants(path):
                normalized = " ".join(sql.lower().split())
                if "insert into" in normalized and "'canon'" in normalized:
                    violations.append(f"{relative}：{normalized[:90]}")

        assert not violations, (
            "以下 SQL 语句同时含 INSERT INTO 与 'canon' 字面量，"
            "疑似绕过 State Manager 直接写 Canon（规格最高原则 11）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_canon_guard_detects_real_violation(self, tmp_path: Path) -> None:
        """守卫必须真能抓到越权写入。

        收紧判据后要证明它没有变成永远通过的空壳。
        """
        bad_file = tmp_path / "sneaky.py"
        bad_file.write_text(
            'def promote(db, asset_id):\n'
            '    db.execute("UPDATE bible_assets SET status = \'canon\' WHERE asset_id = ?", (asset_id,))\n'
            '    db.execute("INSERT INTO bible_assets (asset_id, status) VALUES (?, \'canon\')", (asset_id,))\n',
            encoding="utf-8",
        )

        found_update = False
        found_insert = False
        for sql in _sql_string_constants(bad_file):
            normalized = " ".join(sql.lower().split())
            if "set status = 'canon'" in normalized:
                found_update = True
            if "insert into" in normalized and "'canon'" in normalized:
                found_insert = True

        assert found_update, "守卫没能抓到 UPDATE ... SET status = 'canon'"
        assert found_insert, "守卫没能抓到 INSERT ... 'canon'"

    def test_canon_guard_ignores_docstrings_and_comments(self, tmp_path: Path) -> None:
        """文档字符串与注释里提到这些模式不算违规。

        这正是早期版本误报的原因，用一条测试钉住修复。
        """
        innocent = tmp_path / "innocent.py"
        innocent.write_text(
            '"""本模块不写 Canon。\n\n'
            "架构守卫检查的是 `SET status = 'canon'` 只出现在 state_manager.py。\n"
            '"""\n'
            "# 注释里也提一下 INSERT INTO ... 'canon'\n"
            'def read_canon(db):\n'
            '    return db.query_all("SELECT * FROM bible_assets WHERE status = \'canon\'")\n',
            encoding="utf-8",
        )

        for sql in _sql_string_constants(innocent):
            normalized = " ".join(sql.lower().split())
            assert "set status = 'canon'" not in normalized
            assert not ("insert into" in normalized and "'canon'" in normalized)

    def test_service_and_api_layers_never_write_bible_assets(self) -> None:
        """Service 与 API 层不得直接写 Story Bible 的表。

        Phase 3 新增了 2 个 Service、2 个路由文件、约 34 个接口。
        任何一处图省事直连数据库写资产，就绕过了「Canon 必须有用户确认
        且必须写变更历史」这两条硬规则——而且不会立刻报错，
        会在几十章之后表现为「设定莫名其妙变了」。

        判据：`services/` 与 `api/` 下的 SQL 字符串常量里，
        不得出现对这四张表的 INSERT / UPDATE / DELETE。
        读取（SELECT）是允许的——但正常应该走 Repository。
        """
        guarded_tables = (
            "bible_assets",
            "bible_asset_history",
            "bible_asset_lifecycle",
            "asset_tags",
        )
        write_verbs = ("insert into", "update", "delete from")

        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            if not (relative.startswith("services/") or relative.startswith("api/")):
                continue
            for sql in _sql_string_constants(path):
                normalized = " ".join(sql.lower().split())
                if not any(verb in normalized for verb in write_verbs):
                    continue
                for table in guarded_tables:
                    if table in normalized:
                        violations.append(f"{relative}：{normalized[:90]}")

        assert not violations, (
            "Service 与 API 层不得直接写 Story Bible 的表，"
            "所有写入必须经 State Manager（规格最高原则 11、12）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_bible_write_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫必须真能抓到绕过 State Manager 的写入。"""
        bad_file = tmp_path / "sneaky_service.py"
        bad_file.write_text(
            "def rename(db, asset_id, name):\n"
            '    db.execute("UPDATE bible_assets SET name = ? WHERE asset_id = ?", (name, asset_id))\n',
            encoding="utf-8",
        )

        found = False
        for sql in _sql_string_constants(bad_file):
            normalized = " ".join(sql.lower().split())
            if "update" in normalized and "bible_assets" in normalized:
                found = True

        assert found, "守卫没能抓到绕过 State Manager 的 UPDATE bible_assets"

    def test_active_asset_reads_go_through_the_view(self) -> None:
        """Repository 的正常资产查询必须走 `active_bible_assets` 视图。

        视图排除了被拒绝与已删除的资产（迁移 004）。漏一处 WHERE 条件
        就会让回收站里的设定重新进入 Canon 上下文（规格最高原则 17），
        而这类错误在几十章后才会显现。

        判据：`repositories.py` 里 `FROM bible_assets` 只允许出现在
        显式查询归档的方法里——它们必须 JOIN 生命周期表，
        因此同一条 SQL 里一定含 `bible_asset_lifecycle`。
        """
        repo_file = BACKEND_ROOT / "database" / "repositories.py"

        violations: list[str] = []
        for sql in _sql_string_constants(repo_file):
            normalized = " ".join(sql.lower().split())
            if "from bible_assets" not in normalized:
                continue
            if "bible_asset_lifecycle" not in normalized:
                violations.append(normalized[:110])

        assert not violations, (
            "以下查询直接读了 bible_assets 基表却没有关联生命周期表，"
            "会把已拒绝 / 已删除的资产当成有效设定返回：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_repositories_have_no_write_methods(self) -> None:
        """Repository 只暴露读方法。

        方法名不得以 create / update / delete / insert / save / commit / promote 开头。
        """
        repo_file = BACKEND_ROOT / "database" / "repositories.py"
        tree = ast.parse(repo_file.read_text(encoding="utf-8"), filename=str(repo_file))

        write_prefixes = (
            "create", "update", "delete", "insert", "save",
            "commit", "promote", "write", "set_", "put",
        )

        violations: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if item.name.startswith("_"):
                        continue
                    if item.name.lower().startswith(write_prefixes):
                        violations.append(f"{node.name}.{item.name}")

        assert not violations, (
            "Repository 只能有读方法，写操作必须走 State Manager。"
            f"发现疑似写方法：{violations}"
        )


class TestTelemetryStaysOff:
    """遥测关闭不能被后续代码破坏（规格 9.8）。"""

    def test_main_sets_telemetry_before_any_import(self) -> None:
        """main.py 顶部必须在导入任何模块前关掉遥测。

        telemetry.py 在模块导入期就构造 provider 与 BatchSpanProcessor，
        等 import crewai 完成再设环境变量就晚了。
        """
        main_file = BACKEND_ROOT / "main.py"
        tree = ast.parse(main_file.read_text(encoding="utf-8"), filename=str(main_file))

        telemetry_set_at: int | None = None
        first_non_os_import_at: int | None = None

        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module_names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                if module_names == ["os"]:
                    continue
                if first_non_os_import_at is None:
                    first_non_os_import_at = node.lineno

            # 找 os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Attribute)
                        and target.value.attr == "environ"
                    ):
                        if telemetry_set_at is None:
                            telemetry_set_at = node.lineno

        assert telemetry_set_at is not None, "main.py 顶部没有设置遥测环境变量"
        assert first_non_os_import_at is not None
        assert telemetry_set_at < first_non_os_import_at, (
            f"遥测环境变量在第 {telemetry_set_at} 行设置，"
            f"但第 {first_non_os_import_at} 行已经有其他 import。"
            "必须早于所有非 os 的导入（规格 9.8）。"
        )

    @pytest.mark.parametrize("var", [
        "CREWAI_DISABLE_TELEMETRY",
        "OTEL_SDK_DISABLED",
        "CREWAI_DISABLE_TRACKING",
    ])
    def test_main_sets_all_three_switches(self, var: str) -> None:
        text = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
        assert var in text, f"main.py 未设置 {var}"


class TestNoHardcodedModels:
    """规格最高原则 15：不允许硬编码 API Key、供应商或具体模型。"""

    #: 真实模型名的特征片段。出现在生产代码里就是违规。
    SUSPICIOUS_MODEL_FRAGMENTS = (
        "claude-3", "claude-4", "claude-opus", "claude-sonnet", "claude-haiku",
        "gpt-4", "gpt-5", "gpt-3.5",
        "deepseek-chat", "deepseek-reasoner",
        "text-embedding-ada", "text-embedding-3",
    )

    #: 本守卫文件自身必须排除：它把要查的片段作为字面量写在上面，
    #: 不排除就会永远自己命中自己。
    SELF_PATH = "tests/test_architecture_guards.py"

    def test_no_real_model_names_in_production_code(self) -> None:
        violations: list[str] = []

        for path in BACKEND_ROOT.rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            relative = path.relative_to(BACKEND_ROOT).as_posix()
            if relative == self.SELF_PATH:
                continue

            text = path.read_text(encoding="utf-8").lower()
            for fragment in self.SUSPICIOUS_MODEL_FRAGMENTS:
                if fragment in text:
                    violations.append(f"{relative} 含 {fragment}")

        assert not violations, (
            "代码中不得出现任何真实模型名，模型一律由用户在 UI 中配置"
            "（规格最高原则 15、16）：\n" + "\n".join(f"  - {v}" for v in violations)
        )

    def test_no_hardcoded_api_keys(self) -> None:
        """不得出现形似真实 API Key 的字面量。

        测试文件里用于验证脱敏逻辑的假 Key 是允许的——
        `mask_api_key` 必须有输入才能测。因此只查生产代码。
        """
        key_prefixes = ("sk-ant-api", "sk-proj-", "sk-or-v1-")

        violations: list[str] = []
        for path in BACKEND_ROOT.rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            relative = path.relative_to(BACKEND_ROOT).as_posix()
            if relative.startswith("tests/"):
                continue

            text = path.read_text(encoding="utf-8")
            for prefix in key_prefixes:
                if prefix in text:
                    violations.append(f"{relative} 含 {prefix}")

        assert not violations, (
            "生产代码中不得硬编码 API Key（规格最高原则 15）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_model_name_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫必须真能抓到硬编码模型名。

        与 test_guard_detects_violation 同理：永远通过的守卫比没有守卫更危险。
        用拼接构造被查片段，避免这个文件自身被上面的扫描命中。
        """
        fragment = "claude-" + "3-opus"
        bad_file = tmp_path / "bad_config.py"
        bad_file.write_text(f'DEFAULT_MODEL = "{fragment}"\n', encoding="utf-8")

        text = bad_file.read_text(encoding="utf-8").lower()
        assert any(f in text for f in self.SUSPICIOUS_MODEL_FRAGMENTS), (
            "守卫没能识别出硬编码的真实模型名"
        )
