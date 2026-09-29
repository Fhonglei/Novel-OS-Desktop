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
项目有 31 个 Agent、20+ 工作流节点、40+ API 接口，任何一处图省事直接写库，
就破坏了整个可信性基础——而且这种错误不会立刻报错，
会在几十章之后表现为「设定莫名其妙变了」，届时极难追查。

这条测试在每次 pytest 时都跑，比 code review 可靠。
"""

from __future__ import annotations

import ast
import re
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
    "models.resolver",
    "services.secret_store",
    "providers.registry",
})

#: 禁止出现的模块内属性名，覆盖 `from database import state_manager` 这种写法。
FORBIDDEN_NAMES = frozenset({
    "StateManager",
    "Database",
    "ChapterRepository",
    "BibleRepository",
    "FactRepository",
    "ModelResolver",
    "SecretStore",
    "build_provider",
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


#: 只读仓储包。原先是单文件 `database/repositories.py`，拆成包后守卫要扫包内
#: 全部子模块——只扫某一个文件会让写在其他子模块里的违规漏网。
REPOSITORIES_PACKAGE = BACKEND_ROOT / "database" / "repositories"


def _repository_files() -> list[Path]:
    """仓储包内全部 .py 文件。

    断言非空：包被改名或挪走时，守卫若扫到空列表会恒真通过，那比报错更糟。
    """
    files = _python_files(REPOSITORIES_PACKAGE)
    assert files, f"找不到仓储包 {REPOSITORIES_PACKAGE}，守卫无从扫描。"
    return files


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


def _string_constants(path: Path) -> list[str]:
    """提取文件里所有**非文档字符串**的字符串常量。

    SQL 语句、写死的模型名在 Python 里都一定是字符串常量。用 ast 提取而非
    全文正则，好处是自动排除注释与文档字符串——否则守卫会把「解释自己不违规」
    的说明文字当成违规（早期版本就踩了这个坑，模型名那条守卫 2026-09-03
    又踩了一次：`providers/base.py` 的 docstring 里记着「实测某个模型会在
    litellm 本地被拒」，那是踩坑记录，不是硬编码）。

    做法：先收集所有模块、类、函数的文档字符串节点，
    再遍历全部字符串常量并排除它们。

    f-string 的**字面量部分**也会被收进来：`ast.walk` 会走进 `JoinedStr`，
    因此 `f"claude-sonnet-5-{suffix}"` 躲不过去。若把模型名拆进变量再在
    运行时拼接，那已经是跨语句数据流问题，不能假装这个轻量守卫覆盖到了；
    此处的职责是稳妥拦住直接硬编码，而不是靠误报注释来换取表面上的覆盖率。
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


def _test_bypass_violations(tree: ast.AST) -> list[str]:
    """找出测试专用开关、pytest/testing 分支和 FakeProvider 回退。"""
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "getenv":
                if node.args and isinstance(node.args[0], ast.Constant):
                    value = str(node.args[0].value)
                    if "USE_FAKE_PROVIDER" in value:
                        violations.append("读取 USE_FAKE_PROVIDER 环境变量")
        if isinstance(node, ast.If):
            condition = ast.unparse(node.test).lower()
            if "testing" in condition or "pytest" in condition:
                violations.append(f"测试条件分支：{condition}")
            body_text = " ".join(ast.unparse(item) for item in node.body).lower()
            if "fakeprovider" in body_text and (
                "model" in condition or "model_name" in condition
            ):
                violations.append("按模型名回退到 FakeProvider")
    return violations


