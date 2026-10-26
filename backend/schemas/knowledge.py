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
    #: 去空白字符数。导入资料的体积，不是章节字数——章节走规格 29.3，还要排除标点。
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
    """左栏分类与它下面的资料数。

    迁移 021 起分类升级为「命名知识库」（`KnowledgeLibraryView`），这个 DTO
    留着是因为 `category` 仍然是文档上的那一列，而且前端的既有筛选逻辑读它。
    新代码用 `KnowledgeLibraryView`：它多了名字、说明与检索开关。
    """

    model_config = _DTO

    category: str
    label: str
    document_count: int = 0


class KnowledgeDocumentContent(BaseModel):
    """按需读取单份资料的原文；概览与列表仍不携带全文。"""

    model_config = _DTO

    document_id: str
    project_id: str
    title: str
    text: str
    #: 链接导入保存在原文首行的出处；历史文件没有记录时为 None。
    source_url: str | None = None


class KnowledgeLibraryView(BaseModel):
    """一个命名知识库（迁移 021）。

    ## retrieval_enabled 管的是检索范围，不是权限

    关掉它，这个库里的资料就不出现在检索结果里；资料本身、切块、向量都还在，
    打开就恢复，不用重建索引。

    它**不是**「防止外部资料变成设定」的那道闸门 —— 那道闸门是
    `knowledge_documents` 与 `bible_assets` 是两张独立的表（最高原则 17，
    见迁移 016 文件头）。开关开着也不会让参考资料成为 Canon。
    """

    model_config = _DTO

    library_id: str
    project_id: str
    name: str
    description: str = ""
    #: 参与检索。关掉时这个库的内容检索不到，但数据与索引都保留。
    retrieval_enabled: bool = True
    document_count: int = 0
    #: 这个库里所有资料的切块总数，以及其中已建索引的。
    chunk_count: int = 0
    indexed_chunk_count: int = 0
    sort_order: int = 100
    #: 内置库（016 的五个 key）。内置库不能删，只能改名与关检索。
    is_builtin: bool = False
    #: 这个库单独绑的 embedding 模型配置（迁移 022）。None = 用全局槽位。
    embedding_model_config_id: str | None = None
    #: 上面那个配置的 wire ID 与展示名，供左栏直接显示，免得前端再查一次。
    #: 未绑定时都是 None —— 此时界面要显示的是「跟随全局」，不是空白。
    embedding_wire_model_id: str | None = None
    embedding_display_name: str | None = None
    #: 绑定当时记下的 wire ID 与配置现在的 wire ID 不一致。
    #:
    #: 触发条件是用户原地编辑了那个模型配置、把 wire ID 换成了另一个模型：
    #: 配置 id 没变、collection 没变，但里面的向量是上一个模型算的。
    #: 这一位为真时必须在 UI 上要求重建这个库的索引 —— 否则表现是
    #: 「检索突然全是不相关的结果」，而没有任何地方提示原因。
    embedding_stale: bool = False
    created_at: str = ""
    updated_at: str = ""


class KnowledgeLibraryCreateRequest(BaseModel):
    """新建知识库。

    `library_id` 不让前端指定：它是随机 id，由后端生成。用用户输入的名字当 id
    的话，改名就会断开这个库下所有文档的关联（文档表上那一列存的是 id）。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=500)
    retrieval_enabled: bool = True


class KnowledgeLibraryUpdateRequest(BaseModel):
    """改一个知识库。三个字段都可选，只改传进来的那些。

    用 None 表示「这一项不改」而不是「清空」：说明可以为空字符串，
    如果 None 也当清空，一次只改名字的请求会把说明抹掉。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    retrieval_enabled: bool | None = None


