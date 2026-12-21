"""Phase 9 架构守卫。

与 test_architecture_guards.py 的分工：那里钉住 Phase 1-8 的既有边界，
这里只加 Phase 9 引入的新边界，不重复也不放宽既有断言。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from database.state_manager import StateManager
from tests.test_architecture_guards import _scannable_files, _string_constants

BACKEND_ROOT = Path(__file__).resolve().parent.parent

#: 章节 Canon 的载体表。只有 State Manager 能写。
#:
#: `chapter_goal_items`（迁移 014）也在列：它与 `chapters.chapter_goal` 是同一类
#: 数据（这一章的计划），而后者的写入口在 State Manager。「谁能改一章的什么」
#: 收在一个地方，否则目标清单会长出第二条写入通路。
CHAPTER_CANON_TABLES = (
    "chapters", "chapter_versions", "chapter_goal_items",
    # 章节级目标字数（迁移 027）：与 chapter_goal 同属「这一章的计划」。
    "chapter_word_targets",
    "truth_events", "fact_assertions",
)

#: 执行审计表。它是追加记录，不是事实源，因此有独立的一组守卫。
AUDIT_TABLE = "postcommit_task_audits"

#: 允许写这些表的文件，每一项都有明确理由，不是「先加上让测试过」。
#:
#: - state_manager.py：唯一 Canon 写入口（最高原则 11）。
#: - repositories/facts.py：FactRepository 是 W27 既有的 candidate 事实受控端口，
#:   只写 status='candidate'，永不写 canon；test_architecture_guards.py
#:   已单独钉住这一点。原先放行的是单文件 repositories.py，拆成包后只放行
#:   FactRepository 所在的这一个子模块，包内其余子模块照常受扫描。
#: - search.py：FTS5 外部内容表的 rebuild，写的是 chapters_fts 派生索引，
#:   不是 chapters 本身。
#: - revision_patch_service.py：Phase 8 只改 draft_content。草稿不是事实
#:   （最高原则 13），正式正文仍只能由 commit_chapter 写。
CANON_WRITE_ALLOWED = {
    "database/state_manager.py",
    "database/repositories/facts.py",
    "database/search.py",
    "services/revision_patch_service.py",
}


#: SQLite 的冲突子句写法：`INSERT OR IGNORE INTO`、`UPDATE OR REPLACE t`。
#: 不归一的话，守卫只认 `insert into`，这类写入整个看不见——拆仓储包时发现
#: `FactRepository` 的 `INSERT OR IGNORE INTO truth_events` 从来没被匹配过，
#: 它在白名单里的那一行也就从来没起过作用。
_CONFLICT_CLAUSE = re.compile(r"\b(insert|update) or (?:ignore|replace|abort|fail|rollback)\b")


def _write_statements(path: Path) -> list[str]:
    statements: list[str] = []
    for sql in _string_constants(path):
        normalized = _CONFLICT_CLAUSE.sub(r"\1", " ".join(sql.lower().split()))
        if any(
            verb in normalized
            for verb in ("insert into", "update ", "delete from", "replace into")
        ):
            statements.append(normalized)
    return statements


class TestOnlyStateManagerWritesChapterCanon:
    def test_no_other_module_writes_chapter_canon_tables(self) -> None:
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True, skip=CANON_WRITE_ALLOWED):
            for statement in _write_statements(path):
                for table in CHAPTER_CANON_TABLES:
                    if f"into {table} " in statement or f"into {table}(" in statement or f"update {table} " in statement:
                        violations.append(f"{relative}：{statement[:100]}")
        assert not violations, (
            "章节 Canon 只能由 State Manager 写入（规格最高原则 11）：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )

    def test_commit_service_has_no_canon_sql(self) -> None:
        """提交服务只能调用 StateManager，不能自己写 Canon。"""
        path = BACKEND_ROOT / "services" / "commit_service.py"
        violations = [
            statement
            for statement in _write_statements(path)
            if not statement.startswith("insert into canon_change_decisions")
        ]
        assert not violations, (
            "commit_service.py 只允许写 canon_change_decisions（用户裁决记录），"
            "Canon 写入必须经 StateManager：\n" + "\n".join(violations)
        )

    def test_commit_service_calls_state_manager(self) -> None:
        """反向证明：提交路径确实经过 StateManager.commit_chapter。"""
        source = (BACKEND_ROOT / "services" / "commit_service.py").read_text(encoding="utf-8")
        assert "self._state.commit_chapter(" in source

    def test_state_manager_commit_is_called_only_by_commit_service(self) -> None:
        """只有提交服务能调用 StateManager.commit_chapter。

        判据看接收者而不只看方法名：`api/commit_router.py` 里的
        `service(request).commit_chapter(...)` 调的是 CommitService 的同名方法，
        那是正常的分层调用，不是绕过 State Manager。
        """
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            if relative in ("database/state_manager.py", "services/commit_service.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "commit_chapter"
                ):
                    continue
                receiver = ast.unparse(node.func.value)
                if "_state" in receiver or "state_manager" in receiver:
                    violations.append(f"{relative}：{receiver}.commit_chapter(...)")
        assert not violations, (
            "只有提交服务能调用 StateManager.commit_chapter（最高原则 11）：\n"
            + "\n".join(violations)
        )

    def test_revision_patch_service_never_writes_committed_content(self) -> None:
        """Phase 8 补丁只能改 draft_content，不能写正式正文。"""
        path = BACKEND_ROOT / "services" / "revision_patch_service.py"
        for statement in _write_statements(path):
            if "update chapters" in statement:
                assert "draft_content" in statement, (
                    f"RevisionPatch 写了非草稿列：{statement[:100]}"
                )
                assert "set content" not in statement


class TestPostcommitDoesNotWriteCanon:
    def test_postcommit_service_writes_no_canon_tables(self) -> None:
        path = BACKEND_ROOT / "services" / "postcommit_service.py"
        violations: list[str] = []
        for statement in _write_statements(path):
            for table in ("truth_events", "fact_assertions", "chapter_versions", "bible_assets"):
                if f"into {table} " in statement or f"into {table}(" in statement or f"update {table} " in statement:
                    violations.append(statement[:100])
        assert not violations, (
            "提交后闭环任务不得直接写 Canon（规格第 16 章、最高原则 11）：\n"
            + "\n".join(violations)
        )

    def test_postcommit_store_writes_no_canon_tables(self) -> None:
        path = BACKEND_ROOT / "database" / "postcommit_store.py"
        violations: list[str] = []
        for statement in _write_statements(path):
            for table in CHAPTER_CANON_TABLES + ("bible_assets",):
                if f"into {table} " in statement or f"into {table}(" in statement or f"update {table} " in statement:
                    violations.append(statement[:100])
        assert not violations, (
            "任务队列写入口不得触碰 Canon 表：\n" + "\n".join(violations)
        )

    def test_postcommit_store_only_writes_queue_tables(self) -> None:
        path = BACKEND_ROOT / "database" / "postcommit_store.py"
        for statement in _write_statements(path):
            assert (
                "postcommit_tasks" in statement or "vector_outbox" in statement
            ), f"任务队列写入口出现了非队列表的写入：{statement[:100]}"

    def test_memory_patch_handler_writes_candidate_only(self) -> None:
        """MemoryPatch 只能写 memory_patches，且不得写 canon 字面量。"""
        path = BACKEND_ROOT / "services" / "postcommit_service.py"
        for statement in _write_statements(path):
            if "memory_patches" in statement:
                assert "'canon'" not in statement
                assert "requires_user_confirm" in statement or "update" in statement


class TestVectorOutboxIsDerived:
    def test_vector_outbox_is_never_read_as_truth(self) -> None:
        """派生索引不能反过来喂 Canon 或 ContextPacket。"""
        forbidden = ("context_builder.py", "state_manager.py")
        for name in forbidden:
            candidates = list(BACKEND_ROOT.rglob(name))
            for path in candidates:
                if ".venv" in path.parts:
                    continue
                for sql in _string_constants(path):
                    normalized = " ".join(sql.lower().split())
                    if "from vector_outbox" in normalized:
                        pytest.fail(f"{name} 把 vector_outbox 当成了数据来源：{normalized[:90]}")

    def test_rebuild_reads_canon_not_index(self) -> None:
        source = (BACKEND_ROOT / "services" / "postcommit_service.py").read_text(encoding="utf-8")
        assert "def rebuild_project_index" in source
        assert "FROM chapters WHERE project_id = ? AND status = 'committed'" in source


class TestPhase9DefinitionsAreUnique:
    @pytest.mark.parametrize(
        ("relative", "name", "node_type"),
        [
            ("schemas/commit.py", "CanonChangeProposal", ast.ClassDef),
            ("schemas/commit.py", "PrepareCommitResponse", ast.ClassDef),
            ("schemas/commit.py", "CommitChapterRequest", ast.ClassDef),
            ("schemas/commit.py", "PostcommitTaskView", ast.ClassDef),
            ("services/commit_service.py", "CommitService", ast.ClassDef),
            ("services/commit_service.py", "proposal_id_for", ast.FunctionDef),
            ("services/postcommit_service.py", "PostcommitService", ast.ClassDef),
            ("database/postcommit_store.py", "PostcommitStore", ast.ClassDef),
            ("api/commit_router.py", "build_commit_router", ast.FunctionDef),
        ],
    )
    def test_definition_appears_exactly_once(self, relative: str, name: str, node_type) -> None:
        path = BACKEND_ROOT / relative
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        count = sum(
            isinstance(node, node_type) and node.name == name for node in ast.walk(tree)
        )
        assert count == 1, f"{relative} 中 {name} 定义了 {count} 次"

    def test_commit_router_is_included_once(self) -> None:
        source = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
        assert source.count("build_commit_router()") == 1

    def test_phase9_logic_not_duplicated_into_phase8_files(self) -> None:
        """Phase 9 的提交逻辑不得混进 Phase 8 的文件。"""
        phase8_files = (
            "services/revision_patch_service.py",
            "api/revision_patch_router.py",
            "services/craft_reference_service.py",
            "services/style_profile_service.py",
        )
        for relative in phase8_files:
            source = (BACKEND_ROOT / relative).read_text(encoding="utf-8")
            assert "commit_chapter(" not in source, f"{relative} 出现了章节提交逻辑"
            assert "postcommit_tasks" not in source, f"{relative} 出现了闭环任务逻辑"


class TestNoRealNetworkOrProviders:
    def test_phase9_modules_do_not_import_providers(self) -> None:
        forbidden = {"providers.registry", "httpx", "requests", "chromadb", "openai"}
        for relative in (
            "services/commit_service.py",
            "services/postcommit_service.py",
            "database/postcommit_store.py",
            "api/commit_router.py",
            "schemas/commit.py",
        ):
            path = BACKEND_ROOT / relative
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            assert not (forbidden & imported), (
                f"{relative} 导入了可能发起真实网络请求的模块：{forbidden & imported}"
            )

    def test_vector_adapter_is_injectable(self) -> None:
        """索引后端必须可注入，测试才能用 fake，不联网。"""
        from services.postcommit_service import InMemoryVectorIndex, PostcommitService

        assert "vector_index" in PostcommitService.__init__.__code__.co_varnames
        index = InMemoryVectorIndex()
        index.upsert(project_id="p", source_type="chapter", source_id="c", text="t")
        assert index.records
        index.drop_project(project_id="p")
        assert index.records == {}


class TestPostcommitTaskContract:
    def test_ten_task_types_match_migration_check(self) -> None:
        """常量与迁移 002 的 CHECK 约束必须一致。"""
        sql = (
            BACKEND_ROOT / "database" / "migrations" / "002_facts_workflow_audit.sql"
        ).read_text(encoding="utf-8")
        for task_type in StateManager.POSTCOMMIT_TASK_TYPES:
            assert f"'{task_type}'" in sql, f"迁移 002 的 CHECK 缺少 {task_type}"
        assert len(StateManager.POSTCOMMIT_TASK_TYPES) == 10

    def test_every_task_type_has_a_handler(self) -> None:
        from services.postcommit_service import PostcommitService

        source = (BACKEND_ROOT / "services" / "postcommit_service.py").read_text(encoding="utf-8")
        for task_type in StateManager.POSTCOMMIT_TASK_TYPES:
            assert f'"{task_type}": self._handle_' in source, f"{task_type} 没有 handler"

    def test_no_new_historical_migration(self) -> None:
        """迁移清单必须逐项对得上，不得修改或新增历史迁移。

        W30 新增 012（提交后任务执行审计）。
        LiteLLM 模型层重构新增 013（模型身份三层拆分 + 模型发现缓存）。
        012 及之前一个字节都没动——`test_migrations.py` 的 checksum 校验
        会独立抓到任何改动。

        章节目标勾选清单新增 014（`chapter_goal_items`）。
        能力槽位备用候选新增 015（`capability_fallbacks`）。它**不是**自动降级链，
        只是给确认闸门看的候选清单——resolver 一行不改，见该迁移的文件头。

        对话回复 Agent 新增 019（`conversation_responder`，第 31 个 Agent）。
        补的是规格 3.1 与第 27 章之间的缺口：`conversation_reasoning` 槽位
        职责有四项，而名册里绑到它的只有 `intent_dispatcher`，其契约里没有
        字段能放一段回复——于是闲聊、问设定、剧情讨论的回复长期是代码里的
        固定字符串。只 `INSERT OR IGNORE` 一行，不改任何表结构。

        批量导入设定文档新增 020（`setting_import_sessions`、`setting_import_chunks`）。
        补的是「已经写好十万字设定文档」这件事没有入口：在此之前唯一的抽取
        触发点读的是已确认章节正文（最高原则 13）。两张新表，不动任何已有表。

        命名知识库新增 021（`knowledge_libraries`）。补的是 016 的
        `category` 只是个字符串标签、分组本身没有身份：没有说明，也没有
        「这一组当前参与不参与检索」。一张新表，**不动 016 那两张**——
        `category` 列被复用为指向 `library_id` 的外键，代价（列名与含义不一致）
        记在 021 的文件头里。

        每个库自己绑 embedding 模型新增 022（`knowledge_library_embeddings`）。
        补的是一个 Chroma 约束造成的缺口：一个 collection 绑定一个 embedding
        函数、因而只有一种维度，所以「这个库用另一个模型」必然意味着
        「这个库进另一个 collection」。一张新表，不动 021——绑定关系是
        另一个生命周期（换模型要作废整库向量，改名不用），塞进 021 会让
        「改个库名」和「作废三千条向量」共用一条 UPDATE 路径。

        013 与 014 都刻意只用 `CREATE TABLE IF NOT EXISTS` + `INSERT OR IGNORE`
        + 条件 `UPDATE`，不用 `ALTER TABLE ADD COLUMN`：后者不幂等，而
        `runner.py` 在「脚本成功但版本记录失败」时会重跑整个脚本。
        020 与 021 同样只有 `CREATE TABLE/INDEX IF NOT EXISTS`——021 连种子
        数据都没有：内置库要按项目补，而迁移跑的时候项目可能一个都还没有。
        022 同理，且它一行种子都不能有：绑定是用户在 UI 里做的选择，
        迁移预设任何模型都等于硬编码模型（最高原则 15、16）。

        这份清单是写死的，所以加迁移必须显式改这里——那正是它的用途：
        让「悄悄多一个迁移」不可能发生。
        """
        migrations = sorted(
            path.name
            for path in (BACKEND_ROOT / "database" / "migrations").glob("*.sql")
        )
        assert migrations == [
            "001_initial_schema.sql",
            "002_facts_workflow_audit.sql",
            "003_seed_agents.sql",
            "004_bible_lifecycle.sql",
            "005_context_cache.sql",
            "006_chat_sessions.sql",
            "007_add_current_progress_chapter.sql",
            "008_outline_system.sql",
            "009_w24_one_way_doors.sql",
            "010_craft_reference_asset.sql",
            "011_canon_change_decisions.sql",
            "012_postcommit_task_audits.sql",
            "013_litellm_model_identity.sql",
            "014_chapter_goal_items.sql",
            "015_capability_fallbacks.sql",
            "016_knowledge_documents.sql",
            "017_job_type_continue_summarize.sql",
            "018_chapter_recycle_bin.sql",
            "019_conversation_responder.sql",
            "020_setting_import_sessions.sql",
            "021_knowledge_libraries.sql",
            "022_library_embeddings.sql",
            "023_job_dismissal.sql",
            "024_finding_supersession.sql",
            "025_finding_review_provenance.sql",
            "026_model_request_options.sql",
            "027_chapter_word_targets.sql",
            "060_fact_review_rounds.sql",
            "061_index_reliability.sql",
            "062_project_visibility.sql",
            "063_chapter_summary_evidence.sql",
            "064_workspace_agent.sql",
            "065_chapter_references.sql",
            "066_workspace_assistant_tasks.sql",
            "067_chat_action_receipts.sql",
            "068_workspace_runtime_receipts.sql",
            "069_workspace_operation_receipts.sql",
            "070_chat_candidate_batch_items.sql",
            "071_model_response_options.sql",
        ]

    @pytest.mark.parametrize(
        "filename",
        [
            "011_canon_change_decisions.sql",
            "012_postcommit_task_audits.sql",
            # 016 一并纳入：它建两张表加三个索引，正是这条守卫要盯的形状。
            "016_knowledge_documents.sql",
            # 018 同样：侧表 + 视图 + 索引，全部 IF NOT EXISTS，不动已有表。
            "018_chapter_recycle_bin.sql",
            # 023 是这条守卫直接改变过的一版：初稿写的是
            # `ALTER TABLE jobs ADD COLUMN dismissed_at`，而那句不幂等
            # （SQLite 没有 ADD COLUMN IF NOT EXISTS），重跑会抛
            # duplicate column name 让后端起不来。改成侧表之后才是这个形状。
            "023_job_dismissal.sql",
            "024_finding_supersession.sql",
            "025_finding_review_provenance.sql",
            "026_model_request_options.sql",
            "027_chapter_word_targets.sql",
            "062_project_visibility.sql",
            # 摘要证据独立旁表，不重写历史摘要，也不自动补造原文证明。
            "063_chapter_summary_evidence.sql",
            "064_workspace_agent.sql",
            "065_chapter_references.sql",
            "066_workspace_assistant_tasks.sql",
            "067_chat_action_receipts.sql",
            "068_workspace_runtime_receipts.sql",
            "069_workspace_operation_receipts.sql",
            "070_chat_candidate_batch_items.sql",
            "071_model_response_options.sql",
        ],
    )
    def test_new_migration_is_idempotent(self, filename: str) -> None:
        """新增迁移只能有 IF NOT EXISTS 建表/建索引，不得 DROP 或 ADD COLUMN。

        必须先剥掉 `--` 注释再判断：迁移文件的注释里会解释「为什么不用
        ADD COLUMN」，扫全文会把这段说明当成违规。
        """
        raw = (
            BACKEND_ROOT / "database" / "migrations" / filename
        ).read_text(encoding="utf-8")
        statements_only = "\n".join(
            line.split("--", 1)[0] for line in raw.splitlines()
        ).lower()

        assert "create table if not exists" in statements_only
        assert "drop table" not in statements_only
        assert "add column" not in statements_only
        for statement in statements_only.split(";"):
            if "create index" in statement:
                assert "if not exists" in statement

    #: 唯一一个含可执行裸 `ALTER TABLE ... ADD COLUMN` 的迁移。
    #:
    #: 上面那条 `test_new_migration_is_idempotent` 是**按文件选入**的，所以
    #: 007 从来没被它查过。下面补一条闭合守卫：全目录扫，只放行 007。
    #:
    #: ## 007 为什么不改
    #:
    #: `007_add_current_progress_chapter.sql` 第 4 行是
    #: `ALTER TABLE projects ADD COLUMN current_progress_chapter INTEGER DEFAULT 1;`。
    #: SQLite 没有 `ADD COLUMN IF NOT EXISTS`，而 `runner.py` 存在一个重跑窗口
    #: （脚本执行成功但版本记录失败），重跑会抛 duplicate column name，
    #: 整条迁移链断在这里、后端起不来。
    #:
    #: 但它已在现有库应用过，改内容会撞 `_verify_applied_unchanged()` 的 checksum
    #: 校验——理由与 009 完全相同，连同所有还原点一起作废（见
    #: `test_table_rebuild_migrations_disable_foreign_keys` 的说明）。重跑窗口极窄
    #: 且已由 `migrate()` 的迁移前备份覆盖，所以留着，只记下来。
    #:
    #: 实测全目录只有它一个：其余 15 个文件里的 "ADD COLUMN" 都在注释里，
    #: 是在解释为什么不用它。
    #:
    #: 新增迁移改用「侧表 + INSERT OR IGNORE + 条件 UPDATE」，照 023——
    #: 023 的初稿正是裸 ADD COLUMN，被上面那条守卫拦下才改成侧表的。
    _BARE_ADD_COLUMN_EXEMPTION = "007_add_current_progress_chapter.sql"

    def test_007_is_the_only_bare_add_column(self) -> None:
        """裸 `ADD COLUMN` 只允许存量的 007 一个。

        闭合扫描而不是按文件选入：选入式清单漏掉新文件时会静默放行，
        而这正是 007 一直没被查到的原因。
        """
        offenders: list[str] = []
        for path in sorted((BACKEND_ROOT / "database" / "migrations").glob("*.sql")):
            statements_only = "\n".join(
                line.split("--", 1)[0]
                for line in path.read_text(encoding="utf-8").splitlines()
            ).lower()
            if "add column" not in statements_only:
                continue
            if path.name == self._BARE_ADD_COLUMN_EXEMPTION:
                continue
            offenders.append(path.name)

        assert not offenders, (
            "这些迁移用了裸 ALTER TABLE ADD COLUMN。SQLite 没有 "
            "ADD COLUMN IF NOT EXISTS，而 runner.py 在「脚本成功但版本记录失败」"
            "时会重跑整个脚本，重跑会抛 duplicate column name 让后端起不来。\n"
            + "\n".join(f"  - {name}" for name in offenders)
            + "\n改用侧表 + INSERT OR IGNORE + 条件 UPDATE（照迁移 023）。"
        )

    def test_the_add_column_exemption_is_still_needed(self) -> None:
        """例外必须仍然名副其实。

        007 若哪天真被改掉了，这条会失败并提醒删掉例外——否则那段注释会继续
        描述一个不存在的状态，读到的人以为风险还在，或照它以为可以这么写。
        """
        path = (
            BACKEND_ROOT / "database" / "migrations" / self._BARE_ADD_COLUMN_EXEMPTION
        )
        assert path.exists(), f"例外指向的迁移不存在了：{path.name}"
        statements_only = "\n".join(
            line.split("--", 1)[0]
            for line in path.read_text(encoding="utf-8").splitlines()
        ).lower()
        assert "add column" in statements_only, (
            f"{path.name} 已经不含裸 ADD COLUMN，请删掉 _BARE_ADD_COLUMN_EXEMPTION。"
        )

    def test_table_rebuild_migrations_disable_foreign_keys(self) -> None:
        """重建整张表的迁移必须先关外键，否则 DROP TABLE 会静默清空引用表。

        ## 这条守卫存在的理由（实测结论）

        `PRAGMA foreign_keys=ON` 是连接级设置，`connection.py` 给每个连接都设了
        它，迁移走的 `execute_script` 也在这个连接上。在这个状态下
        `DROP TABLE 父表` 会触发所有引用表的 ON DELETE CASCADE。

        实测复刻（父表 1 行 + 两张 CASCADE 子表各 1 行）：

            迁移前  资产:1 版本:1 关系:1
            迁移后  资产:1 版本:0 关系:0
            PRAGMA foreign_key_check → 干净

        最后一行是这个坑真正致命的地方：**子表的行没了，于是也没有违规可报**。
        完整性检查通不出任何问题，数据静默消失且毫无征兆——正是 AGENTS.md
        说的「不会立刻报错、几十章之后才发现」那一类，所以用测试守住。

        ## 009 是已知的存量例外，不是可以照抄的先例

        `009_w24_one_way_doors.sql` 重建了 `bible_assets`（实测 7 张 CASCADE
        引用表：asset_tags、bible_asset_history、bible_asset_lifecycle、
        fact_assertions、narrative_line_links、outline_asset_projections、
        truth_events）与 `findings`，且**没有**这个 PRAGMA。

        两处里只有前者真的会丢数据：`findings` 目前没有任何 CASCADE 子表
        （实测 0 张），所以那一句 DROP 无害。写清楚是免得将来有人以为
        findings 也丢过行。

        已实测 009 的实际后果：库停在 008、写入一个 asset 与一条 asset_tags，
        升到 009 之后 `asset_tags` 归零，而 `PRAGMA foreign_key_check` 报干净
        （见 `test_migration_backup.py::test_009_silently_drops_cascade_children`）。

        ## 为什么只能列为例外

        它已经应用过，checksum 校验不允许再改动它。改了不只是本机起不来：
        所有还原点（手工备份、以及 `migrate()` 每次自动产生的
        `pre-migration-*.db`）都会一起失效——恰恰是留着救命的那些文件最先作废。
        而改了也换不回什么，已经被级联删掉的行不在了。新增一个迁移同样无效：
        丢的是**行**不是表结构。

        现有库侥幸未中招：009 的 `applied_at` 是 2026-08-18T13:01:05Z，
        而最早的项目 `created_at` 是同日 15:01:16Z——009 执行时库还是空的。
        这条风险现由 `migrate()` 的迁移前备份兜底
        （`test_migration_backup.py::test_backup_covers_the_009_gap`）。

        `010` 与 `017` 都做对了：两者都是「放宽 CHECK」的整表重建，
        脚本首尾各一句 PRAGMA。新写重建型迁移时照 010 或 017，不要照 009。
        """
        known_exception = "009_w24_one_way_doors.sql"
        violations: list[str] = []

        for path in sorted((BACKEND_ROOT / "database" / "migrations").glob("*.sql")):
            statements_only = "\n".join(
                line.split("--", 1)[0] for line in path.read_text(encoding="utf-8").splitlines()
            ).lower()
            if "drop table" not in statements_only:
                continue
            if path.name == known_exception:
                continue
            if "pragma foreign_keys = off" in statements_only.replace(
                "foreign_keys=off", "foreign_keys = off"
            ):
                continue
            violations.append(path.name)

        assert not violations, (
            "这些迁移重建了表但没关外键，DROP TABLE 会静默清空引用表：\n"
            + "\n".join(violations)
            + "\n在脚本开头加 PRAGMA foreign_keys=OFF、结尾加 ON（照迁移 010 或 017）。"
        )

    @staticmethod
    def _migration_statements(path: Path) -> str:
        """剥掉注释、并把 PRAGMA 写法归一化后的脚本正文（小写）。

        009 的注释里就写着 `DROP TABLE`（在解释它为什么无法条件化），
        不剥会把说明文字当语句。
        """
        body = "\n".join(
            line.split("--", 1)[0]
            for line in path.read_text(encoding="utf-8").splitlines()
        ).lower()
        return body.replace("foreign_keys=off", "foreign_keys = off").replace(
            "foreign_keys=on", "foreign_keys = on"
        )

    def test_foreign_keys_off_comes_before_the_first_drop(self) -> None:
        """位置也要对：写在第一个 DROP 之后等于没写。

        上一条只查「有没有这一句」。一个把 PRAGMA 放在脚本末尾的迁移能通过它，
        却完全不起作用——而这种错在 review 时极难看出来，因为两行代码都在。
        """
        violations: list[str] = []
        for path in sorted((BACKEND_ROOT / "database" / "migrations").glob("*.sql")):
            body = self._migration_statements(path)
            off = body.find("pragma foreign_keys = off")
            drop = body.find("drop table")
            if off == -1 or drop == -1:
                continue
            if off > drop:
                violations.append(path.name)

        assert not violations, (
            "PRAGMA foreign_keys=OFF 出现在第一个 DROP TABLE 之后，不起作用：\n"
            + "\n".join(violations)
        )

    def test_scripts_that_disable_foreign_keys_restore_them(self) -> None:
        """关了必须再开回来。

        `PRAGMA foreign_keys` 是**连接级**设置：留在 OFF 会让同一条连接上后续
        所有写入都不再校验外键。迁移跑在应用启动路径上，那条连接随后要服务
        整个进程——这个后果比漏关更大，且同样没有任何现象。
        """
        violations: list[str] = []
        for path in sorted((BACKEND_ROOT / "database" / "migrations").glob("*.sql")):
            body = self._migration_statements(path)
            off = body.find("pragma foreign_keys = off")
            if off == -1:
                continue
            if "pragma foreign_keys = on" not in body[off:]:
                violations.append(path.name)

        assert not violations, (
            "这些迁移关掉了外键但没在脚本末尾恢复，该连接后续写入都不再校验外键：\n"
            + "\n".join(violations)
        )

    def test_foreign_key_guards_detect_violations(self, tmp_path: Path) -> None:
        """守卫自检：永远通过的守卫比没有守卫更危险。

        与 `test_architecture_guards.py::test_guard_detects_violation` 同理。
        三个分支各造一份反例，验判定逻辑真的会亮。
        """
        missing = tmp_path / "999_missing.sql"
        missing.write_text("DROP TABLE parent;\n", encoding="utf-8")
        body = self._migration_statements(missing)
        assert "drop table" in body
        assert "pragma foreign_keys = off" not in body, "缺失检查失效"

        late = tmp_path / "998_late.sql"
        late.write_text(
            "DROP TABLE parent;\nPRAGMA foreign_keys=OFF;\n", encoding="utf-8"
        )
        body = self._migration_statements(late)
        assert body.find("pragma foreign_keys = off") > body.find("drop table"), (
            "顺序检查失效"
        )

        unrestored = tmp_path / "997_unrestored.sql"
        unrestored.write_text(
            "PRAGMA foreign_keys=OFF;\nDROP TABLE parent;\n", encoding="utf-8"
        )
        body = self._migration_statements(unrestored)
        off = body.find("pragma foreign_keys = off")
        assert "pragma foreign_keys = on" not in body[off:], "恢复检查失效"


# ============================================================================
# W30 新增守卫
#
# 与上面 Phase 9 守卫的分工：上面钉住「提交路径不绕过 State Manager」，
# 这里钉住 W30 新引入的三样东西——执行审计、队列级去重、显式批量触发——
# 各自的边界。不重复也不放宽任何既有断言。
# ============================================================================


class TestPostcommitTasksNeverTouchChapterTables:
    """后处理任务不得直接 UPDATE chapters，也不得直接写 Canon。"""

    def test_postcommit_service_never_updates_chapters_directly(self) -> None:
        """摘要必须经 StateManager.save_chapter_summary，不能自己 UPDATE chapters。"""
        path = BACKEND_ROOT / "services" / "postcommit_service.py"
        violations = [
            statement
            for statement in _write_statements(path)
            if "update chapters" in statement or "into chapters" in statement
        ]
        assert not violations, (
            "提交后任务不得直接写章节表，摘要等派生字段必须经 State Manager"
            "（最高原则 11）：\n" + "\n".join(violations)
        )

    def test_audit_store_never_updates_chapters_or_canon(self) -> None:
        path = BACKEND_ROOT / "database" / "postcommit_audit_store.py"
        for statement in _write_statements(path):
            for table in CHAPTER_CANON_TABLES + ("bible_assets", "canon_change_decisions"):
                assert f"into {table} " not in statement, statement[:100]
                assert f"into {table}(" not in statement, statement[:100]
                assert f"update {table} " not in statement, statement[:100]

    def test_audit_store_only_writes_the_audit_table(self) -> None:
        """审计写入口只能写 postcommit_task_audits 一张表。"""
        path = BACKEND_ROOT / "database" / "postcommit_audit_store.py"
        statements = _write_statements(path)
        assert statements, "审计写入口没有任何写语句，说明它没在写审计"
        for statement in statements:
            assert AUDIT_TABLE in statement, (
                f"审计写入口出现了非审计表的写入：{statement[:100]}"
            )

    def test_audit_store_is_append_only(self) -> None:
        """审计只追加：没有 UPDATE 也没有 DELETE，改写审计等于伪造执行历史。"""
        path = BACKEND_ROOT / "database" / "postcommit_audit_store.py"
        for statement in _write_statements(path):
            assert not statement.startswith("update "), statement[:100]
            assert not statement.startswith("delete from"), statement[:100]
            assert not statement.startswith("replace into"), statement[:100]

    def test_state_manager_is_the_only_chapter_table_writer(self) -> None:
        """反向证明：`chapters` 的写入方仍只有既有白名单内的文件。

        与 `TestOnlyStateManagerWritesChapterCanon` 的区别：那条扫 4 张章节
        Canon 表，这条专门盯 `chapters` 一张表，并把 W30 新增的两个模块
        （审计写入口、队列写入口）显式纳入扫描范围。
        """
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True, skip=CANON_WRITE_ALLOWED):
            for statement in _write_statements(path):
                if "update chapters " in statement or "into chapters " in statement:
                    violations.append(f"{relative}：{statement[:100]}")
        assert not violations, (
            "只有 State Manager 能写章节表（最高原则 11）：\n"
            + "\n".join(f"  - {item}" for item in violations)
        )


class TestAuditIsNotASourceOfTruth:
    """审计是执行记录，不得成为事实源。"""

    @pytest.mark.parametrize("name", ["context_builder.py", "state_manager.py"])
    def test_audit_table_is_never_read_by_context_or_canon(self, name: str) -> None:
        """上下文组装与 Canon 写入都不得读审计表。

        一旦 ContextPacket 或 Canon 判定开始读审计，审计就从「记录」变成了
        「依据」，那正是本轮要避免的事。
        """
        for path in BACKEND_ROOT.rglob(name):
            if ".venv" in path.parts:
                continue
            for sql in _string_constants(path):
                normalized = " ".join(sql.lower().split())
                if AUDIT_TABLE in normalized:
                    pytest.fail(f"{name} 引用了执行审计表：{normalized[:90]}")

    def test_no_module_outside_audit_store_reads_audit_as_input(self) -> None:
        """除审计写入口与路由投影外，没有模块把审计表当输入。

        允许清单：
        - `database/postcommit_audit_store.py`：审计自己的读写入口。
        - `api/commit_router.py`：把审计投影成只读视图给 UI 看。
        """
        allowed = {"database/postcommit_audit_store.py", "api/commit_router.py"}
        violations: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            if relative in allowed:
                continue
            for sql in _string_constants(path):
                normalized = " ".join(sql.lower().split())
                if f"from {AUDIT_TABLE}" in normalized or f"join {AUDIT_TABLE}" in normalized:
                    violations.append(f"{relative}：{normalized[:90]}")
        assert not violations, (
            "审计不得成为事实源，不允许被回读用于业务判定：\n" + "\n".join(violations)
        )

    def test_deleting_audits_does_not_affect_canon(self, tmp_path) -> None:
        """行为证明：删掉全部审计，Canon 与派生业务数据一字不变。"""
        from database.postcommit_store import PostcommitStore
        from services.commit_service import CommitService
        from services.postcommit_service import PostcommitService
        from tests.conftest_db import (
            make_chapter,
            make_job,
            make_project,
            make_test_db,
            make_volume,
        )
        from tests.test_phase9_commit_service import StubGate

        draft = "第一段。\n\n第二段。"
        db = make_test_db(tmp_path, "w30_audit_not_truth.db")
        try:
            project_id = make_project(db)
            volume_id = make_volume(db, project_id)
            chapter_id = make_chapter(
                db, project_id, volume_id, number=1, status="awaiting_confirm"
            )
            make_job(db, project_id, chapter_id=chapter_id)
            db.execute(
                "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
                (draft, chapter_id),
            )
            CommitService(db, gate_reader=StubGate()).commit_chapter(
                chapter_id,
                base_draft_hash=CommitService.draft_hash(draft),
                selected_proposal_ids=[],
            )
            PostcommitService(db).run_once()

            assert db.query_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") > 0
            before = (
                db.query_scalar(
                    "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
                ),
                db.query_scalar(
                    "SELECT word_count FROM chapter_metrics WHERE chapter_id = ?",
                    (chapter_id,),
                ),
                db.query_scalar(
                    "SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)
                ),
            )

            db.execute(f"DELETE FROM {AUDIT_TABLE}")

            after = (
                db.query_scalar(
                    "SELECT summary FROM chapters WHERE chapter_id = ?", (chapter_id,)
                ),
                db.query_scalar(
                    "SELECT word_count FROM chapter_metrics WHERE chapter_id = ?",
                    (chapter_id,),
                ),
                db.query_scalar(
                    "SELECT content FROM chapters WHERE chapter_id = ?", (chapter_id,)
                ),
            )
            assert before == after, "删掉审计影响了业务数据，说明它被当成了事实源"
        finally:
            db.close()


class TestVectorOutboxDedupBoundaries:
    """队列级去重的边界。"""

    def test_dedup_never_merges_across_projects(self) -> None:
        """去重 SQL 的 WHERE 必须同时按 project_id 与来源限定。

        少一个 project_id 条件就会把另一本书的待办队列一起删掉。
        """
        path = BACKEND_ROOT / "database" / "postcommit_store.py"
        deletes = [
            statement
            for statement in _write_statements(path)
            if statement.startswith("delete from vector_outbox")
        ]
        assert deletes, "队列写入口没有去重删除语句"
        for statement in deletes:
            assert "project_id = ?" in statement, (
                f"去重删除没有按项目限定，会跨项目合并：{statement[:120]}"
            )

    def test_dedup_only_removes_unconsumed_pending_rows(self) -> None:
        """去重只能动 pending：done 是历史，failed 可重试，processing 已被抢到。"""
        path = BACKEND_ROOT / "database" / "postcommit_store.py"
        for statement in _write_statements(path):
            if not statement.startswith("delete from vector_outbox"):
                continue
            if "status in ('pending', 'failed', 'processing')" in statement:
                # drop_pending_ops：删索引时清空未消费队列，是显式的索引删除
                # 语义，不是入队去重。它由 delete_project_index 调用。
                continue
            assert "status = 'pending'" in statement, (
                f"入队去重动了非 pending 行：{statement[:120]}"
            )

    def test_state_manager_does_not_inline_dedup_sql(self) -> None:
        """去重规则只有一份实现：State Manager 走队列入口，不自己拼 SQL。"""
        source = (BACKEND_ROOT / "database" / "state_manager.py").read_text(encoding="utf-8")
        assert "PostcommitStore(self._db).enqueue_vector_op(" in source
        for sql in _string_constants(BACKEND_ROOT / "database" / "state_manager.py"):
            normalized = " ".join(sql.lower().split())
            assert "delete from vector_outbox" not in normalized, (
                "state_manager.py 自己删了 vector_outbox，去重规则出现第二份实现"
            )


class TestNoResidentWorkerOrNetwork:
    """没有常驻后台线程被测试依赖，也没有真实网络调用。"""

    @pytest.mark.parametrize(
        "relative",
        [
            "services/postcommit_service.py",
            "database/postcommit_store.py",
            "database/postcommit_audit_store.py",
            "api/commit_router.py",
        ],
    )
    def test_no_thread_or_process_spawning(self, relative: str) -> None:
        """闭环相关模块不得起线程、进程或 asyncio 常驻任务。"""
        path = BACKEND_ROOT / relative
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        forbidden = {"threading", "multiprocessing", "concurrent.futures", "subprocess", "sched"}
        assert not (forbidden & imported), (
            f"{relative} 导入了可能起常驻后台执行体的模块：{forbidden & imported}"
        )

        banned_calls = {"Thread", "Timer", "Process", "create_task", "ensure_future"}
        found: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = None
                if isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                elif isinstance(node.func, ast.Name):
                    name = node.func.id
                if name in banned_calls:
                    found.append(name)
        assert not found, f"{relative} 出现了后台执行体创建调用：{found}"

    def test_batch_entry_point_is_bounded(self) -> None:
        """批量执行必须有硬上限，不允许无界执行。"""
        from services.postcommit_service import MAX_BATCH_LIMIT, PostcommitService

        assert MAX_BATCH_LIMIT <= 50
        assert "limit" in PostcommitService.run_pending.__code__.co_varnames

    def test_audit_and_batch_modules_do_not_import_providers(self) -> None:
        forbidden = {"providers.registry", "httpx", "requests", "chromadb", "openai"}
        for relative in ("database/postcommit_audit_store.py",):
            path = BACKEND_ROOT / relative
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            assert not (forbidden & imported), (
                f"{relative} 导入了可能发起真实网络请求的模块：{forbidden & imported}"
            )


class TestW30DefinitionsAreUnique:
    """新增定义唯一——用 AST 数定义次数，不靠 import 成功。"""

    @pytest.mark.parametrize(
        ("relative", "name", "node_type"),
        [
            ("database/postcommit_audit_store.py", "PostcommitAuditStore", ast.ClassDef),
            ("database/postcommit_audit_store.py", "TaskAuditDraft", ast.ClassDef),
            ("database/postcommit_store.py", "enqueue_vector_op", ast.FunctionDef),
            ("services/postcommit_service.py", "PostcommitBatchResult", ast.ClassDef),
            ("services/postcommit_service.py", "run_pending", ast.FunctionDef),
            ("services/postcommit_service.py", "pending_count", ast.FunctionDef),
            ("services/postcommit_service.py", "_transition_with_audit", ast.FunctionDef),
            ("schemas/commit.py", "PostcommitRunRequest", ast.ClassDef),
            ("schemas/commit.py", "PostcommitRunResponse", ast.ClassDef),
            ("schemas/commit.py", "PostcommitTaskAuditView", ast.ClassDef),
            ("workflows/nodes.py", "make_prepare_canon_proposals_adapter", ast.FunctionDef),
            ("workflows/nodes.py", "prepare_canon_proposals", ast.FunctionDef),
        ],
    )
    def test_definition_appears_exactly_once(self, relative: str, name: str, node_type) -> None:
        path = BACKEND_ROOT / relative
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        count = sum(
            isinstance(node, node_type) and node.name == name for node in ast.walk(tree)
        )
        assert count == 1, f"{relative} 中 {name} 定义了 {count} 次"

    def test_renamed_symbol_leaves_no_stale_definition(self) -> None:
        """旧名 make_modify_canon 必须彻底消失，不留第二个入口。"""
        source = (BACKEND_ROOT / "workflows" / "nodes.py").read_text(encoding="utf-8")
        tree = ast.parse(source, filename="nodes.py")
        stale = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in ("make_modify_canon", "modify_canon")
        ]
        assert not stale, f"重命名后仍留着旧定义：{stale}"

    def test_no_second_chapter_canon_write_path(self) -> None:
        """重命名后的适配器仍不得调用 commit_chapter。"""
        path = BACKEND_ROOT / "workflows" / "nodes.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        calls = [
            ast.unparse(node)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "commit_chapter"
        ]
        assert not calls, (
            "工作流节点出现了 commit_chapter 调用，等于新增第二条章节 Canon 写入路径"
        )

    def test_new_routes_registered_exactly_once(self, tmp_path) -> None:
        """新增的两个接口各注册一次，且不遮蔽 26.6 的既有接口。"""
        from fastapi.testclient import TestClient

        from main import create_app, generate_launch_token
        from utils.auth import TOKEN_HEADER
        from utils.paths import RuntimePaths

        token = generate_launch_token()
        app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
        with TestClient(app) as client:
            client.headers.update({TOKEN_HEADER: token})
            found: list[tuple[str, str]] = []

            def walk(router) -> None:
                original = getattr(router, "original_router", router)
                for route in getattr(original, "routes", []):
                    path = getattr(route, "path", None)
                    methods = getattr(route, "methods", None)
                    if path and methods:
                        for method in methods - {"HEAD", "OPTIONS"}:
                            found.append((method, path))
                    walk(route)

            walk(client.app.router)
            for entry in (
                ("POST", "/api/postcommit-tasks/run"),
                ("GET", "/api/postcommit-tasks/audits"),
                ("POST", "/api/postcommit-tasks/{task_id}/retry"),
                ("GET", "/api/postcommit-tasks"),
            ):
                assert found.count(entry) == 1, f"接口注册次数不为 1：{entry}"

    def test_still_only_three_named_crews(self) -> None:
        """没有第四个命名 Crew（规格 9.7）。"""
        crews_dir = BACKEND_ROOT / "workflows" / "crews"
        modules = sorted(
            path.name for path in crews_dir.glob("*.py") if path.name != "__init__.py"
        )
        assert modules == [
            "editorial_review_crew.py",
            "planning_crew.py",
            "roundtable_crew.py",
        ], f"命名 Crew 模块发生变化：{modules}"

        crew_builders: list[str] = []
        for path in crews_dir.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            crew_builders.extend(
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("build_")
                and node.name.endswith("_crew")
            )
        assert sorted(crew_builders) == [
            "build_editorial_review_crew",
            "build_planning_crew",
            "build_roundtable_crew",
        ], f"命名 Crew 工厂数量或名称发生变化：{sorted(crew_builders)}"

        # 更强的一条：`Crew(...)` 只能在 workflows/crews/ 里构造。
        # 只数工厂函数挡不住有人在别处直接 new 一个 Crew。
        outside: list[str] = []
        for path, relative in _scannable_files(skip_tests=True):
            if relative.startswith("workflows/crews/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "Crew"
                ):
                    outside.append(relative)
        assert not outside, (
            "workflows/crews/ 之外出现了 Crew 构造（规格 9.7：3 个 Crew 之外不得"
            f"出现 Crew）：{sorted(set(outside))}"
        )

    def test_agents_do_not_import_database(self) -> None:
        """Agent 不得导入 database.*（规格 7.5）。

        与 test_architecture_guards.py 的既有守卫同向：这里在 W30 的新增文件
        全部落地之后再验一遍，确保本轮没有从审计或队列方向开出新的口子。
        """
        violations: list[str] = []
        for path in (BACKEND_ROOT / "agents").rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                modules: list[str] = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                for module in modules:
                    if module == "database" or module.startswith("database."):
                        violations.append(
                            f"{path.relative_to(BACKEND_ROOT).as_posix()}：{module}"
                        )
        assert not violations, (
            "Agent 只读 ContextPacket，不得导入 database.*：\n" + "\n".join(violations)
        )