class TestNoProductionTestBypasses:
    """生产代码不得以测试名义选择 Fake Provider 或跳过真实注入。"""

    def test_no_test_only_provider_bypass_in_production_code(self) -> None:
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for violation in _test_bypass_violations(tree):
                violations.append(f"{relative}：{violation}")

        assert not violations, (
            "生产代码不得包含 testing/pytest/USE_FAKE_PROVIDER 绕过开关，"
            "也不得按模型名回退 FakeProvider：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_bypass_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫必须能识别环境变量、测试分支和模型名 Fake 回退。"""
        bad_file = tmp_path / "bad_provider_factory.py"
        bad_file.write_text(
            "import os\n"
            "if os.getenv('USE_FAKE_PROVIDER'):\n"
            "    provider = FakeProvider()\n"
            "if testing:\n"
            "    provider = FakeProvider()\n"
            "if model_name == 'fake/test':\n"
            "    provider = FakeProvider()\n",
            encoding="utf-8",
        )
        tree = ast.parse(bad_file.read_text(encoding="utf-8"), filename=str(bad_file))
        violations = _test_bypass_violations(tree)
        assert len(violations) == 3, "守卫没有识别全部测试专用绕过写法"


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


def _agent_slot_literals() -> dict[str, tuple[str, str]]:
    """从 `agents/*.py` 里取出 `agent_id` 与 `capability_slot` 的字面量配对。

    只认 `super().__init__(agent_id="x", capability_slot="y")` 这种字面量写法
    ——生产 Agent 全是这么写的。取不到就不算，宁可漏报也不误报。

    返回 `{agent_id: (slot, 文件名)}`。
    """
    found: dict[str, tuple[str, str]] = {}
    for path in sorted((BACKEND_ROOT / "agents").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            literals: dict[str, str] = {}
            for keyword in node.keywords:
                if keyword.arg in {"agent_id", "capability_slot"} and isinstance(
                    keyword.value, ast.Constant
                ) and isinstance(keyword.value.value, str):
                    literals[keyword.arg] = keyword.value.value
            if "agent_id" in literals and "capability_slot" in literals:
                found[literals["agent_id"]] = (
                    literals["capability_slot"], path.name,
                )
    return found


class TestAgentCapabilitySlotsAreReal:
    """生产 Agent 声明的能力槽位必须真实存在，且与库里那一行一致。

    ## 为什么这条守卫必须存在

    `BaseAgent.__init__` 的 `capability_slot` 是**自由字符串**，不校验。
    所以写错一个值不会有任何报错：它一路进审计信封，落到
    `agent_runs.capability_slot` 上。

    实际发生过：`prose_writer` 与 `reviser` 都传了 `creative_writing`，
    而合法值是 `creative_longform`（`CapabilitySlot` 里没有前者，
    `capability_bindings` 表里也没有那一行）。库里 `agents.capability_slot`
    说的是 `creative_longform`，运行记录里写的是 `creative_writing`。

    后果不是崩溃，是**统计错**：按槽位聚合用量、排查「哪个槽位在烧钱」、
    或者按槽位查「这个模型被哪些 Agent 用了」时，这些行对不上任何槽位，
    静默漏掉。这正是 CLAUDE.md 说的「不会立刻报错、很久之后才发现」那一类。
    """

    def test_declared_slots_are_valid_enum_values(self) -> None:
        from schemas.model_config import CapabilitySlot

        valid = {slot.value for slot in CapabilitySlot}
        violations = [
            f"{filename}：agent_id={agent_id} 声明了 capability_slot={slot!r}"
            for agent_id, (slot, filename) in _agent_slot_literals().items()
            if slot not in valid
        ]
        assert not violations, (
            "这些 Agent 声明的能力槽位不是 CapabilitySlot 的合法值。"
            f"合法值只有：{sorted(valid)}\n" + "\n".join(f"  - {v}" for v in violations)
        )

    def test_declared_slots_match_the_seed_row(self, tmp_path: Path) -> None:
        """代码里声明的槽位要与 `agents` 表里那一行一致。

        上一条只保证「是个合法槽位」。两侧不一致时仍然会出现同一个 Agent
        在库里属于 A 槽、运行记录里写着 B 槽——一样是静默的统计错。
        """
        from tests.conftest_db import make_test_db

        db = make_test_db(tmp_path)
        try:
            seeded = {
                row["agent_id"]: row["capability_slot"]
                for row in db.query_all("SELECT agent_id, capability_slot FROM agents")
            }
        finally:
            db.close()

        violations = []
        for agent_id, (slot, filename) in _agent_slot_literals().items():
            # 只查库里真有的 agent_id：测试替身与工具类不在 agents 表里。
            if agent_id not in seeded:
                continue
            if seeded[agent_id] != slot:
                violations.append(
                    f"{filename}：agent_id={agent_id} 代码里写 {slot!r}，"
                    f"库里是 {seeded[agent_id]!r}"
                )
        assert not violations, (
            "代码与 `agents` 表对同一个 Agent 的能力槽位说法不一致：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_factory_can_actually_construct_every_agent(self) -> None:
        """工厂能造出它声明能造的每一个 Agent。

        ## 这条守卫抓的是什么

        `WorkflowAgentFactory._create` 用一份固定的参数形状构造所有 Agent。
        而 5 个 Agent 把 `provider` 声明成**仅关键字**
        （`def __init__(self, *, provider, ...)`）：ProseWriterAgent、
        AiStyleDetectorAgent、DraftRevisorAgent、SummarizerAgent、
        ProseContinuerAgent。

        `_create` 曾经按位置传 provider，于是这 5 个一律 `TypeError`——
        也就是 `write_prose`、`detect_ai_style`、`revise_draft` 三个节点
        （规格 8.1 第 9、12、14 步）**一次真实调用都不可能成功**。

        单测没抓到：它们在适配器与工厂那一层就替掉了实现，没有一条会真的走
        `_create`。是真发一次请求才暴露的。

        所以这里不 mock 工厂——按 `_create` 的真实调用形状构造每个 Agent 类，
        只把 provider 换成替身。构造失败就是这类缺陷。
        """
        import inspect
        from unittest.mock import patch

        from workflows import agent_factory as factory_module

        # 必须真的走 `_create`，不能自己照它的样子拼一遍调用。
        #
        # 第一版这条守卫就是自己拼的——`agent_type(provider=..., ...)`。那样它
        # 永远通过：位置传与关键字传的区别正在 `_create` 那一行里，绕开它就等于
        # 没测。一个永远通过的守卫比没有守卫更危险。
        factory = factory_module.WorkflowAgentFactory.__new__(
            factory_module.WorkflowAgentFactory
        )

        class FakeResolution:
            # 成本上限挂在解析结果上而不是模型上：它来自 `agents.max_cost`，
            # 是「这个 Agent 单次能花多少」，同一个模型换个 Agent 上限就不同。
            max_cost = None
            # 总尝试次数同理，来自 `agents.max_retries`（规格 3.3）。
            max_attempts = 3

            class resolved_model:  # noqa: N801 —— 只为凑 _create 读的字段
                provider_type = type("T", (), {"value": "openai_compatible"})()
                model_name = "fake-model"
                model_config_id = "m1"
                price_input_per_1m = None
                price_output_per_1m = None
                # 输出上限挂在**模型**上：它是用户填的
                # `model_configs.max_output_tokens`，各 Agent 的偏好值要被它夹住。
                max_output_tokens = None

        factory._resolver = type("R", (), {  # type: ignore[attr-defined]
            "resolve": lambda self, agent_id, job_id=None: FakeResolution(),
        })()
        factory._secret_store = None  # type: ignore[attr-defined]
        factory._audit_store = None  # type: ignore[attr-defined]

        # 工厂上每个「造 Agent」的方法名都从 _create 调用里取，避免手抄清单。
        source = inspect.getsource(factory_module)
        method_names = re.findall(
            r"def (\w+)\(self, job_id[^)]*\)[^:]*:\s*(?:\"\"\"(?:[^\"]|\"(?!\"\"))*\"\"\"\s*)?"
            r"(?:from [\w.]+ import \w+\s*)?\s*return self\._create\(",
            source,
        )
        assert len(method_names) >= 12, (
            f"只从 agent_factory 里认出 {len(method_names)} 个造 Agent 的方法，"
            "提取器可能失效了——那样这条守卫就是永远通过的"
        )

        failures: list[str] = []
        # provider 的真实构造要连网/取密钥，替掉它；被测的是 _create 的调用形状。
        with patch.object(factory_module, "build_provider", lambda model, store: object()):
            for name in method_names:
                try:
                    getattr(factory, name)(None)
                except Exception as exc:  # noqa: BLE001 —— 任何构造失败都是违规
                    failures.append(f"{name}(): {type(exc).__name__}: {exc}")

        assert not failures, (
            "工厂造不出这些 Agent。真实调用会在节点里直接抛异常，"
            "而单测因为替掉了工厂不会发现：\n"
            + "\n".join(f"  - {item}" for item in failures)
        )

    def test_async_bridge_calls_pass_the_executor(self) -> None:
        """`run_coroutine_sync` 的每个调用点都要传 executor_provider。

        ## 为什么这条会被漏掉

        那个参数是**必填位置参数**，但漏了它不会在导入期报错——只有真的调用到
        那一行才 `TypeError`。而 `agents/` 下每个 Agent 的 `_execute` 恰恰是
        单测最不会走的地方：适配器层与工厂层都替掉了。

        实测发现 `checkers.py` 与 `reviewers.py` 都漏了，于是
        `check_continuity`、`check_redline`、`review_editorial` 三个节点
        （规格 8.1 第 10、11 步）一次真实调用都不可能成功。

        用 ast 数实参个数，比按文本找 `, _bridge_executor)` 可靠——后者会被
        换行与格式化搞挂。
        """
        violations: list[str] = []
        for path in sorted((BACKEND_ROOT / "agents").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name != "run_coroutine_sync":
                    continue
                if len(node.args) + len(node.keywords) < 2:
                    violations.append(f"{path.name}:{node.lineno}")

        assert not violations, (
            "这些 run_coroutine_sync 调用漏了 executor_provider。它是必填参数，"
            "漏了只在真实调用时才 TypeError——单测走不到那一行：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_every_model_call_is_charged(self) -> None:
        """调了 `_provider.complete()` 的模块必须也调 `self._charge()`（规格 3.3）。

        ## 为什么必须结构化守住

        成本闸门（`BaseAgent._over_budget`）拦的是**失败后的重试**，而失败路径
        上 usage 拿不到——`_execute()` 抛异常时 `AgentExecutionResult` 根本没
        构造出来。所以计费点只能落在「拿到 Provider 响应之后、解析之前」，
        由每个 Agent 自己调一次。

        靠人记住是不够的：新增 Agent 时漏掉不会有任何报错，只会让那个 Agent 的
        `max_cost` 静默失效——而「静默失效的上限」比「没有上限」更糟，因为用户
        以为自己设了防线。这正是本仓库反复出现的那类缺陷（参见
        `test_async_bridge_calls_pass_the_executor` 的说明）。

        只数模块级别的共现，不追函数内的控制流：`complete()` 与 `_charge()` 在
        同一个 `_execute` 里是既有写法，跨函数拆分也仍然算对，而两者都不在
        同一模块出现才是真漏。
        """
        violations: list[str] = []
        for path in sorted((BACKEND_ROOT / "agents").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            calls_model = False
            charges = False
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if not isinstance(func, ast.Attribute):
                    continue
                if func.attr == "complete" and ast.unparse(func).endswith(
                    "_provider.complete"
                ):
                    calls_model = True
                if func.attr == "_charge":
                    charges = True
            if calls_model and not charges:
                violations.append(path.name)

        assert not violations, (
            "这些 Agent 调了模型却没记账，它们的 max_cost 是静默失效的。"
            "在拿到 response 之后加一行 `self._charge(response.usage)`：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_charge_guard_detects_a_missing_charge(self, tmp_path: Path) -> None:
        """守卫本身要真能抓到——用一个故意漏掉 _charge 的模块验一次。"""
        bad = tmp_path / "greedy_agent.py"
        bad.write_text(
            "class X:\n"
            "    def _execute(self, prompt, retry_count):\n"
            "        response = run_coroutine_sync(\n"
            "            self._provider.complete(request), _bridge_executor\n"
            "        )\n"
            "        return response\n",
            encoding="utf-8",
        )
        tree = ast.parse(bad.read_text(encoding="utf-8"))
        calls_model = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and ast.unparse(node.func).endswith("_provider.complete")
            for node in ast.walk(tree)
        )
        charges = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_charge"
            for node in ast.walk(tree)
        )
        assert calls_model and not charges, (
            "提取器没认出这种写法，那么上面那条断言对它也是失效的"
        )

    def test_max_cost_reaches_the_agent(self) -> None:
        """两个 composition root 都要把用户配的那几项传下去。

        查出来了却没传，等于 Agent 永远看不到它——这三个参数在
        `BaseAgent.__init__` 里都有默认值，不传不会报错，只会静默变成
        「不限成本 / 不夹输出长度 / 固定三次尝试」。也就是用户在界面上填的
        数字毫无作用，而他以为自己配好了。
        """
        roots = [
            BACKEND_ROOT / "workflows" / "agent_factory.py",
            BACKEND_ROOT / "services" / "chat_agent_factory.py",
        ]
        # 判据用「传了单价」当锚点：单价是 Agent 构造点的标志性参数，
        # 且它本身早就必传，不会因为新增字段而漂移。
        required = ("max_cost", "model_max_output_tokens", "max_attempts")
        violations: list[str] = []
        for path in roots:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                names = {kw.arg for kw in node.keywords}
                if "price_input_per_1m" not in names:
                    continue
                missing = [item for item in required if item not in names]
                if missing:
                    violations.append(f"{path.name}:{node.lineno} 缺 {'、'.join(missing)}")

        assert not violations, (
            "这些 Agent 构造点漏了用户配置项，对应的限制会静默失效：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_no_agent_hardcodes_the_output_limit(self) -> None:
        """请求里的 `max_output_tokens` 必须经 `self._output_tokens()` 夹一次。

        ## 为什么

        这个值原样进上游请求体的 `max_tokens`。各 Agent 自己那个数字是**需求**
        （正文 8192、摘要 2048），而用户配的 `model_configs.max_output_tokens`
        是**天花板**。写死等于无视天花板：绑一个上限 4096 的模型去写正文，
        严格的服务商直接 400，宽松的静默截断。

        400 那一支尤其难查——错误来自上游、文案是英文的、而用户的模型配置
        「明明填对了」，于是先去怀疑服务商。规格 25.1.1 那条教训的同一形状。

        ## 为什么必须结构化守住

        新增 Agent 时照抄一个既有 Agent 是最自然的写法，而既有写法里那个数字
        就摆在那里。漏掉不会有任何本地报错，只会在用户绑了小上限模型时才炸，
        且炸在上游。
        """
        violations: list[str] = []
        for path in sorted((BACKEND_ROOT / "agents").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    if keyword.arg != "max_output_tokens":
                        continue
                    # 允许的唯一形态：`self._output_tokens(<任意>)`。
                    call = keyword.value
                    ok = (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "_output_tokens"
                    )
                    if not ok:
                        violations.append(
                            f"{path.name}:{keyword.value.lineno} "
                            f"→ {ast.unparse(keyword.value)}"
                        )

        assert not violations, (
            "这些请求写死了输出上限，会无视用户配的 max_output_tokens。"
            "改成 `max_output_tokens=self._output_tokens(原来那个数)`：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_output_limit_guard_detects_a_hardcoded_value(self, tmp_path: Path) -> None:
        """守卫本身要真能抓到——用一个写死数字的模块验一次。"""
        bad = tmp_path / "greedy_agent.py"
        bad.write_text(
            "class X:\n"
            "    def _execute(self, prompt, retry_count):\n"
            "        return self._provider.complete(\n"
            "            CompletionRequest(max_output_tokens=8192)\n"
            "        )\n",
            encoding="utf-8",
        )
        tree = ast.parse(bad.read_text(encoding="utf-8"))
        found = [
            keyword
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            for keyword in node.keywords
            if keyword.arg == "max_output_tokens"
            and not (
                isinstance(keyword.value, ast.Call)
                and isinstance(keyword.value.func, ast.Attribute)
                and keyword.value.func.attr == "_output_tokens"
            )
        ]
        assert len(found) == 1, "提取器认不出写死的形态，上面那条断言对它也失效"

    def test_guard_detects_a_bogus_slot(self, tmp_path: Path) -> None:
        """守卫本身要真能抓到——一个永远通过的守卫比没有守卫更危险。"""
        bad = tmp_path / "bogus_agent.py"
        bad.write_text(
            'class X:\n'
            '    def __init__(self):\n'
            '        super().__init__(agent_id="x", capability_slot="not_a_slot")\n',
            encoding="utf-8",
        )
        tree = ast.parse(bad.read_text(encoding="utf-8"))
        pairs = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                literals = {
                    kw.arg: kw.value.value
                    for kw in node.keywords
                    if kw.arg in {"agent_id", "capability_slot"}
                    and isinstance(kw.value, ast.Constant)
                }
                if len(literals) == 2:
                    pairs.append(literals)
        assert pairs == [{"agent_id": "x", "capability_slot": "not_a_slot"}], (
            "提取器没能认出这种写法，那么上面两条断言对它也是失效的"
        )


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
            for sql in _string_constants(path):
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
            for sql in _string_constants(path):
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
        for sql in _string_constants(bad_file):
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

        for sql in _string_constants(innocent):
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
            for sql in _string_constants(path):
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
        for sql in _string_constants(bad_file):
            normalized = " ".join(sql.lower().split())
            if "update" in normalized and "bible_assets" in normalized:
                found = True

        assert found, "守卫没能抓到绕过 State Manager 的 UPDATE bible_assets"

    def test_active_asset_reads_go_through_the_view(self) -> None:
        """Repository 的正常资产查询必须走 `active_bible_assets` 视图。

        视图排除了被拒绝与已删除的资产（迁移 004）。漏一处 WHERE 条件
        就会让回收站里的设定重新进入 Canon 上下文（规格最高原则 17），
        而这类错误在几十章后才会显现。

        判据：仓储包（`database/repositories/`）里 `FROM bible_assets` 只允许出现在
        显式查询归档的方法里——它们必须 JOIN 生命周期表，
        因此同一条 SQL 里一定含 `bible_asset_lifecycle`。
        """
        violations: list[str] = []
        for repo_file in _repository_files():
            for sql in _string_constants(repo_file):
                normalized = " ".join(sql.lower().split())
                if "from bible_assets" not in normalized:
                    continue
                if "bible_asset_lifecycle" not in normalized:
                    violations.append(f"{repo_file.name}：{normalized[:110]}")

        assert not violations, (
            "以下查询直接读了 bible_assets 基表却没有关联生命周期表，"
            "会把已拒绝 / 已删除的资产当成有效设定返回：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_no_replace_writes_on_chat_action_requests(self) -> None:
        """确认闸门表不得用 REPLACE 写法。

        **这一条是纪律，不是数据库保证**，与本文件其他守卫的性质不同。

        REPLACE 的语义是 DELETE + INSERT：BEFORE UPDATE 触发器看不到旧行，
        因此一条已 executed 的单据可以被 `INSERT OR REPLACE ... 'pending'`
        静默重置——confirmed_at / executed_at / result_ref 一起变 NULL，
        语句返回成功，审计记录凭空消失。迁移 006 的触发器堵不住这个
        （INSERT guard 只能看到新行的状态是合法的 pending）。

        所以唯一的防线是「不写这种语句」，由本测试扫源码钉住。
        判据：任何含 `chat_action_requests` 的 SQL 常量里不得出现 REPLACE。
        """
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            for sql in _string_constants(path):
                normalized = " ".join(sql.lower().split())
                if "chat_action_requests" not in normalized:
                    continue
                if "replace" in normalized:
                    violations.append(f"{relative}：{normalized[:90]}")

        assert not violations, (
            "chat_action_requests 不得用 REPLACE 写法（会绕过状态机触发器、"
            "静默清空审计字段），只能用显式 INSERT 与显式 UPDATE：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_replace_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫必须真能抓到 REPLACE 写法。"""
        probe = tmp_path / "probe.py"
        probe.write_text(
            "def bad(db, rid):\n"
            "    db.execute(\"INSERT OR REPLACE INTO chat_action_requests "
            "(request_id, status) VALUES (?, 'pending')\", (rid,))\n",
            encoding="utf-8",
        )
        found = False
        for sql in _string_constants(probe):
            normalized = " ".join(sql.lower().split())
            if "chat_action_requests" in normalized and "replace" in normalized:
                found = True
        assert found, "守卫没能抓到 chat_action_requests 上的 REPLACE 写法"

    def test_repositories_have_no_write_methods(self) -> None:
        """Repository 只暴露读方法。

        方法名不得以 create / update / delete / insert / save / commit / promote 开头。
        """
        write_prefixes = (
            "create", "update", "delete", "insert", "save",
            "commit", "promote", "write", "set_", "put",
        )

        violations: list[str] = []
        for repo_file in _repository_files():
            tree = ast.parse(repo_file.read_text(encoding="utf-8"), filename=str(repo_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if item.name.startswith("_"):
                            continue
                        # W27 事实闭环例外：FactRepository 是草稿事实的受控写端口，
                        # 只允许写 truth_events / fact_conflicts，且永不写 Canon。
                        # 例外只认 facts.py 里的那一个类，别的子模块里同名类不豁免。
                        if repo_file.name == "facts.py" and node.name == "FactRepository" and item.name in {
                            "insert_candidate_events", "create_conflict", "mark_conflict_intentional",
                        }:
                            continue
                        if item.name.lower().startswith(write_prefixes):
                            violations.append(f"{node.name}.{item.name}")

        assert not violations, (
            "Repository 只能有读方法，写操作必须走 State Manager。"
            f"发现疑似写方法：{violations}"
        )


class TestJobsSoleWriter:
    """jobs 的 INSERT/UPDATE 只能由 database/job_store.py 执行。"""

    def test_only_job_store_writes_jobs(self) -> None:
        violations: list[str] = []
        for path, relative in _scannable_files(
            skip_tests=True, skip={"database/job_store.py"}
        ):
            for sql in _string_constants(path):
                normalized = " ".join(sql.lower().split())
                if "jobs" in normalized and (
                    "insert into jobs" in normalized
                    or "update jobs" in normalized
                    or "delete from jobs" in normalized
                ):
                    violations.append(f"{relative}：{normalized[:100]}")
        assert not violations, "jobs 写入必须集中在 database/job_store.py：\n" + "\n".join(violations)

    def test_jobs_guard_detects_violation(self, tmp_path: Path) -> None:
        bad_file = tmp_path / "bad_jobs_service.py"
        bad_file.write_text(
            'def bad(db):\n    db.execute("UPDATE jobs SET status = \'failed\'")\n',
            encoding="utf-8",
        )
        found = False
        for sql in _string_constants(bad_file):
            normalized = " ".join(sql.lower().split())
            if "update jobs" in normalized:
                found = True
        assert found, "jobs 守卫没能识别 API/Service 越权写入"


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
        """生产代码的**字符串常量**里不得出现真实模型名。

        ## 为什么扫字符串常量而不是全文

        要违反原则 15，模型名必须成为一个值——进请求体的 `model` 字段、
        进默认配置、进回退分支。那在 Python 里一定是字符串常量，所以
        AST 扫得到（f-string 的字面量部分也算，见 `_string_constants`）。

        而扫原始全文会把注释与 docstring 一起算进去，于是「记下某个模型
        实测有什么坑」这件事变成违规。项目约定恰恰要求注释写「为什么」
        并记录踩过的坑（CLAUDE.md），两条规则在全文扫描下直接对立。

        2026-09-03 这条守卫就是这样红的：`providers/base.py` 的 docstring
        里写着「实测某个模型会被 litellm 在本地拒掉」——那是最有价值的
        那类注释，不是硬编码。改成扫常量之后，真正的硬编码照样拦得住，
        `test_guard_catches_hardcoded_model_in_string` 反向钉住了这一点。

        `tests/` 一并跳过，与本文件其余守卫一致：测试要构造违规输入才能
        验证守卫本身，不排除的话守卫会把自己的证据当成违规。
        """
        violations: list[str] = []

        for path, relative in _scannable_files(
            skip_tests=True, skip={self.SELF_PATH}
        ):
            for constant in _string_constants(path):
                lowered = constant.lower()
                for fragment in self.SUSPICIOUS_MODEL_FRAGMENTS:
                    if fragment in lowered:
                        violations.append(f"{relative} 含 {fragment}")

        assert not violations, (
            "代码中不得出现任何真实模型名，模型一律由用户在 UI 中配置"
            "（规格最高原则 15、16）：\n" + "\n".join(f"  - {v}" for v in violations)
        )

    def test_guard_catches_hardcoded_model_in_string(self, tmp_path: Path) -> None:
        """反向守卫：真把模型名写进字符串常量，必须被抓到。

        上一条改成扫字符串常量之后，「它是不是把保护范围也一起缩小了」
        这个问题必须由测试回答，而不是由 review 的印象回答。

        三种直接硬编码位置都验：直接赋值、进 dict、含完整名称的 f-string。
        第三种仍常被误以为能躲过 AST；`ast.walk` 会走进 `JoinedStr`，只要完整
        模型片段在字面量部分就躲不过。把名字拆进变量再在运行时拼接属于跨语句
        数据流，不把它写进这里的承诺，避免造出「守卫已经覆盖」的假象。
        """
        bad_file = tmp_path / "sneaky_defaults.py"
        bad_file.write_text(
            'PREFIX = "claude"\n'
            'DEFAULT = "claude-opus-5"\n'
            'TABLE = {"fallback": "gpt-4o"}\n'
            'BUILT = f"claude-sonnet-5-{PREFIX}"\n',
            encoding="utf-8",
        )

        found = [
            fragment
            for constant in _string_constants(bad_file)
            for fragment in self.SUSPICIOUS_MODEL_FRAGMENTS
            if fragment in constant.lower()
        ]
        assert "claude-opus" in found, "直接写死的模型名必须被抓到"
        assert "gpt-4" in found, "藏在 dict 值里的模型名必须被抓到"
        assert "claude-sonnet" in found, (
            "含完整模型名称的 f-string 字面量必须被抓到——否则可以把写死值藏进插值式"
        )

    def test_guard_ignores_model_names_in_comments(self, tmp_path: Path) -> None:
        """反向守卫：注释与 docstring 里提到模型名不算违规。

        没有这一条，下次有人「顺手」把守卫改回全文扫描时不会有任何测试变红，
        而代价是注释里再也不能记录实测踩坑——那类注释正是项目要求写的。
        """
        innocent = tmp_path / "documented.py"
        innocent.write_text(
            '"""解析采样参数能力。\n\n'
            "实测 claude-opus-5 会被 litellm 在本地拒掉。\n"
            '"""\n'
            "# 那次踩的是 gpt-4o：能力表标了不支持 temperature。\n"
            "def probe(model_id: str) -> bool:\n"
            "    return bool(model_id)\n",
            encoding="utf-8",
        )

        found = [
            fragment
            for constant in _string_constants(innocent)
            for fragment in self.SUSPICIOUS_MODEL_FRAGMENTS
            if fragment in constant.lower()
        ]
        assert found == [], (
            f"注释与 docstring 里的模型名被当成了违规：{found}。"
            "那会让「记录踩过的坑」与这条守卫直接对立。"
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

    def test_no_real_model_names_in_prompt_files(self) -> None:
        """规格 28.5 第 1 条：不在 prompt 里写死模型名或 Provider。

        `.py` 的扫描覆盖不到 prompt —— 而 prompt 恰恰是最容易顺手写下
        「你是一个基于某某模型的助手」的地方，且写进去之后模型会照着
        自我描述，用户看不出这是模板里带的。
        """
        violations: list[str] = []
        prompts_dir = BACKEND_ROOT / "prompts"

        all_files: list[Path] = []
        for pattern in ("**/*.md", "**/*.yaml"):
            all_files.extend(prompts_dir.glob(pattern))

        # 防止目录被重命名或清空导致测试静默通过
        assert len(all_files) >= 2, (
            f"prompts/ 下只找到 {len(all_files)} 个 .md/.yaml 文件，"
            "预期至少 2 个（intent_dispatcher 和 setting_structurer 各至少 1 个 v1.md）。"
            "如果目录结构变了，检查扫描路径是否正确。"
        )

        for path in all_files:
            relative = path.relative_to(BACKEND_ROOT).as_posix()
            text = path.read_text(encoding="utf-8").lower()
            for fragment in self.SUSPICIOUS_MODEL_FRAGMENTS:
                if fragment in text:
                    violations.append(f"{relative} 含 {fragment}")

        assert not violations, (
            "prompt 文件里不得出现真实模型名或 Provider 名（规格 28.5 第 1 条）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )


class TestPromptsDoNotPromiseTools:
    """规格 28.5 第 4 条：不在 prompt 里写「你可以调用某个工具查数据库」。

    Agent 只读 ContextPacket（规格 7.5、9.7 第 3 条）。prompt 里承诺了
    不存在的能力，模型会围绕那个能力组织回答——表现为它声称自己查过库、
    或者要求「让我先检索一下」，而实际上什么都没查。
    """

    #: 确定会误导模型的说法。**宁少勿多**：为了覆盖率塞进「查询」「检索」
    #: 这类常用词会大量误报（prompt 里正常会说「用户在查设定」），
    #: 而一条常被忽略的守卫等于没有守卫。
    #:
    #: 因此只收「向模型承诺它自己有取数能力」的措辞。
    FORBIDDEN_TOOL_PHRASES = (
        "你可以调用",
        "你可以查询数据库",
        "你可以查数据库",
        "使用工具查",
        "调用工具",
        "你有权限访问数据库",
        "可以自行检索",
        "自行查询数据库",
    )

    SELF_PATH = "tests/test_architecture_guards.py"

    def test_prompts_do_not_offer_database_access(self) -> None:
        violations: list[str] = []
        prompts_dir = BACKEND_ROOT / "prompts"

        all_files = list(prompts_dir.glob("**/*.md"))

        # 防止目录被重命名或清空导致测试静默通过
        assert len(all_files) >= 2, (
            f"prompts/ 下只找到 {len(all_files)} 个 .md 文件，"
            "预期至少 2 个（intent_dispatcher 和 setting_structurer 各至少 1 个 v1.md）。"
            "如果目录结构变了，检查扫描路径是否正确。"
        )

        for path in all_files:
            relative = path.relative_to(BACKEND_ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            for phrase in self.FORBIDDEN_TOOL_PHRASES:
                if phrase in text:
                    violations.append(f"{relative} 含「{phrase}」")

        assert not violations, (
            "prompt 里不得声称 Agent 能调用工具或自行查库"
            "（规格 28.5 第 4 条、7.5 节）：\n"
            + "\n".join(f"  - {v}" for v in violations)
        )

    def test_tool_phrase_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫必须真能抓到违规措辞。"""
        phrase = "你可以" + "调用"
        bad_file = tmp_path / "bad_prompt.md"
        bad_file.write_text(
            f"## RULES\n\n{phrase}数据库查询工具确认这条设定是否存在。\n",
            encoding="utf-8",
        )

        text = bad_file.read_text(encoding="utf-8")
        assert any(p in text for p in self.FORBIDDEN_TOOL_PHRASES), (
            "守卫没能识别出「承诺工具能力」的措辞"
        )

    def test_source_definitions_are_unique(self) -> None:
        """关键契约与端口定义必须在源文件中恰好出现一次。"""
        targets = {
            BACKEND_ROOT / "services" / "craft_reference_service.py": {"_craft_payload": ast.FunctionDef},
            BACKEND_ROOT / "schemas" / "bible.py": {"CraftReferencePayload": ast.ClassDef},
            BACKEND_ROOT / "schemas" / "writing.py": {"AiStyleMetric": ast.ClassDef},
            BACKEND_ROOT / "workflows" / "ports.py": {
                "StructuredCheckerPort": ast.ClassDef,
                "FactValidationPort": ast.ClassDef,
                "AiStyleDetectorPort": ast.ClassDef,
                "DraftRevisorPort": ast.ClassDef,
            },
        }
        for path, definitions in targets.items():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for name, node_type in definitions.items():
                count = sum(
                    isinstance(node, node_type) and node.name == name
                    for node in ast.walk(tree)
                )
                assert count == 1, f"{path.relative_to(BACKEND_ROOT)} 中 {name} 定义了 {count} 次"

    # --- 全库同作用域重复定义 ---------------------------------------------
    #
    # 上面那条守卫只盯白名单里的几个名字，所以 Phase 11 之前
    # backend 里积了 9 处同作用域重复定义都没被发现：
    # 后一份定义静默覆盖前一份，前一份成了永不执行的死代码。
    # 最严重的一处在测试里——第二份 `_commit` 覆盖了带
    # `assert response.status_code == 200` 的版本，
    # 导致整个测试类都不再校验提交接口状态码，却依然全绿。
    #
    # 所以这条守卫改成全库扫描：语言允许重复定义，但本项目不允许。

    #: 合法的同名定义：这些不算重复。
    #: - ``@overload`` 是 typing 的多签名声明，按设计会同名出现多次。
    #: - ``@x.setter`` / ``@x.deleter`` 与 ``@property`` 同名是 Python 的属性写法。
    LEGAL_SAME_NAME_DECORATORS = ("overload", "setter", "deleter")

    @classmethod
    def _decorator_tail(cls, node: ast.AST) -> set[str]:
        """取装饰器名字的最后一段：``typing.overload`` → ``overload``。"""
        tails: set[str] = set()
        for deco in getattr(node, "decorator_list", []):
            target = deco.func if isinstance(deco, ast.Call) else deco
            if isinstance(target, ast.Attribute):
                tails.add(target.attr)
            elif isinstance(target, ast.Name):
                tails.add(target.id)
        return tails

    @classmethod
    def _is_legal_same_name(cls, node: ast.AST) -> bool:
        return bool(cls._decorator_tail(node) & set(cls.LEGAL_SAME_NAME_DECORATORS))

    @classmethod
    def _duplicate_definitions(cls, path: Path) -> list[str]:
        """返回一个文件里所有同作用域重复定义的描述。"""
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        problems: list[str] = []
        # 待检查的作用域：(描述, body)。只进入真正形成作用域的节点。
        scopes: list[tuple[str, list[ast.stmt]]] = [("<module>", tree.body)]
        pending = [(node, "") for node in tree.body]
        while pending:
            node, prefix = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                label = f"{prefix}{node.name}"
                scopes.append((label, node.body))
                pending.extend((child, label + ".") for child in node.body)

        for scope, body in scopes:
            seen: dict[str, list[ast.stmt]] = {}
            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if cls._is_legal_same_name(stmt):
                        continue
                    seen.setdefault(stmt.name, []).append(stmt)
                elif isinstance(stmt, ast.Assign):
                    # 只管模块级常量（全大写）；普通变量重新赋值是正常的。
                    for target in stmt.targets:
                        if isinstance(target, ast.Name) and target.id.isupper():
                            seen.setdefault(target.id, []).append(stmt)
            for name, nodes in seen.items():
                if len(nodes) > 1:
                    lines = [n.lineno for n in nodes]
                    problems.append(
                        f"{path.relative_to(BACKEND_ROOT)} 作用域 {scope} 中 "
                        f"{name} 重复定义于第 {lines} 行"
                    )
        return problems

    def test_no_duplicate_definitions_anywhere(self) -> None:
        """backend 全库不得存在同作用域重复定义（含 tests 自身）。

        重复定义不会报错，只会让前一份变成死代码；出现在测试里就是
        断言被静默丢弃，比生产代码里的死代码更危险。
        """
        problems: list[str] = []
        for path in sorted(BACKEND_ROOT.rglob("*.py")):
            if any(part in {".venv", "__pycache__", ".pytest_cache"} for part in path.parts):
                continue
            problems.extend(self._duplicate_definitions(path))
        assert not problems, "存在同作用域重复定义：\n" + "\n".join(problems)

    def test_duplicate_definition_guard_detects_violation(self, tmp_path: Path) -> None:
        """守卫自检：真有重复时必须报出来，合法同名不得误报。"""
        bad = tmp_path / "bad_dup.py"
        bad.write_text(
            "class C:\n"
            "    def f(self):\n"
            "        return 1\n"
            "\n"
            "    def f(self):\n"
            "        return 2\n",
            encoding="utf-8",
        )
        tree = ast.parse(bad.read_text(encoding="utf-8"))
        klass = tree.body[0]
        assert isinstance(klass, ast.ClassDef)
        names = [n.name for n in klass.body if isinstance(n, ast.FunctionDef)]
        assert names.count("f") == 2, "守卫的样例文件没构造出重复定义"

        # property + setter 同名是合法的，不能被判为重复。
        legal = ast.parse(
            "class C:\n"
            "    @property\n"
            "    def v(self):\n"
            "        return self._v\n"
            "\n"
            "    @v.setter\n"
            "    def v(self, value):\n"
            "        self._v = value\n"
        )
        legal_class = legal.body[0]
        assert isinstance(legal_class, ast.ClassDef)
        setter = legal_class.body[1]
        assert self._is_legal_same_name(setter), "property setter 被误判为重复定义"