class KnowledgeLibraryEmbeddingRequest(BaseModel):
    """给一个知识库单独指定 embedding 模型（迁移 022）。

    `model_config_id` 为 None 表示「改回跟随全局 embedding 槽位」。这里 None
    是有明确含义的值，不是「这一项不改」—— 与 `KnowledgeLibraryUpdateRequest`
    的约定相反，所以单独开一个请求体而不是往那个里加字段。

    合在一起的话，「把这个库改回跟随全局」就没法表达了：传 None 会被当成
    「不改」，而那正是用户要做的事。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    model_config_id: str | None = Field(default=None, max_length=64)


class KnowledgeLibraryEmbeddingResult(BaseModel):
    """改绑 embedding 模型的结果。

    改绑必然要重建这个库的索引：新模型的向量空间与旧的不可比，而旧向量还在
    上一个 collection 里。所以这里如实回报「有多少块被标成待重建」，
    而不是假装改个绑定就完事了。
    """

    model_config = _DTO

    library: KnowledgeLibraryView
    #: 被标成待重建的切块数。改绑之后这些块要重新算向量。
    invalidated_chunks: int = 0
    #: 从旧 collection 里删掉的向量数。删不掉的不算（原则 14 允许那样降级）。
    removed_vectors: int = 0
    message: str = ""


class KnowledgeEmbeddingOption(BaseModel):
    """可以给知识库绑的 embedding 模型候选。

    只列用户已经配好的模型配置（`model_configs`），不含任何内置或推荐项——
    代码里不出现真实模型名（最高原则 15、16）。
    """

    model_config = _DTO

    model_config_id: str
    #: 发给上游的 wire ID。展示时也要给出来：用户配了两份显示名相同的配置时，
    #: 只看显示名分不出来选的是哪一个。
    wire_model_id: str
    display_name: str = ""
    provider_name: str = ""
    #: 这个配置当前是否可用（模型与 Provider 都 enabled）。不可用的也列出来，
    #: 但要标出来 —— 一个库正绑着它的时候，不列会让界面显示「跟随全局」，
    #: 而实际这个库的索引是坏的。
    usable: bool = True
    #: 用户在模型配置里自己声明的「这是个 embedding 模型」。
    #:
    #: 只做提示，不做过滤：按名字猜哪个是 embedding 模型正是一种硬编码
    #: （最高原则 15、16），而用户漏勾这一项时过滤掉会让他在下拉里找不到
    #: 刚配好的模型，且没有任何线索说明为什么。
    declares_embedding: bool = False
    #: 用户声明的维度。None = 没填。
    #:
    #: 给出来是为了让 UI 能提示「这两个库的维度不同，检索结果不可比」——
    #: 那件事在换库对比的时候会真的发生，而距离数值上看不出来。
    dimensions: int | None = None


class KnowledgeLibraryDeleteResult(BaseModel):
    """删除一个知识库的结果。"""

    model_config = _DTO

    library_id: str
    #: 移动到「外部资料」的资料数。删库不删资料 —— 见服务层文档。
    moved_documents: int = 0
    message: str = ""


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
    #: 命名知识库（迁移 021）。与 `categories` 一一对应，多了名字、说明与
    #: 检索开关。`categories` 留给既有前端逻辑，新代码读这个。
    libraries: list[KnowledgeLibraryView] = Field(default_factory=list)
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


class KnowledgeUrlImportRequest(BaseModel):
    """从一个网址导入资料的请求体。

    ## 为什么这里不做地址格式的正则校验

    Pydantic 的 `HttpUrl` 会先替我们拒掉一批地址，但它拒绝的理由是英文的
    校验错误（422），而用户看到的会是「输入格式不对」这种没法照着改的提示。
    真正的判断在 `web_fetcher._require_public_url` 里做，它能说出
    「这个地址指向本机」「这个协议不允许」这类可以照着改的话（规格 23.1）。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    #: 要导入的网址。上限给得宽松：带一长串查询参数的文章地址很常见。
    url: str = Field(min_length=1, max_length=2_000)
    #: 归到哪个库（存的是 `knowledge_documents.category`，即 library_id）。
    category: str = Field(
        default="external", max_length=60,
        description="目标资料库的 library_id，须从本作品资料库列表或创建结果读取。"
        "指定自建资料库时必须传其真实 ID；external 仅表示默认外部资料库。",
    )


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
    #: 知识库命中的来源定位，项目派生条目允许为空。
    document_id: str | None = None
    title: str | None = None
    library_name: str | None = None
    chunk_seq: int | None = None
    source_url: str | None = None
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
    #: 这次检索实际覆盖了哪些库（library_id）。空列表 = 没有任何库参与检索。
    #:
    #: 要如实回报，不能省：用户看到「命中 0 条」时，第一件要排除的事是
    #: 「是不是我把库的检索开关关了」。不给范围的话这件事看不出来。
    searched_library_ids: list[str] = Field(default_factory=list)
    #: 被开关排除在外的库名。有内容时前端要显示出来。
    excluded_library_names: list[str] = Field(default_factory=list)
    #: 面向用户的一句中文，区分「没开」「没命中」「命中 N 条」「范围被开关缩小了」。
    message: str = ""


class KnowledgeSearchRequest(BaseModel):
    """检索测试的请求体。

    `limit` 给上界是为了防止一次拉回整个索引：这个接口的用途是「验证链路通了」，
    不是分页浏览。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=2_000)
    limit: int = Field(default=5, ge=1, le=20)
    #: 只在这几个库里检索。None = 用各库自己的检索开关（默认范围）。
    #:
    #: 显式传值时**不看开关**：那是用户在这一次检索里明确说了要哪几个库，
    #: 而开关是「默认范围」的表达。两者冲突时以显式请求为准，否则界面上的
    #: 「只在这个库里搜」会在库的开关关着时静默返回空。
    library_ids: list[str] | None = Field(default=None, max_length=50)
    #: 也检索本项目自己的章节与设定（非知识库来源）。
    #:
    #: 默认 False：这个端点是知识库那一页的「检索测试」，混进章节命中会让
    #: 「我的资料到底有没有进索引」这个问题答不出来。
    include_project_content: bool = False
