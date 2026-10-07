"""应用运行时的显式装配：启动、还原及回滚共用同一套依赖构造。"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from database.connection import Database
from database.job_store import JobStore
from services.job_event_bus import JobEventBus
from services.job_execution import CancellationRegistry
from services.secret_store import SecretStore
from utils.paths import RuntimePaths

logger = logging.getLogger("novel_os.runtime")


def close_runtime_services(services: Mapping[str, Any]) -> None:
    """先收敛工作流，再释放事件、索引及后台循环；数据库由生命周期管理。"""
    failures = []
    for name, method in (
        ("job_executor", "shutdown"),
        ("job_event_bus", "close"),
        ("cancellation_registry", "clear"),
        ("library_embedding_router", "close"),
        ("vector_index", "close"),
        ("embedding_provider", "close"),
    ):
        service = services.get(name)
        if service is None:
            continue
        try:
            getattr(service, method)()
        except Exception as error:
            failures.append(error)
            logger.exception("关闭运行时服务 %s 失败", name)
    if failures:
        raise RuntimeError("运行时服务未能完整关闭，不能继续切换数据库。") from failures[0]


def build_runtime_services(
    database: Database, paths: RuntimePaths, secret_store: SecretStore,
) -> dict[str, Any]:
    """在独立容器里构建完整服务，成功前不修改活动应用状态。"""
    runtime = SimpleNamespace(db=database, secret_store=secret_store)
    try:
        _assemble_runtime(runtime, database, paths, secret_store)
    except Exception:
        try:
            close_runtime_services(vars(runtime))
        except Exception:
            logger.exception("清理未完成的运行时装配失败")
        raise
    return vars(runtime)


def _assemble_runtime(runtime, database, paths, secret_store) -> None:
    runtime.job_event_bus = JobEventBus()
    runtime.cancellation_registry = CancellationRegistry()
    runtime.job_store = JobStore(
        database, event_publisher=runtime.job_event_bus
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

    # 新旧工作流共用这次装配的模型配置；还原时重新创建全部工厂。
    resolver = ModelResolver(database)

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

    runtime.embedding_provider = ResolvedEmbedding(
        database, resolver=resolver, secret_store=secret_store
    )
    runtime.vector_index = LazyVectorIndex(
        indexes_dir=paths.indexes_dir,
        embedding=runtime.embedding_provider,
    )

    # 只有这一处 ContextBuilder 拿到索引句柄。
    #
    # 另外四处（chat_router、outline_router、adapters、chat_service）只有
    # db，于是槽位 10 在那些路径上保持不可用 —— 这是刻意的：对话那条路
    # 本来就不该注入小说记忆（最高原则 17），其余几处少一类可选补充
    # 不影响正确性（规格 11.2 末句：语义检索只是补充）。
    context_builder = ContextBuilder(
        database, vector_index=runtime.vector_index
    )
    context_bridge = ContextPacketBridgeAdapter(context_builder)

    from database.repositories import FactRepository
    from schemas.workflow_policy import LEGACY_GENERATION_AGENT_IDS
    from services.fact_validation_service import FactValidationService
    fact_validation = FactValidationService(FactRepository(database))
    from workflows.compact_adapters import CompactPlanningAdapter, ComprehensiveReviewAdapter

    workflow_deps = WorkflowDependencies(
        compact_planner=CompactPlanningAdapter(
            agent_factory.compact_planner, agent_factory.audit_store, context_bridge
        ),
        comprehensive_reviewer=ComprehensiveReviewAdapter(
            agent_factory.comprehensive_reviewer, agent_factory.audit_store, context_bridge
        ),
        # 新图按每次操作传入消费者；旧图恢复仍需照顾原来所有角色的上下文窗口。
        context_builder=ContextBuilderAdapter(
            context_builder, budget_agent_ids=LEGACY_GENERATION_AGENT_IDS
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
        cancellation=runtime.cancellation_registry,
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
        fact_validation_factory=lambda: FactValidationService(FactRepository(database)),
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
    runtime.job_executor = ChapterWorkflowExecutor(
        db=database,
        job_store=runtime.job_store,
        job_event_bus=runtime.job_event_bus,
        cancellation=runtime.cancellation_registry,
        deps=workflow_deps,
    )

    # 章节与选区操作统一由领域服务校验、创建任务并提交执行。
    from database.repositories import ChapterRepository, JobRepository, ProjectRepository
    from services.chapter_operations_service import ChapterOperationsService

    runtime.chapter_operations_service = ChapterOperationsService(
        chapter_repo=ChapterRepository(database),
        project_repo=ProjectRepository(database),
        job_repo=JobRepository(database),
        job_store=runtime.job_store,
        executor=runtime.job_executor,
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

    runtime.postcommit_store = PostcommitStore(database)
    runtime.postcommit_audit_store = PostcommitAuditStore(database)
    runtime.commit_service = CommitService(database)

    # 派生向量索引（规格 11.2、最高原则 14）。
    #
    # `runtime.embedding_provider` 与 `runtime.vector_index` 建在上面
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

    runtime.library_embedding_router = LibraryEmbeddingRouter(
        database,
        chroma_dir=runtime.vector_index.chroma_dir,
        global_embedding=runtime.embedding_provider,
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

    runtime.postcommit_service = PostcommitService(
        database,
        store=runtime.postcommit_store,
        audit_store=runtime.postcommit_audit_store,
        vector_index=runtime.vector_index,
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
    runtime.backup_service = BackupService(database, paths.backups_dir)
