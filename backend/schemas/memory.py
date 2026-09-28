"""记忆系统契约（模型中心的「记忆系统」页）。

规格依据：3.1（embedding 是可选槽位）、11.2（语义检索是补充）、
最高原则 14（向量库只是可删除可重建的索引，不是事实源）、23.1（空态要说明原因）。

## 为什么这一页要单独存在

embedding 与聊天模型是两类东西：聊天模型按 Agent 分派、看上下文窗口与
结构化输出能力；embedding 只看维度与最大输入长度，且换了它整个向量库都得重建。
混在同一张模型列表里，用户会把 embedding 绑到 `creative_longform` 槽位上去。

## 为什么要如实报告「语义检索是否真的在工作」

绑定成功不等于在工作。这一页的 `semantic_search_enabled` 是**实际能力**判定：
槽位绑了模型、向量索引已落盘、且维度与库里一致，三者同时成立才为真。
只要有一项不成立就给 `degraded_reason` 说明是哪一项——界面显示「已绑定」
而后端什么都没做，是交付纪律明令禁止的静默失败。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_DTO = ConfigDict(protected_namespaces=())


class EmbeddingModelView(BaseModel):
    """当前绑定的 embedding 模型。未绑定时整个对象为 None。"""

    model_config = _DTO

    model_config_id: str
    #: 发给上游的 wire model ID。
    wire_model_id: str
    display_name: str | None = None
    provider_id: str
    provider_display_name: str
    provider_type: str
    #: 用户在模型配置里填的向量维度。没填时为 None——维度一致性就无法校验，
    #: 这时 `dimension_note` 会说明这一点。
    embedding_dimensions: int | None = None
    #: 模型配置里声明的最大输入长度（复用 context_window 字段）。
    max_input_tokens: int | None = None
    price_input_per_1m: float | None = None
    #: 该模型配置是否勾了「支持 embedding」。没勾却绑到这个槽位是配置错误。
    supports_embedding: bool = True


class VectorIndexStatus(BaseModel):
    """向量索引的落盘状态。

    `is_source_of_truth` 恒为 False 且写在响应里：向量库是可删除、可重建的
    派生索引（最高原则 14）。这件事不该依赖前端记得加说明。
    """

    model_config = _DTO

    #: 恒为 False。
    is_source_of_truth: bool = False
    #: 索引是否已经落盘并可打开。
    available: bool = False
    backend: str = "chroma"
    #: 索引目录。数据不出本机，所以这是本地路径（规格 25.2）。
    directory: str | None = None
    #: 已索引的条目数。索引不可用时为 None，而不是 0——
    #: 「索引里没有条目」和「读不到索引」是两回事。
    entry_count: int | None = None
    #: 索引里记录的向量维度。与当前模型维度不一致时必须重建。
    indexed_dimensions: int | None = None
    #: 待消费的 vector_outbox 条目数。大于 0 说明有内容还没进索引。
    pending_outbox_count: int = 0
    #: 消费失败的 outbox 条目数。
    failed_outbox_count: int = 0
    message: str = ""


class KnowledgeCategory(BaseModel):
    """知识库的一类条目计数。"""

    model_config = _DTO

    key: str
    label: str
    count: int = 0


class ProjectMemoryStatus(BaseModel):
    """当前作品的记忆来源与索引队列，避免把全工作台计数当成本书状态。"""

    model_config = _DTO
    project_id: str
    project_title: str
    indexed_count: int | None = None
    pending_count: int = 0
    failed_count: int = 0
    knowledge: list[KnowledgeCategory] = Field(default_factory=list)


class MemorySystemStatus(BaseModel):
    """记忆系统一页所需的全部状态。"""

    model_config = _DTO

    #: embedding 槽位是否绑了模型。
    slot_bound: bool = False
    embedding_model: EmbeddingModelView | None = None
    vector_index: VectorIndexStatus
    #: 语义检索是否**真的在工作**。见模块文档。
    semantic_search_enabled: bool = False
    #: 未启用或降级的原因。启用时为 None。
    degraded_reason: str | None = None
    #: 维度校验说明。维度没填或不一致时给出。
    dimension_note: str | None = None
    #: 换模型后是否需要重建索引。
    rebuild_required: bool = False
    #: 知识库分类计数。这些数来自 SQLite（事实源），不是向量库。
    knowledge: list[KnowledgeCategory] = Field(default_factory=list)
    #: 可选为 embedding 用的模型配置。UI 的下拉框用它，而不是全部模型——
    #: 把聊天模型混进来会让用户绑错。
    available_models: list[EmbeddingModelView] = Field(default_factory=list)
    project: ProjectMemoryStatus | None = None
    message: str


class EmbeddingBindRequest(BaseModel):
    """绑定 / 解绑 embedding 槽位。

    `model_config_id` 为 None 表示解绑。解绑不删索引：索引是可重建的派生数据，
    但删除它是一个独立的显式动作（规格 30.5 风险操作需确认）。
    """

    model_config = _DTO

    model_config_id: str | None = None


class IndexRebuildResult(BaseModel):
    """项目级向量索引重建结果（`POST /api/memory/projects/{id}/rebuild`）。

    `queued` 与 `indexed` 分开报，因为两者不一定相等：入队会做去重，
    而消费可能有单条失败。只报一个数字会让「排了 5 条、成了 3 条」
    显示成「成功 5」。
    """

    model_config = _DTO

    project_id: str
    #: 本次排进队列的来源条数（已去重）。
    queued: int
    #: 实际写进索引的条数。
    indexed: int = 0
    #: 失败条数。失败原因记在 vector_outbox，可重试。
    failed: int = 0
    message: str


class EmbeddingTestResult(BaseModel):
    """embedding 连通性测试结果。

    规格 25.1.1 第 4 条：不能只探测主机可达，必须真发一次最小请求并断言
    响应有内容。所以这里必须给出实际拿到的向量维度。
    """

    model_config = _DTO

    success: bool
    model_config_id: str | None = None
    wire_model_id: str | None = None
    #: 实测拿到的向量维度。失败时为 None。
    actual_dimensions: int | None = None
    #: 用户在配置里填的维度。与实测不一致时要提示改配置。
    configured_dimensions: int | None = None
    dimensions_match: bool | None = None
    latency_ms: int | None = None
    request_url: str | None = None
    error_type: str | None = None
    message: str
    tested_at: str
