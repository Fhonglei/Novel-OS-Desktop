"""知识库端点（顶栏「知识库」）。

规格依据：25.2（上传落盘）、23.1（中文错误）、19.3（列表不返回正文）。

## 为什么导入是 multipart 而不是 JSON

前端拿到的是一个 `File` 对象。走 JSON 就得先 base64，请求体涨三分之一，
而且大文件要先整份读进浏览器内存。`UploadFile` 是流式的。

代价是多一个依赖：`python-multipart`。它在 fastapi 与 starlette 里都只是
**可选 extra**，干净装一遍 requirements.txt 不保证有它，所以已在
requirements.txt 里显式精确锁定（缺了它这个端点在运行期才报错，不是启动期）。

## 为什么导入是同步端点

它要落盘、解析、切分、索引，全程用户在等。做成后台任务的话要再加一套任务
状态轮询，而这条链上唯一可能慢的是索引——那部分失败已经逐块记在
`knowledge_chunks.index_status` 上，可以单独重试。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from schemas.knowledge import (
    KnowledgeChunkView,
    KnowledgeDeleteResult,
    KnowledgeDocumentContent,
    KnowledgeEmbeddingOption,
    KnowledgeImportResult,
    KnowledgeLibraryCreateRequest,
    KnowledgeLibraryDeleteResult,
    KnowledgeLibraryEmbeddingRequest,
    KnowledgeLibraryEmbeddingResult,
    KnowledgeLibraryUpdateRequest,
    KnowledgeLibraryView,
    KnowledgeOverview,
    KnowledgeSearchRequest,
    KnowledgeSearchResult,
    KnowledgeUrlImportRequest,
)
from services.knowledge_chunker import MAX_FILE_BYTES
from services.knowledge_service import KnowledgeError, KnowledgeService


def _db(request: Request):
    # 属性名是 `db`，不是 `database`（main.py:207）。写错的话每个端点都返回
    # 503「数据库尚未初始化」——而数据库其实是好的，只是取的键不存在。
    database = getattr(request.app.state, "db", None)
    if database is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "database_not_ready", "message": "数据库尚未初始化，请稍后重试。"},
        )
    return database


def _service(request: Request) -> KnowledgeService:
    paths = getattr(request.app.state, "runtime_paths", None)
    if paths is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "paths_not_ready", "message": "运行目录尚未初始化，请稍后重试。"},
        )
    # 复用 main.py 已经注入的那两个：LazyVectorIndex 与用户绑定的 embedding。
    # 自己 new 一个会绕开懒加载，让未绑定 embedding 的用户也付 Chroma 的
    # 导入代价（几百毫秒）。
    return KnowledgeService(
        _db(request),
        knowledge_dir=paths.knowledge_dir,
        vector_index=getattr(request.app.state, "vector_index", None),
        embedding=getattr(request.app.state, "embedding_provider", None),
        # 按库绑定 embedding 的路由（迁移 022）。同样复用 app.state 上那一个：
        # 它缓存着每个 collection 的 Chroma 句柄，每个请求 new 一个会让句柄数
        # 随请求数增长，而 Windows 上没释放的 sqlite 句柄会让「重建索引」
        # 删目录时吃 WinError 32。
        embedding_router=getattr(request.app.state, "library_embedding_router", None),
    )


def _http_transport(request: Request):
    """HTTP 传输层。生产返回 None（走真实网络），测试挂 `httpx.MockTransport`。

    与 `models_router._http_transport` 同一个键。取网页的测试必须全程离线：
    依赖真实站点的测试会在对方改版或者本机断网时变红，而那与我们的代码无关。
    """
    return getattr(request.app.state, "http_transport", None)


def _bad_request(message: str, error: str = "invalid_request") -> HTTPException:
    """400。面向用户的错误信息必须是中文（规格 23.1）。"""
    return HTTPException(status_code=400, detail={"error": error, "message": message})


def build_knowledge_router() -> APIRouter:
    router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

    @router.get("/{project_id}", response_model=KnowledgeOverview)
    def overview(request: Request, project_id: str) -> KnowledgeOverview:
        """知识库一页的全部状态。

        空库不是错误：返回空列表加一句说明「还没导入任何资料」，
        并说清导入的资料只作检索用、不会自动成为设定（最高原则 17）。
        """
        return _service(request).overview(project_id)

    @router.post("/{project_id}/documents", response_model=KnowledgeImportResult, status_code=201)
    async def import_document(
        request: Request,
        project_id: str,
        file: UploadFile = File(...),
        category: str = Form(
            "external",
            description="目标资料库的 library_id，须从本作品资料库列表或创建结果读取。"
            "指定自建资料库时必须传其真实 ID；external 仅表示默认外部资料库。",
        ),
    ) -> KnowledgeImportResult:
        """导入一份资料。

        体积上限在读之前先看 `content-length`，但那个头可以被伪造或缺失，
        所以真正的判定在读完之后按实际字节数做（`parse_text_file` 里）。
        这里只是尽早拒掉明显过大的请求，省一次完整读取。
        """
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_FILE_BYTES * 2:
            raise _bad_request(
                f"请求体超过 {MAX_FILE_BYTES // 1024 // 1024} MB 的单份上限，已拒绝读取。"
                "请拆成多份再导入。"
            )

        raw = await file.read()
        try:
            return _service(request).import_document(
                project_id=project_id,
                filename=file.filename or "未命名文件",
                raw=raw,
                category=category,
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.post(
        "/{project_id}/documents/from-url",
        response_model=KnowledgeImportResult,
        status_code=201,
    )
    async def import_from_url(
        request: Request, project_id: str, payload: KnowledgeUrlImportRequest
    ) -> KnowledgeImportResult:
        """从一个网址导入资料。

        ## 这是本程序唯一一处「访问用户临时给出的地址」

        其余出网请求打的都是设置里配好的 Provider。所以这条路径上的地址按
        不可信输入对待：协议、回环、内网、重定向每一跳都在
        `web_fetcher` 里校验过（那个模块的头部记了完整理由与残留风险）。

        失败一律 400 加中文说明，不让它变成 500 —— 取网页失败的原因几乎都是
        用户能自己处理的（地址打错、需要登录、站点是脚本渲染的）。
        """
        try:
            return await _service(request).import_from_url(
                project_id=project_id,
                url=payload.url,
                category=payload.category,
                transport=_http_transport(request),
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.post("/{project_id}/search", response_model=KnowledgeSearchResult)
    def search(
        request: Request, project_id: str, payload: KnowledgeSearchRequest
    ) -> KnowledgeSearchResult:
        """检索测试：拿一句查询词真发一次语义检索。

        ## 为什么是 POST

        查询词是用户输入的自由文本，可能很长、含换行与特殊字符。放进 query
        参数要 URL 编码，长查询会撞上 URL 长度限制，而且会被记进访问日志——
        查询词属于创作内容，不该进日志。

        ## 未绑定 embedding 不是错误

        返回 200 加 `available=False` 与原因，与连接测试同一套呈现方式：
        前端要展示原因并保留其他检索通路（标签命中、全文），而不是拿到一个 5xx
        然后把整页显示成坏了。
        """
        return _service(request).search(
            project_id,
            payload.query,
            limit=payload.limit,
            library_ids=payload.library_ids,
            include_project_content=payload.include_project_content,
        )

    @router.get("/{project_id}/documents/{document_id}/content", response_model=KnowledgeDocumentContent)
    def document_content(request: Request, project_id: str, document_id: str) -> KnowledgeDocumentContent:
        """单份原文按需加载，按作品校验，避免列表带回所有正文。"""
        try:
            return _service(request).document_content(project_id, document_id)
        except KnowledgeError as exc:
            raise HTTPException(status_code=404, detail={"error": "document_not_found", "message": str(exc)}) from exc

    # ---------- 命名知识库（迁移 021） ----------
    #
    # 路由放在 `/{project_id}/libraries` 而不是 `/libraries/{library_id}`：
    # library_id 只在项目内唯一（复合主键，见迁移 021），单独拿它定位不到一行。

    @router.get("/{project_id}/libraries", response_model=list[KnowledgeLibraryView])
    def list_libraries(request: Request, project_id: str) -> list[KnowledgeLibraryView]:
        """这个项目的知识库清单。内置库在这里被懒补出来，所以首次调用会写库。"""
        try:
            return _service(request).list_libraries(project_id)
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.post(
        "/{project_id}/libraries", response_model=KnowledgeLibraryView, status_code=201
    )
    def create_library(
        request: Request, project_id: str, payload: KnowledgeLibraryCreateRequest
    ) -> KnowledgeLibraryView:
        """新建一个知识库。重名返回 400 加中文说明。"""
        try:
            return _service(request).create_library(
                project_id=project_id,
                name=payload.name,
                description=payload.description,
                retrieval_enabled=payload.retrieval_enabled,
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.patch(
        "/{project_id}/libraries/{library_id}", response_model=KnowledgeLibraryView
    )
    def update_library(
        request: Request,
        project_id: str,
        library_id: str,
        payload: KnowledgeLibraryUpdateRequest,
    ) -> KnowledgeLibraryView:
        """改名、改说明、开关检索。只改传进来的字段。

        PATCH 而不是 PUT：三个字段里任意一个单独改都是常见动作（左栏点一下开关
        就是只改 retrieval_enabled），PUT 要求前端每次回传全部字段，
        而它手上那份可能已经过期，于是一次开关会顺带把别人刚改的名字覆盖回去。
        """
        try:
            return _service(request).update_library(
                project_id=project_id,
                library_id=library_id,
                name=payload.name,
                description=payload.description,
                retrieval_enabled=payload.retrieval_enabled,
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.delete(
        "/{project_id}/libraries/{library_id}", response_model=KnowledgeLibraryDeleteResult
    )
    def delete_library(
        request: Request, project_id: str, library_id: str
    ) -> KnowledgeLibraryDeleteResult:
        """删掉一个知识库。里面的资料迁到「外部资料」，不删（见服务层文档）。"""
        try:
            return _service(request).delete_library(
                project_id=project_id, library_id=library_id
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    # ---------- 按库绑定 embedding 模型（迁移 022） ----------

    @router.get(
        "/{project_id}/embedding-options",
        response_model=list[KnowledgeEmbeddingOption],
    )
    def list_embedding_options(
        request: Request, project_id: str
    ) -> list[KnowledgeEmbeddingOption]:
        """能给知识库绑的模型配置。

        带 `project_id` 只为了与这一组路由的前缀一致 —— 模型配置本身是全局的，
        不按项目隔离。放一个不用的路径参数比另开一条 `/api/knowledge/
        embedding-options` 好：后者会与 `/{project_id}` 这条路由撞上，
        FastAPI 会把 `embedding-options` 当成一个 project_id。
        """
        return _service(request).list_embedding_options()

    @router.put(
        "/{project_id}/libraries/{library_id}/embedding",
        response_model=KnowledgeLibraryEmbeddingResult,
    )
    def set_library_embedding(
        request: Request,
        project_id: str,
        library_id: str,
        payload: KnowledgeLibraryEmbeddingRequest,
    ) -> KnowledgeLibraryEmbeddingResult:
        """给这个库指定 embedding 模型，`model_config_id: null` = 改回跟随全局。

        PUT 而不是 PATCH：这里只有一个字段，且 `null` 是一个有含义的值
        （「跟随全局」）而不是「不改」。PATCH 的语义是「只改传进来的」，
        用它就没法表达「改成 null」—— 那正是用户要做的一件事。

        改绑会把这个库的切块标成待索引并清掉旧向量，结果里如实回报数量。
        """
        try:
            return _service(request).set_library_embedding(
                project_id=project_id,
                library_id=library_id,
                model_config_id=payload.model_config_id,
            )
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    @router.get("/documents/{document_id}/chunks", response_model=list[KnowledgeChunkView])
    def list_chunks(request: Request, document_id: str) -> list[KnowledgeChunkView]:
        """一份资料的切块状态。不返回正文（规格 19.3）。"""
        return _service(request).list_chunks(document_id)

    @router.post("/documents/{document_id}/reindex")
    def reindex(request: Request, document_id: str) -> dict[str, Any]:
        """重建这份资料还没索引的块。

        绑定 embedding 之后回来点它，或者失败的块想再试一次时用。
        已经 indexed 的块不重复送——重跑整份会让一次「重试两块」变成
        几百次上游调用。
        """
        service = _service(request)
        try:
            indexed, failed = service.index_document(document_id)
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

        if indexed == 0 and failed == 0:
            message = (
                "没有可索引的块。要么全部已经索引好了，要么向量检索还没绑定 "
                "embedding 模型——后者请先到「模型与设置 → 记忆系统」绑一个。"
            )
        elif failed == 0:
            message = f"已索引 {indexed} 块，现在可以被检索到。"
        else:
            message = f"已索引 {indexed} 块，{failed} 块失败。失败原因在每一块的说明里。"
        return {"indexed": indexed, "failed": failed, "message": message}

    @router.delete("/documents/{document_id}", response_model=KnowledgeDeleteResult)
    def delete_document(request: Request, document_id: str) -> KnowledgeDeleteResult:
        """删掉一份资料：向量、切块、库记录、原始文件。"""
        try:
            return _service(request).delete_document(document_id)
        except KnowledgeError as exc:
            raise _bad_request(str(exc)) from exc

    return router
