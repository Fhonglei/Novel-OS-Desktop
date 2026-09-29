# ============================================================================
# 遥测关闭：必须是本文件最前面的可执行代码，早于任何 crewai / opentelemetry 导入。
#
# 规格依据：第 9.8 节。CrewAI 内置 OpenTelemetry 上报，默认开启，
# 上报地址 https://telemetry.crewai.com:4319/v1/traces。
# 判定逻辑位于 vendor 源码 crewai_core/telemetry.py:222-227，
# 读取 OTEL_SDK_DISABLED / CREWAI_DISABLE_TELEMETRY / CREWAI_DISABLE_TRACKING，
# 任一为 "true" 即禁用。这里三个都设，不留缝隙。
#
# 为什么必须在导入之前：telemetry.py 在模块导入期就会构造 provider 与
# BatchSpanProcessor。等 import 完再设环境变量已经晚了。
#
# 本项目承诺数据不出本机，这不是可选项。
# ============================================================================
import os

os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_DISABLE_TRACKING"] = "true"

# 同时确保不启用 LangSmith / LangChain 云端追踪（规格 9.8）。
# 外部环境可能已经设过，这里主动清除，避免开发机上误开云端上报。
for _trace_var in (
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "LANGCHAIN_ENDPOINT",
    "LANGSMITH_ENDPOINT",
):
    os.environ.pop(_trace_var, None)

# ============================================================================
# LiteLLM 的离线化：同样必须早于任何触发 litellm 导入的语句。
#
# litellm 在**模块导入期**会请求
# https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json
# 拉远程价格表（litellm_core_utils/get_model_cost_map.py）。失败时它会降级到
# 包内的 model_prices_and_context_window_backup.json，所以不是致命错误——
# 但降级发生在**读超时之后**，等于给 sidecar 每次启动白加数秒等待。
# 桌面版必须能离线首启（规格最高原则 1、19.4 数据不出本机）。
#
# 设为 True 后直接读本地备份，零网络请求。本项目的价格来自
# model_configs.price_input_per_1m / price_output_per_1m（用户在 UI 填），
# 不使用 litellm 的任何成本计算，所以远程价格表对本项目毫无价值。
#
# 另一处离线阻塞点在 tiktoken 的 BPE 文件上，不是环境变量能解决的，
# 见 scripts/normalize-litellm-tokenizers.py。
# ============================================================================
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

# ============================================================================
# CrewAI 的落盘位置：同样必须早于 crewai 导入。
#
# 规格依据：第 25.2 节规则 6——运行数据不得写入 %APPDATA% / %LOCALAPPDATA%，
# 统一由 NOVEL_OS_DATA_DIR 定位到 D 盘。
#
# 不设这个变量时，crewai 走 `appdirs.user_data_dir(Path.cwd().name, "CrewAI")`
# （vendor 源码 crewai_core/paths.py:16-26），在 Windows 上落到
# %LOCALAPPDATA%\CrewAI\<当前工作目录名>\latest_kickoff_task_outputs.db。
# 实测确实生成了，而且目录名取自 cwd，于是同一个项目在不同工作目录下会散成好几份。
#
# 这个变量名叫 STORAGE_DIR 但被当作 **app name** 传给 appdirs，不是拼在后面：
# 传绝对路径时 Windows 的 join 会整段顶掉前缀，所以给绝对路径正好等于直接指定目录
# （已实测）。
#
# 这里只用环境变量与规格兜底值，不调用 RuntimePaths.resolve()——那个方法会建目录，
# 而此刻 argparse 还没跑，--data-dir 可能另有指定。真正的对齐在解析完参数之后
# （见 _apply_crewai_storage_dir 的调用点）。
# ============================================================================
from pathlib import Path as _Path  # noqa: E402

from utils.paths import DEFAULT_DATA_DIR as _DEFAULT_DATA_DIR  # noqa: E402


def _crewai_storage_dir(data_dir: str | _Path | None = None) -> str:
    """CrewAI 落盘目录。给 None 时按「环境变量 > 规格兜底值」推导。"""
    if data_dir:
        base = _Path(data_dir)
    else:
        env_dir = os.environ.get("NOVEL_OS_DATA_DIR")
        base = _Path(env_dir) if env_dir else _DEFAULT_DATA_DIR
    return str(base / "crewai")


# 外部是否已经显式指定过。记下来，因为 argparse 解析完还要按 --data-dir 对齐一次，
# 那一次也不该顶掉外部的显式设置。
#
# 这个标记是被咬出来的。原先两处都直接赋值，于是**测试**里只要有谁 `import main`，
# conftest.py 设好的 .tmp 路径就被盖成真实数据目录，全量跑真的往
# D:\Novel-OS-Desktop-Data\crewai\ 写了东西——而测试绝不能碰真实运行数据
# （见 conftest.py 里 `temp_data_dir` 的约定）。
CREWAI_STORAGE_DIR_IS_EXTERNAL = bool(os.environ.get("CREWAI_STORAGE_DIR"))

if not CREWAI_STORAGE_DIR_IS_EXTERNAL:
    os.environ["CREWAI_STORAGE_DIR"] = _crewai_storage_dir()

# --- 以上是遥测硬关闭、LiteLLM 离线化与 CrewAI 落盘位置，以下才允许其他导入 ---

