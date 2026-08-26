"""知识库契约（顶栏「知识库」）。

规格依据：25.2（上传落盘在 D 盘运行数据目录）、23.1（错误说明发生了什么与
怎么做）、最高原则 14（向量库是可重建索引）、17（自然语言设定输入不能自动
污染小说记忆）。

## 知识库不是设定

这一层的每个 DTO 都只描述**外部资料**：用户导进来的参考小说、别人的设定集、
自己以前写的章节、文风样本。它们是检索材料，不是小说本体数据。

区别落在写入闸门上：设定的改动要走 Canon 确认（原则 11、12、13），
而外部资料**永远不会**成为 Canon——它只被检索到、被引用，不进
`bible_assets`。所以这里没有任何 `status: canon/plan/candidate` 字段，
也没有「确认为设定」这类动作。想把资料里的一条设定变成本作的设定，
仍然要走既有的设定确认通路，由用户逐条决定。

## 三个状态字段各自独立，不能合成一个

- `parse_status`：文件能不能读出文本。
- `index_status`（在块上）：这一块有没有进向量库。
- 语义检索整体可不可用：那是记忆系统页的事（embedding 槽位绑没绑）。

合成一个「就绪/未就绪」会让三种完全不同的下一步动作糊在一起：
解析失败要换文件，索引失败要看 embedding 配置，槽位未绑要去绑模型。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_DTO = ConfigDict(protected_namespaces=())


class KnowledgeChunkView(BaseModel):
    """一个切块的状态。不带文本——列表接口不返回正文（规格 19.3）。"""

    model_config = _DTO

    chunk_id: str
    seq: int
    char_count: int
    #: 切分时按字符保守估算的 token 数，不是上游返回的真实值。
    estimated_tokens: int
    #: pending / indexed / failed。
    index_status: str
    #: 向量化失败的中文原因。上游 413（单条超限）能从这里读出来。
    index_error: str | None = None


class KnowledgeDocumentView(BaseModel):
    """一份已导入的资料。"""

    model_config = _DTO

    document_id: str
    project_id: str
    category: str
    title: str
    #: 小写扩展名，不带点。
    source_format: str
    byte_size: int
    #: 去空白字符数，与章节字数同一口径。
    char_count: int
    parse_status: str
    parse_error: str | None = None
    #: 切块总数。0 且已解析成功，说明还没切分。
    chunk_count: int = 0
    indexed_chunk_count: int = 0
    failed_chunk_count: int = 0
    created_at: str
    updated_at: str


class KnowledgeCategoryCount(BaseModel):
    """左栏分类与它下面的资料数。"""

    model_config = _DTO

    category: str
    label: str
    document_count: int = 0


class KnowledgeOverview(BaseModel):
    """知识库一页所需的全部状态。

    ## 为什么把 embedding 与向量库状态也放进来

    设计稿的页脚是三个状态灯。前两个（embedding 模型、向量库）在这里如实给出，
    因为「资料导进来了但检索用不了」是这一页最需要回答的问题——而原因不在
    这一页，在记忆系统页。不给状态的话用户只会看到「已导入」然后检索不到。

    第三个灯设计稿写的是「RAG：Dify ● 在线」。**本项目没有 Dify**，
    检索是自己的 Chroma 加 SQLite（最高原则 14）。所以不造这个字段——
    显示一个不存在的组件在线，是最直接的一种假信息。
    """

    model_config = _DTO

    project_id: str
    documents: list[KnowledgeDocumentView] = Field(default_factory=list)
    categories: list[KnowledgeCategoryCount] = Field(default_factory=list)
    #: 已绑定的 embedding 模型 wire ID。未绑定时为 None。
    embedding_wire_model_id: str | None = None
    #: 语义检索当前是否真的可用。绑定成功不等于在工作。
    semantic_search_enabled: bool = False
    #: 不可用时说明是哪一项不成立。可用时为 None。
    degraded_reason: str | None = None
    #: 切分时用的输入上限，以及它是不是兜底默认值。
    max_input_tokens: int | None = None
    max_input_tokens_is_default: bool = False
    #: 面向用户的一句中文。空态要区分「还没导入」与「导入了但没索引」。
    message: str = ""


class KnowledgeImportResult(BaseModel):
    """一次导入的结果。"""

    model_config = _DTO

    document: KnowledgeDocumentView
    #: 切了多少块。
    chunk_count: int = 0
    #: 解析阶段做了什么处理（去 BOM、统一 CRLF、按 GB18030 解码）。
    #: 要说出来：猜错编码的结果是一堆乱码被安静地建进索引。
    notes: list[str] = Field(default_factory=list)
    #: 这次导入之后下一步该做什么。
    message: str = ""


class KnowledgeDeleteResult(BaseModel):
    """删除一份资料的结果。"""

    model_config = _DTO

    document_id: str
    #: 连带删掉的切块数。
    removed_chunks: int = 0
    #: 原始文件删掉了没有。文件已被用户挪走时为 False，且不算失败。
    removed_file: bool = False
    message: str = ""


class KnowledgeSearchHit(BaseModel):
    """检索测试命中的一条。

    ## 为什么给 distance 也给 relevance

    Chroma 返回的是**距离**，越小越近；界面上要显示的是「相关度」，越大越像。
    两者互为倒数关系，但换算方式取决于用的哪种距离度量——所以换算在后端做一次，
    不让前端各算一遍：前端算出来的百分比和后端排序依据不一致时，
    会出现「相关度低的排在前面」这种看起来像 bug 的现象。

    `distance` 原样带上，供排查用：相关度是加工后的数，距离是原始事实。
    """

    model_config = _DTO

    #: 命中的派生条目类型（chapter_summary / knowledge_chunk 等）。
    source_type: str
    source_id: str
    #: 命中的文本。列表接口不返回正文（规格 19.3），但检索测试必须给片段——
    #: 不给片段用户没法判断这条命中是否合理，那这个测试就白做了。
    snippet: str
    #: 原始距离，越小越近。
    distance: float
    #: 0–1 的相关度，越大越像。由 distance 换算，换算式见类文档。
    relevance: float


class KnowledgeSearchResult(BaseModel):
    """检索测试的结果。

    ## 空结果与不可用必须分开

    `available=False` 是「语义检索没开」，`available=True` 且 `hits` 为空是
    「检索跑了但没命中」。两者的下一步完全不同：前者去绑 embedding 模型，
    后者换个查询词或者先导入资料。合成一句「没有结果」会让用户在错误的方向
    上排查很久。
    """

    model_config = _DTO

    project_id: str
    query: str
    #: 语义检索当前是否可用。不可用时 hits 必然为空。
    available: bool = False
    #: 不可用的原因。可用时为 None。
    unavailable_reason: str | None = None
    hits: list[KnowledgeSearchHit] = Field(default_factory=list)
    #: 面向用户的一句中文，区分「没开」「没命中」「命中 N 条」。
    message: str = ""


class KnowledgeSearchRequest(BaseModel):
    """检索测试的请求体。

    `limit` 给上界是为了防止一次拉回整个索引：这个接口的用途是「验证链路通了」，
    不是分页浏览。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=2_000)
    limit: int = Field(default=5, ge=1, le=20)