import argparse
import json
import logging
import secrets
import socket
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from api.health import build_health_router
from utils.auth import LaunchTokenMiddleware
from utils.cors import ALLOWED_HEADERS, ALLOWED_METHODS, ALLOWED_ORIGINS
from utils.logging_setup import setup_logging
from utils.paths import RuntimePaths

logger = logging.getLogger("novel_os.main")

APP_VERSION = "0.1.0-phase0"


def _replace_runtime_refs(value: Any, replacements: dict[int, Any], seen: set[int] | None = None) -> Any:
    """在恢复数据库后，将现有服务对象图中的旧运行时引用替换掉。"""
    if seen is None:
        seen = set()
    direct = replacements.get(id(value))
    if direct is not None:
        return direct
    if value is None or isinstance(value, (str, bytes, int, float, bool, Path)):
        return value
    marker = id(value)
    if marker in seen:
        return value
    seen.add(marker)
    if isinstance(value, dict):
        for key, item in list(value.items()):
            value[key] = _replace_runtime_refs(item, replacements, seen)
        return value
    if isinstance(value, (list, set, tuple)):
        replaced = [_replace_runtime_refs(item, replacements, seen) for item in value]
        if isinstance(value, tuple):
            return tuple(replaced)
        if isinstance(value, set):
            value.clear(); value.update(replaced); return value
        value[:] = replaced
        return value
    attributes = getattr(value, "__dict__", None)
    if isinstance(attributes, dict):
        for name, item in list(attributes.items()):
            new_item = _replace_runtime_refs(item, replacements, seen)
            if new_item is not item:
                try:
                    setattr(value, name, new_item)
                except (AttributeError, TypeError):
                    pass
    return value


def _rebind_runtime_services(app: FastAPI, old_db: Any, new_db: Any, paths: RuntimePaths) -> None:
    """切换活动数据库并重建所有持有旧连接的进程内服务。"""
    from database.job_store import JobStore
    from services.job_event_bus import JobEventBus
    from services.job_execution import CancellationRegistry
    from services.backup_service import BackupService
    from workflows.executor import ChapterWorkflowExecutor

    old_executor = getattr(app.state, "job_executor", None)
    old_store = getattr(app.state, "job_store", None)
    old_bus = getattr(app.state, "job_event_bus", None)
    old_cancel = getattr(app.state, "cancellation_registry", None)
    if old_executor is not None:
        old_executor.shutdown()
    if old_bus is not None:
        old_bus.close()
    if old_cancel is not None:
        old_cancel.clear()

    new_bus = JobEventBus()
    new_cancel = CancellationRegistry()
    new_store = JobStore(new_db, event_publisher=new_bus)
    replacements = {id(old_db): new_db, id(old_store): new_store, id(old_bus): new_bus, id(old_cancel): new_cancel}
    for name, value in list(app.state._state.items()):
        if name not in {"db", "job_store", "job_event_bus", "cancellation_registry", "job_executor"}:
            _replace_runtime_refs(value, replacements)

    deps = getattr(old_executor, "_deps", None)
    if deps is None:
        raise RuntimeError("工作流执行器依赖未初始化，无法重建应用服务。")
    _replace_runtime_refs(deps, replacements)
    new_executor = ChapterWorkflowExecutor(
        db=new_db, job_store=new_store, job_event_bus=new_bus,
        cancellation=new_cancel, deps=deps,
    )
    _replace_runtime_refs(app.state._state, {id(old_executor): new_executor})
    app.state.db = new_db
    app.state.job_event_bus = new_bus
    app.state.cancellation_registry = new_cancel
    app.state.job_store = new_store
    app.state.job_executor = new_executor
    app.state.backup_service = BackupService(new_db, paths.backups_dir)


def pick_free_port() -> int:
    """向系统申请一个空闲端口。

    规格 19.2 要求端口随机分配，不使用固定端口。做法是绑定到 0 号端口让
    操作系统挑一个空闲的，读出来再立刻释放，交给 uvicorn 复用。

    这中间存在极小的竞争窗口（释放到 uvicorn 重新绑定之间），单机自用场景
    可以接受；uvicorn 若绑定失败会直接报错退出，不会静默降级到其他端口。

    **生产启动路径不用这个函数**，用 `bind_loopback_listener()`——它把 socket
    留在手里，既没有上面那个窗口，也让握手可以在「端口已在监听」之后才发出。
    这里保留它是因为若干测试要的只是「一个当前空闲的端口号」。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def bind_loopback_listener() -> socket.socket:
    """绑定一个随机空闲端口并开始监听，把 socket 本身交给调用方。

    与 `pick_free_port()` 的差别是**不释放**：socket 一直握在手里，直接交给
    uvicorn（`server.run(sockets=[...])`），所以没有「读出端口号再重新绑定」
    那段窗口，也就不存在期间被别的进程抢走的可能。

    真正的用途是让握手行名副其实。握手的契约是「就绪」（见 main() 里那段
    说明），而 socket 一旦进入 listen 状态，客户端的 connect() 就会成功
    ——请求排在 backlog 里等 uvicorn 来 accept，不会收到「连接被拒」。

    只监听回环地址（规格 19.2）。不要改成 0.0.0.0。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    # backlog 给 128：冷启动时前端可能连着发好几个请求，而 uvicorn 还没开始
    # accept，队列太浅会让多出来的连接直接被拒。
    sock.listen(128)
    return sock


def generate_launch_token() -> str:
    """生成高熵启动令牌（规格 19.2）。

    32 字节 urlsafe 随机串，约 256 位熵。每次启动重新生成，不落盘持久化，
    仅通过 stdout 的握手行交给 Tauri 父进程。
    """
    return secrets.token_urlsafe(32)


def create_app(launch_token: str, paths: RuntimePaths) -> FastAPI:
    """组装 FastAPI 应用。

    Phase 1 起在 lifespan 中打开数据库并跑迁移。
    后续 Phase 的路由在这里逐步注册。
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 打开 SQLite 并升级到最新 schema（规格 21.1 第 3 项）。
        # 迁移失败必须阻止启动：带着不完整的 schema 运行会在写入时
        # 报出难以定位的错误，不如在这里直接失败并给出明确原因。
        from database.migrations.runner import get_current_version, init_database
        from database.job_store import JobStore
        from services.job_event_bus import JobEventBus
        from services.job_execution import CancellationRegistry
        from services.secret_store import SecretStore

        logger.info("正在打开数据库 %s", paths.db_path)
        app.state.runtime_paths = paths
        database = init_database(paths.db_path)
        app.state.db = database
        logger.info(
            "数据库就绪，schema 版本 %s，数据目录 %s",
            get_current_version(database),
            paths.data_dir,
        )

        # DPAPI 密钥存储（规格 19.1、25.1）。密文落 Data\secrets\。
        # SecretStore 的构造函数会校验目录不在 %APPDATA% 之下，
        # 路径配错时启动即失败，而不是悄悄把密钥写到 C 盘。
        app.state.secret_store = SecretStore(paths.secrets_dir)
        logger.info("密钥存储就绪，目录 %s", paths.secrets_dir)
        app.state.job_event_bus = JobEventBus()
        app.state.cancellation_registry = CancellationRegistry()
        app.state.job_store = JobStore(
            database, event_publisher=app.state.job_event_bus
        )

        # 工作流执行器（规格 9.2：检查点与续跑）。Phase 7 W23 起注入。
        # 注入后 rerun-node / resolve-interrupt / resume-from-checkpoint 三个
        # 接口不再返回 503，而是调用执行器的对应方法。
        from workflows.executor import ChapterWorkflowExecutor
        from workflows.graph import WorkflowDependencies
        from workflows.adapters import (
            ConstraintKeeperAdapter,
            ContextBuilderAdapter,
            ContextPacketBridgeAdapter,
            ForeshadowTrackerAdapter,
            OutlineDirectorAdapter,
            PacingControllerAdapter,
            DraftRevisorAdapter,
            # 人审批准后把整章草稿落到 chapters.draft_content。不接线的话生成
            # 会「成功但正文不见了」（见 workflows/ports.py DraftWriterPort）。
            DraftWriterAdapter,
            AiStyleDetectorAdapter,
            ProseWriterAdapter,
            AgentCheckerAdapter,
            AgentReviewerAdapter,
            PlanningCrewAdapter,
            # 提交后闭环第 1 项（规格第 16 章第 1 项、7.4）。
            ChapterSummarizerAdapter,
            # 提交后闭环第 2 项（规格 5.4、17.3）。
            MemoryPatchExtractorAdapter,
            # 提交后闭环第 9 项（规格第 16 章第 9 项）。
            NearTermOutlineUpdaterAdapter,
            # 选区 / 光标分支（规格 6）。
            ProseContinuerAdapter,
            SelectionPatchWriterAdapter,
            SelectionRevisorAdapter,
            SummarizerAdapter,
        )
        from database.state_manager import StateManager
        from services.revision_patch_service import RevisionPatchService
        from workflows.editorial_adapter import EditorialReviewCrewAdapter
        from workflows.agent_factory import WorkflowAgentFactory
        from services.context_builder import ContextBuilder
        from providers.crew_llm import build_crew_llm
        from database.agent_run_audit import AgentRunAuditStore
        from models.resolver import ModelResolver

        # W24 范围：PlanningCrewAdapter 已实现，替换占位。
        # 其余 4 个 Agent（outline_director / pacing_controller / foreshadow_tracker /
        # 两个 constraint_keeper）留待后续步骤实现。
        resolver = ModelResolver(database)
        secret_store = app.state.secret_store

        def crew_llm_factory(agent_id: str, job_id: str | None) -> Any:
            """Crew LLM 工厂，按 agent_id 解析模型。"""
            return build_crew_llm(
                agent_id=agent_id,
                resolver=resolver,
                secret_store=secret_store,
                job_id=job_id,
                audit_callback=AgentRunAuditStore(database).record,
            )

        # W24：模型仅在节点实际执行时由 workflow 工厂解析与构造；未绑定时
        # ModelResolver 保持抛出既有中文 ModelNotBoundError，绝不回退。
        agent_factory = WorkflowAgentFactory(database, secret_store)

        # 向量索引句柄要在 ContextBuilder 之前建好：槽位 10（语义检索补充，
        # 规格 11.2 第 10 项）需要它。
        #
        # 索引是懒建的：ChromaVectorIndex 的构造会拉起 numpy/onnxruntime，
        # 几百毫秒。未绑定 embedding 时根本不该付这个代价，所以包一层
        # LazyVectorIndex，第一次真要用时才建。未绑定时它会明确报错，
        # 由调用方按各自的降级口径处理，不会静默丢数据。
        from services.embedding_provider import ResolvedEmbedding
        from services.vector_index import LazyVectorIndex

        app.state.embedding_provider = ResolvedEmbedding(
            database, resolver=resolver, secret_store=secret_store
        )
        app.state.vector_index = LazyVectorIndex(
            indexes_dir=paths.indexes_dir,
            embedding=app.state.embedding_provider,
        )

        # 只有这一处 ContextBuilder 拿到索引句柄。
        #
        # 另外四处（chat_router、outline_router、adapters、chat_service）只有
        # db，于是槽位 10 在那些路径上保持不可用 —— 这是刻意的：对话那条路
        # 本来就不该注入小说记忆（最高原则 17），其余几处少一类可选补充
        # 不影响正确性（规格 11.2 末句：语义检索只是补充）。
        context_builder = ContextBuilder(
            database, vector_index=app.state.vector_index
        )
        context_bridge = ContextPacketBridgeAdapter(context_builder)

        from database.repositories import FactRepository
        from services.chapter_operations_service import REQUIRED_GENERATION_AGENT_IDS
        from services.fact_validation_service import FactValidationService
        fact_validation = FactValidationService(FactRepository(database))

        workflow_deps = WorkflowDependencies(
            # 预算按共用这份 packet 的全部 Agent 里最紧的槽位取（规格 11.4）。
            # 用与 readiness 门禁同一份名单：门禁已保证它们启动前都能解析到模型，
            # 所以「取最小值」不会因为某个槽位没绑而静默落回兜底值。
            # 两处若各持一份名单必然不同步，一处定义不会。
            context_builder=ContextBuilderAdapter(
                context_builder, budget_agent_ids=REQUIRED_GENERATION_AGENT_IDS
            ),
            context_packet_bridge=context_bridge,
            outline_director=OutlineDirectorAdapter(
                agent_factory.outline_director, agent_factory.audit_store
            ),
            # bridge 必须传：六个成员里「世界观」要守世界规则、「人物」要守角色
            # 认知边界，不传就等于要它们守一份看不见的约束（只收到 packet id）。
            # 蓝图是正文写手的执行依据，违规的蓝图会直接变成违规的正文。
            planning_crew=PlanningCrewAdapter(crew_llm_factory, bridge=context_bridge),
            pacing_controller=PacingControllerAdapter(
                agent_factory.pacing_controller, agent_factory.audit_store, context_bridge
            ),
            foreshadow_tracker=ForeshadowTrackerAdapter(
                agent_factory.foreshadow_tracker, agent_factory.audit_store, context_bridge
            ),
            character_keeper=ConstraintKeeperAdapter(
                agent_factory.character_keeper, agent_factory.audit_store, context_bridge
            ),
            worldbuilding_keeper=ConstraintKeeperAdapter(
                agent_factory.worldbuilding_keeper, agent_factory.audit_store, context_bridge
            ),
            cancellation=app.state.cancellation_registry,
            # 这几个适配器此前不收 audit_store，于是写正文、AI 味检测、修订、
            # 选区改写、续写、摘要六个 Agent 的运行全都不进 `agent_runs`——
            # 实测一次整章生成上游 23 次调用只记下 9 行。首页成本统计、估算器
            # 校准、降级建议读的都是那张表，少记就是让用户看到的花费系统性偏低。
            prose_writer=ProseWriterAdapter(
                agent_factory.prose_writer, context_bridge, agent_factory.audit_store
            ),
            # bridge 必须传：不传的话三个审校成员收到的是 `context_packet_id`
            # 那串 id 而不是包的内容，而它们的 backstory 写着「只依据注入的正文
            # 和 ContextPacket」——等于对模型说了假话，然后要它判 fact / redline
            # 这些必须有 Canon 才判得了的类别。详见适配器文档。
            editorial_reviewer=EditorialReviewCrewAdapter(
                crew_llm_factory, bridge=context_bridge
            ),
            continuity_checker=AgentCheckerAdapter(
                agent_factory.continuity_checker, agent_factory.audit_store, context_bridge
            ),
            redline_checker=AgentCheckerAdapter(
                agent_factory.redline_checker, agent_factory.audit_store, context_bridge
            ),
            ai_style_detector=AiStyleDetectorAdapter(
                agent_factory.ai_style_detector, agent_factory.audit_store
            ),
            draft_revisor=DraftRevisorAdapter(
                agent_factory.draft_revisor, agent_factory.audit_store
            ),
            fact_validation=fact_validation,
            # 选区 / 光标分支（规格 6）。
            #
            # selection_revisor 与 draft_revisor 都调 reviser Agent，但喂给它的
            # context 形状不同（整章按 findings 修，选区按用户要求改一段），
            # 所以是两个字段而不是共用一个。
            selection_revisor=SelectionRevisorAdapter(
                agent_factory.draft_revisor, agent_factory.audit_store
            ),
            prose_continuer=ProseContinuerAdapter(
                agent_factory.prose_continuer, agent_factory.audit_store
            ),
            summarizer=SummarizerAdapter(
                agent_factory.summarizer, agent_factory.audit_store
            ),
            selection_patch_writer=SelectionPatchWriterAdapter(
                RevisionPatchService(database)
            ),
            draft_writer=DraftWriterAdapter(StateManager(database)),
        )
        app.state.job_executor = ChapterWorkflowExecutor(
            db=database,
            job_store=app.state.job_store,
            job_event_bus=app.state.job_event_bus,
            cancellation=app.state.cancellation_registry,
            deps=workflow_deps,
        )

        # 章节与选区操作统一由领域服务校验、创建任务并提交执行。
        from database.repositories import ChapterRepository, JobRepository, ProjectRepository
        from services.chapter_operations_service import ChapterOperationsService

        app.state.chapter_operations_service = ChapterOperationsService(
            chapter_repo=ChapterRepository(database),
            project_repo=ProjectRepository(database),
            job_repo=JobRepository(database),
            job_store=app.state.job_store,
            executor=app.state.job_executor,
            generation_readiness_gate=resolver,
        )
        # Canon 确认提交与提交后闭环（规格第 16 章、18.4、26.6）。
        #
        # 这里不启动常驻 worker 线程：规格第 16 章要求每一项独立容错、
        # 可在 UI 后台任务面板手动重跑，因此执行由显式调用驱动
        # （`POST /api/postcommit-tasks/run` 批量触发，或逐项 retry），
        # 而不是一个吞掉异常的后台循环。这是明确的设计决定，理由见
        # docs/history/phase-9-report.md 的「postcommit 触发方式」一节。
        from database.postcommit_audit_store import PostcommitAuditStore
        from database.postcommit_store import PostcommitStore
        from services.commit_service import CommitService
        from services.postcommit_service import PostcommitService

        app.state.postcommit_store = PostcommitStore(database)
        app.state.postcommit_audit_store = PostcommitAuditStore(database)
        app.state.commit_service = CommitService(database)

        # 派生向量索引（规格 11.2、最高原则 14）。
        #
        # `app.state.embedding_provider` 与 `app.state.vector_index` 建在上面
        # `context_builder` 之前 —— 槽位 10（语义检索补充）要那个句柄。
        # 提前构造不付代价：LazyVectorIndex 第一次真要用时才拉起 Chroma。
        #
        # 下面把同一个句柄交给 PostcommitService。在此之前它用默认的
        # InMemoryVectorIndex，于是两件事同时成立：重启即失忆，而且用户在 UI 里
        # 绑定 embedding 之后什么都不会发生（界面显示已绑定，后端一个向量都不产生）。

        # 按知识库绑定 embedding 模型（迁移 022）。
        #
        # 与上面那个 LazyVectorIndex 并存而不是替换它：章节、设定资产、Lorebook
        # 的向量不属于任何知识库，仍然走全局槽位那一条路（PostcommitService 的
        # VectorIndexAdapter 端口签名里没有库这一维）。router 只服务知识库。
        #
        # 它自己也是懒的：不绑任何库时一个 Chroma 句柄都不建。
        from services.library_embedding import LibraryEmbeddingRouter

        app.state.library_embedding_router = LibraryEmbeddingRouter(
            database,
            chroma_dir=app.state.vector_index.chroma_dir,
            global_embedding=app.state.embedding_provider,
            secret_store=secret_store,
        )

        # 三个 Agent 接进提交后闭环的第 1、2 项（下面的第 9 项同理）。
        #
        # 这三项此前都只有接缝没有实现方：参数一直是 None（第 1 项是退回节选），
        # 于是它们在生产里**从未按规格跑过一次**，而库里的 agents 种子行
        # （迁移 003）自始就在。缺的只是实现与这几行装配。
        #
        # 第 1 项最要紧：`chapters.summary` 会被 ContextBuilder 第 9b 档渲染成
        # 「第 N 章（摘要）」喂给后续章节。原先写进去的是**正文前 500 字**，
        # 也就是说模型手上那份前情系统性地缺了每一章的后半段——写到几十章后
        # 表现为「设定莫名其妙变了」。
        #
        # 第 2 项的提取结果止于 memory_patches 表，是候选而非 Canon——落 Canon
        # 要用户在设定变更确认界面逐条勾（最高原则 12、13）。
        # 大纲导演接进闭环第 9 项（规格第 16 章第 9 项）。同样的病：
        # `OutlineDirectorService.propose_rolling_near_term_update` 早就写好了
        # 滚动窗口与受保护章节的全部判定，只是从没有人在提交后闭环里叫它，
        # 于是第 9 项也在生产里从未成功过。近纲改动仍走提案确认通路。
        from database.repositories import BibleRepository

        app.state.postcommit_service = PostcommitService(
            database,
            store=app.state.postcommit_store,
            audit_store=app.state.postcommit_audit_store,
            vector_index=app.state.vector_index,
            # `postcommit_audit_store` 记的是「第 N 项闭环任务跑没跑」，
            # `agent_factory.audit_store` 记的是「这次调模型花了多少」。
            # 两者不能互相替代：提交后闭环这两项各自都真调一次模型。
            summarizer=ChapterSummarizerAdapter(
                agent_factory.summarizer, agent_factory.audit_store
            ),
            memory_patch_extractor=MemoryPatchExtractorAdapter(
                agent_factory.memory_extractor, BibleRepository(database),
                agent_factory.audit_store,
            ),
            near_term_outline_updater=NearTermOutlineUpdaterAdapter(
                agent_factory.outline_director, database
            ),
        )
        from services.backup_service import BackupService
        app.state.backup_service = BackupService(database, paths.backups_dir)
        app.state.restore_lock = threading.RLock()
        logger.info("章节工作流执行器、操作服务与提交闭环服务已注入")

        try:
            yield
        finally:
            logger.info("sidecar 正在退出，关闭工作流与数据库")
            executor = getattr(app.state, "job_executor", None)
            shutdown = getattr(executor, "shutdown", None)
            if shutdown is not None:
                shutdown()
            event_bus = getattr(app.state, "job_event_bus", None)
            if event_bus is not None:
                event_bus.close()
            registry = getattr(app.state, "cancellation_registry", None)
            if registry is not None:
                registry.clear()
            # 释放向量索引句柄：Windows 上未关闭的 chroma.sqlite3 会让
            # 索引目录删不掉（重建索引与还原点恢复都要能删它）。
            index = getattr(app.state, "vector_index", None)
            if index is not None:
                index.close()
            # 按库绑定的那些 collection 句柄也要关（迁移 022）。
            # 漏掉它们的表现与漏掉上面那个一样：索引目录删不掉，
            # 而报错出现在「重建索引」而不是这里。
            router = getattr(app.state, "library_embedding_router", None)
            if router is not None:
                router.close()
            # 停掉 embedding 的后台事件循环线程。
            embedding = getattr(app.state, "embedding_provider", None)
            if embedding is not None:
                embedding.close()
            # 关闭前把 WAL 合并回主库，保证下次备份拿到的是完整文件。
            try:
                current_db = getattr(app.state, "db", database)
                current_db.checkpoint_wal()
            except Exception as exc:  # noqa: BLE001
                logger.warning("退出前合并 WAL 失败：%s", exc)
            current_db.close()

    app = FastAPI(
        title="Novel OS Desktop Sidecar",
        version=APP_VERSION,
        lifespan=lifespan,
        # 自用桌面应用，不需要对外的交互式文档端点。
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.post("/internal/shutdown", include_in_schema=False)
    def shutdown_sidecar(request: Request) -> dict[str, str]:
        """只允许持有启动令牌的 Tauri 父进程请求正常关闭。"""
        server = getattr(request.app.state, "uvicorn_server", None)
        if server is None:
            raise HTTPException(status_code=503, detail="sidecar 服务尚未就绪。")
        server.should_exit = True
        return {"status": "shutting_down"}

    # 令牌校验中间件必须最先注册，保证覆盖所有后续路由（规格 19.2）。
    app.add_middleware(LaunchTokenMiddleware, launch_token=launch_token)

    # CORS 必须在令牌中间件**之后**注册，这样它才是更外层。
    #
    # Starlette 的 add_middleware 是 `user_middleware.insert(0, ...)`，
    # build_middleware_stack 再 `for cls in reversed(middleware)` 逐层包裹。
    # 净效果：**最后注册的最外层**。这与「先注册的更外层」的直觉相反，
    # 改动此处顺序前请先看 starlette/applications.py:104 与 :81。
    #
    # 顺序为什么关键：令牌中间件对无令牌请求直接返回 401 短路，
    # 不会调用 call_next。只有 CORSMiddleware 在它外层，
    # 才能给这个 401 响应补上 Access-Control-Allow-Origin——否则浏览器
    # 会把 401 当成网络错误吞掉，前端读不到后端的中文错误信息，
    # 用户只能看到「后端连接失败」这种无从下手的提示。
    #
    # allow_credentials 保持默认 False：本项目用自定义头传令牌，不用 cookie。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(ALLOWED_ORIGINS),
        allow_methods=list(ALLOWED_METHODS),
        allow_headers=list(ALLOWED_HEADERS),
    )

    app.include_router(build_health_router(version=APP_VERSION, paths=paths))

    # 模型配置路由（规格 26.1 的 12 个接口）。Phase 2 起注册。
    from api.models_router import build_models_router

    app.include_router(build_models_router())

    # Lorebook 与 ContextPacket（规格 26.3、11.3）。Phase 4 起注册。
    #
    # 必须在 projects_router 之前注册：本路由有
    # `/api/chapters/{chapter_id}/context`，projects_router 有
    # `/api/chapters/{chapter_id}`。两者段数不同不会冲突，
    # 但 `/api/context-packets/{id}` 与 `/api/context-budget` 段数相同，
    # 前者带路径参数、后者是字面量——Starlette 按注册顺序匹配，
    # 同一路由内的声明顺序已保证字面量在前。
    from api.context_router import build_context_router

    app.include_router(build_context_router())

    # 项目、卷、章节与全文检索（规格 26.2）。Phase 3 起注册。
    #
    # 注册顺序有讲究：projects_router 里有 `/api/projects/{project_id}`，
    # bible_router 里有 `/api/projects/{project_id}/bible` 等更长的路径。
    # Starlette 按注册顺序逐个匹配，但两者路径段数不同，不会互相遮蔽。
    # 真正需要注意的是同段数路径的先后，本阶段没有这种冲突。
    from api.projects_router import build_projects_router

    app.include_router(build_projects_router())

    from api.project_archive_router import build_project_archive_router

    app.include_router(build_project_archive_router())

    # Story Bible 16 类资产与提案流程（规格 26.3）。Phase 3 起注册。
    from api.bible_router import build_bible_router

    app.include_router(build_bible_router())

    from api.craft_reference_router import build_craft_reference_router

    app.include_router(build_craft_reference_router())

    from api.style_profile_router import build_style_profile_router

    app.include_router(build_style_profile_router())

    from api.revision_patch_router import build_revision_patch_router

    app.include_router(build_revision_patch_router())
    # AI Studio    # AI Studio 对话（规格 26.4）。Phase 5 起注册。
    from api.chat_router import build_chat_router

    app.include_router(build_chat_router())

    # Prompt 文件版本管理（规格第 28 章），只读写 backend/prompts/。
    from api.prompts_router import build_prompts_router

    app.include_router(build_prompts_router())

    # 三级大纲与冷启动第 5、6 步（规格 26.3、13 章、29.1）。Phase 6 起注册。
    from api.outline_router import build_outline_router

    app.include_router(build_outline_router())

    # Jobs 生命周期、SSE 与崩溃恢复控制面（规格 26.5）。
    from api.jobs_router import build_jobs_router

    app.include_router(build_jobs_router())

    # 章节生成与选区操作（规格 26.5）。
    from api.chapters_router import build_chapters_router, build_selection_router

    app.include_router(build_chapters_router())
    app.include_router(build_selection_router())

    # Canon 变更确认与提交后闭环（规格 26.6 的 5 个接口）。Phase 9 起注册。
    #
    # 注册在 chapters_router 之后：本路由有
    # `/api/chapters/{chapter_id}/prepare-commit` 与 `/api/chapters/{id}/commit`，
    # chapters_router 有 `/api/chapters/{chapter_id}/generate` 等同段数路径。
    # 三者最后一段都是字面量且互不相同，Starlette 按注册顺序匹配也不会互相遮蔽。
    from api.commit_router import build_commit_router

    app.include_router(build_commit_router())

    # 右栏审校面板与控制台用量的只读聚合（规格 18.1 右栏与底部控制台）。
    #
    # 注册在最后：本路由的 `/api/chapters/{chapter_id}/findings`、`/review`、
    # `/ai-style` 与前面几个 chapters 路由同段数，但最后一段都是互不相同的
    # 字面量，不会互相遮蔽。放在末尾是为了让「面板聚合」与前面的领域路由
    # 在阅读顺序上分开。
    from api.inspector_router import build_inspector_router

    app.include_router(build_inspector_router())

    # 首页驾驶舱的只读聚合（规格 18.1 首屏）。
    # 单端点、无路径参数，与谁的注册顺序都不冲突。
    from api.dashboard_router import build_dashboard_router

    app.include_router(build_dashboard_router())

    # 数据统计：作者视角的只读聚合（规格 18.1）。
    # 与驾驶舱分工：驾驶舱是「现在该干什么」，这里是「到目前为止写了多少」。
    # 不含 token 与费用——那是模型中心的调用统计（navDestinations 边界 3）。
    from api.stats_router import build_stats_router

    app.include_router(build_stats_router())

    # 记忆系统：embedding 槽位与向量索引状态（规格 3.1、11.2）。
    # 自带 /api/memory 前缀，与其他路由无路径重叠。
    from api.memory_router import build_memory_router

    app.include_router(build_memory_router())

    # 知识库：导入外部资料并切分向量化（迁移 016）。
    #
    # 与记忆系统紧邻注册但**不是同一件事**：记忆系统管「用哪个 embedding 模型」，
    # 知识库管「导进来哪些资料」。也与设定（/api/bible）分开——
    # 外部资料不是小说本体数据，不走 Canon 确认（最高原则 17）。
    from api.knowledge_router import build_knowledge_router

    app.include_router(build_knowledge_router())

    # 批量导入设定文档：一份 markdown → 切块 → 逐块抽取 → 待确认提案。
    #
    # 与知识库（上面那条）分开注册也分开路径：知识库存的是**外部资料**，
    # 永远不成为 Canon；这条链路的产物是**本作设定的待确认提案**，
    # 走设定库的确认通路（最高原则 12、13、17）。两者混在一处会让
    # 「导进来的参考小说自动成了自己的设定」在路由层就有了可能。
    from api.setting_import_router import build_setting_import_router

    app.include_router(build_setting_import_router())

    # 导入旧稿：一份 txt / md 旧文 → 按章节标题切分 → 写成草稿章节。
    #
    # 与上面的设定导入是两条链路：那边调模型抽设定提案，这边不调任何模型，
    # 产物是卷章树里的草稿章节（不是 Canon，最高原则 13）。路径只挂在
    # `/api/projects/{id}/manuscript-imports` 下，比 projects_router 的
    # `/api/projects/{project_id}` 多段，不会互相遮蔽。
    from api.manuscript_import_router import build_manuscript_import_router

    app.include_router(build_manuscript_import_router())

    # AI 编辑部面板：31 个 Agent 的实时状态（规格第 7 章、18.1）。
    from api.editorial_router import build_editorial_router

    app.include_router(build_editorial_router())

    return app


def start_parent_watchdog(parent_pid: int, timeout_seconds: float = 5.0) -> None:
    """监视父进程（Tauri）。父进程消失后自行退出，避免僵尸进程。

    规格 19.2 要求「进程随主窗口退出而终止，不留僵尸进程」。
    Tauri 侧退出时会主动 kill sidecar，这个看门狗是第二道保险：
    覆盖 Tauri 自身被强杀、来不及清理子进程的情况。

    做法：轮询父进程是否存活。Windows 上用 OpenProcess 查询退出码，
    比 os.kill(pid, 0) 更可靠（后者在 Windows 上语义不一致）。
    """
    if parent_pid <= 0:
        return

    def _watch() -> None:
        while True:
            time.sleep(1.0)
            if not _process_alive(parent_pid):
                logger.warning("父进程 %s 已退出，sidecar 将在 %.1f 秒内终止", parent_pid, timeout_seconds)
                time.sleep(timeout_seconds)
                # 用 os._exit 而不是 sys.exit：这是守护线程，
                # sys.exit 只会结束当前线程，进程仍然挂着。
                os._exit(0)

    thread = threading.Thread(target=_watch, name="parent-watchdog", daemon=True)
    thread.start()


def _process_alive(pid: int) -> bool:
    """判断给定 pid 的进程是否存活。"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return False
        return True


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="novel-os-sidecar",
        description="Novel OS Desktop 的 Python 后端 sidecar",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=0,
        help="Tauri 父进程 PID。给定时启用看门狗，父进程退出后自动终止。",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="运行数据根目录。默认读环境变量 NOVEL_OS_DATA_DIR。",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        help="日志级别，默认 INFO。",
    )
    args = parser.parse_args()

    paths = RuntimePaths.resolve(args.data_dir)
    setup_logging(paths.logs_dir, level=args.log_level)

    # 文件顶部按环境变量猜过一次 CrewAI 落盘目录，此刻 --data-dir 才真正生效，
    # 对齐到实际数据根。CrewAI 的库路径是**构造存储对象时**才读这个变量的
    # （不是导入期），所以这里改仍然来得及：Crew 在节点里才 kickoff。
    if not CREWAI_STORAGE_DIR_IS_EXTERNAL:
        os.environ["CREWAI_STORAGE_DIR"] = _crewai_storage_dir(paths.data_dir)

    # 先把端口占住并进入 listen，socket 一直握在手里交给 uvicorn。
    # 这样从这一行起，连到这个端口的 connect() 就不会被拒。
    listener = bind_loopback_listener()
    port = listener.getsockname()[1]
    launch_token = generate_launch_token()

    logger.info("sidecar 监听 127.0.0.1:%s（令牌将通过 stdout 交给父进程）", port)

    start_parent_watchdog(args.parent_pid)

    # 建应用（含数据库迁移）。这一步可能慢，尤其首次启动要建库。
    app = create_app(launch_token=launch_token, paths=paths)

    # 与 Tauri 的握手：把端口与令牌用一行 JSON 写到 stdout。
    # 父进程按行读取，遇到 type == "novel-os-sidecar-ready" 即视为就绪。
    # 令牌只走 stdout 管道，不写文件、不进日志、不进命令行参数
    # （命令行参数在 Windows 上可被其他进程通过 WMI 读到）。
    #
    # 位置要紧：这一行必须在 listen 之后、且在 create_app() 之后。
    # 原先它在两者之前，于是「就绪」这个词名不副实——父进程读到它就去发
    # 健康检查，而 uvicorn 还没绑定端口，请求直接吃「连接被拒」。
    # 那段窗口里夹着数据库迁移，首次启动最长。
    #
    # 这个竞态一直被 test_pyinstaller_sidecar_isolated.py 的 `_wait_for_health`
    # 用 30 秒重试循环兜着，所以测试是绿的；而产品侧
    # （stores/sidecarStore.ts 的 checkHealth）只试一次。测试因为重试而通过、
    # 应用不重试所以会失败——这条注释留在这里，避免有人又把它挪回去。
    handshake = {
        "type": "novel-os-sidecar-ready",
        "version": APP_VERSION,
        "host": "127.0.0.1",
        "port": port,
        "token": launch_token,
        "pid": os.getpid(),
    }
    sys.stdout.write(json.dumps(handshake, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    config = uvicorn.Config(
        app,
        # 只监听回环地址（规格 19.2）。不要改成 0.0.0.0，
        # 那会把后端暴露到局域网。
        host="127.0.0.1",
        port=port,
        log_level=args.log_level.lower(),
        access_log=False,
        # 自用单实例，不需要多 worker。
        workers=1,
        # log_config=None：不让 uvicorn 配置日志，保留 setup_logging 建立的
        # 根 logger。
        #
        # uvicorn 默认会给自己的 logger 挂 StreamHandler 并设
        # propagate=False，输出只走 stderr。而打包态我们不挂 stderr handler
        # （见 utils/logging_setup.py 里的说明：父进程用管道接 stderr 又不读
        # 会把事件循环写死）。两者相加的后果是**未捕获异常的堆栈无处可去**，
        # 500 变成没有任何线索的黑盒 —— 实测踩过一次，只能靠二分猜。
        #
        # 交给根 logger 之后，uvicorn 的记录会落进滚动日志文件。
        log_config=None,
    )
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    # 把前面那个已在 listen 的 socket 交给 uvicorn，而不是让它自己再绑一次。
    # config 里仍留着 host/port：它们只用于日志与自省，实际监听走这个 socket。
    server.run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
