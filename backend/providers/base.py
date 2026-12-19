"""Model Provider 抽象接口。

规格依据：第 3 章（模型配置系统）、第 9.5 节（所有模型调用必须经过本项目自己的
Model Provider Adapter，不允许 LangGraph 或 langchain-core 自行决定用哪个模型）。

Phase 0 只定义契约和 Fake 实现。真实 Provider（Anthropic / DeepSeek / OpenAI /
OpenAI 兼容）在 Phase 2 落地。

硬性规则（规格最高原则 15、16）：
- 不硬编码 API Key、供应商或具体模型名。
- 模型解析走能力槽位四级优先级，找不到就阻止运行，不静默回退。
"""

from __future__ import annotations

import abc
import ipaddress
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import urlsplit, urlunsplit


class ProviderErrorType(str, Enum):
    """Provider 调用失败的分类。

    用于第 23.1 节的错误处理与第 17.5 节的重试策略判定。
    """

    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    AUTH_FAILED = "auth_failed"
    NOT_FOUND = "not_found"
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    EMPTY_RESPONSE = "empty_response"
    NETWORK = "network"
    #: 上游可用性问题：5xx。**与 NETWORK 分开是一条真实教训**。
    #:
    #: 早先的实现把 status >= 500 一律归为 NETWORK，而 NETWORK 的语义是
    #: 「本地网络问题」。实际发生的是：中转站返回 503
    #: "No available channel for model ... under group default" ——
    #: 请求已到达上游、鉴权已通过、路径正确，纯粹是上游没有该模型的渠道。
    #: 用户看到 network 会去查自己的网络，方向完全错了。
    #:
    #: 判据：能收到上游的 HTTP 状态码就不是 NETWORK。
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    UNKNOWN = "unknown"


class ProviderError(Exception):
    """Provider 调用失败。

    面向用户的错误信息必须是中文，说明发生了什么、可以怎么做（规格 23.1）。
    request_url 一定要带上：规格 25.1.1 第 5 条明确要求 404 时给出实际请求 URL，
    否则会被误诊成「模型不存在」。
    """

    def __init__(
        self,
        error_type: ProviderErrorType,
        message: str,
        *,
        request_url: str | None = None,
        status_code: int | None = None,
        usage: TokenUsage | None = None,
        finish_reason: str | None = None,
        partial_text: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.request_url = request_url
        self.status_code = status_code
        # 响应失败不代表用量未知；只有经协议核实的服务端用量才能填写。
        self.usage = usage
        # 保留服务端终止原因，使调用层区分截断和可通过格式提醒纠正的错误。
        self.finish_reason = finish_reason
        #: 流式汇总在输出达到上限时已经生成的正文。只在**没有工具调用**且用量已核实
        #: 时填写：调用方（正文写手）要从断点续写，丢掉它等于付了钱又从头再写。
        #: 仍然是异常而不是成功返回——不读这个属性的调用方照旧把截断当失败。
        self.partial_text = partial_text

    def __str__(self) -> str:
        parts = [self.message]
        if self.status_code is not None:
            parts.append(f"HTTP 状态码 {self.status_code}")
        if self.request_url:
            parts.append(f"实际请求地址 {self.request_url}")
        return "；".join(parts)


@dataclass(frozen=True)
class ToolCall:
    """模型请求调用一个工具。

    ## 为什么带 call_id

    工具结果回传时必须说明「这是哪次调用的结果」。一轮里模型可以同时要求
    读设定和读章节摘要，两个结果回去时如果分不清对应关系，模型看到的就是
    错位的数据——而它不会报错，只会照着错的数据往下写。

    ## arguments 是原始 JSON 文本，不是 dict

    上游给的就是字符串，且**模型有可能给出不合法的 JSON**。在这一层解析等于
    让协议层替业务层决定「解析失败怎么办」，而那个决定需要业务上下文
    （某些工具可以要求模型重说一次，某些应当直接失败）。所以原样上交。
    """

    call_id: str
    tool_name: str
    arguments: str


@dataclass(frozen=True)
class CompletionRequest:
    """一次模型调用的请求。

    这里刻意不含 provider 名与 model 名之外的供应商细节：
    具体协议差异由各 Adapter 内部消化。
    """

    model_name: str
    system_prompt: str | None
    #: 对话消息。元素是 OpenAI 形状的 dict。
    #:
    #: 类型是 `Any` 而不是 `str`：工具循环的消息含嵌套结构
    #: （`tool_calls` 数组、`tool_call_id`），值不都是字符串。原先写成
    #: `dict[str, str]` 在运行时拦不住（dataclass 不校验），但会让类型检查
    #: 把合法的工具消息当成错误 —— 然后有人「修」成把 `tool_calls` 序列化成
    #: 字符串塞进 content，上游收到的就不是工具结果了。
    messages: list[dict[str, Any]]
    max_output_tokens: int
    temperature: float | None = None
    top_p: float | None = None
    # 需要结构化输出时传入 JSON Schema（规格 3.4、17 章）。
    response_schema: dict[str, Any] | None = None
    stream: bool = False
    #: 可供模型调用的工具清单，OpenAI function-calling 格式。
    #:
    #: ## 为什么与 response_schema 互斥（由调用方保证，本层不拦）
    #:
    #: 两者都在争夺同一个出口：`response_schema` 要求模型必须输出符合某个
    #: schema 的 JSON，`tools` 要求它可以输出工具调用。同时给会让上游要么
    #: 报错、要么忽略其中一个——而被忽略的那个不会有任何提示。
    #:
    #: 不在这一层断言互斥：这是 dataclass，抛异常的位置离成因太远。真正的
    #: 判据在业务层（工具循环那条路径不需要结构化输出，它要的是工具调用）。
    tools: list[dict[str, Any]] | None = None
    #: 工具选择策略，原样透传给上游。`None` 表示由模型自行决定要不要调用。
    tool_choice: str | dict[str, Any] | None = None


@dataclass(frozen=True)
class TokenUsage:
    """token 用量。对应规格 3.6 的运行记录字段。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    #: 输出里有多少是思考 Token，**已含在 output_tokens 内**，只用于诊断文案。
    #:
    #: 不参与计费与累计：`output_tokens` 本身已是服务商计费口径，再加一次就重复。
    #: 0 表示上游没报（Anthropic 协议不单列），不是「没有思考」——文案只在
    #: 上游确实给出时才写比例，不估算（规格 23.1：说清发生了什么，不编数字）。
    reasoning_tokens: int = 0


def reasoning_split_note(usage: TokenUsage | None) -> str:
    """上游报了思考 Token 时，写出思考与正文各占多少；没报就返回空串，不估算。

    适配器的空正文文案与正文写手的截断文案共用这一句，口径只在这里定义一次。
    放在协议层而不是某个适配器里：Agent 只依赖 `providers.base`。
    """
    if usage is None or usage.reasoning_tokens <= 0 or usage.output_tokens <= 0:
        return ""
    body = usage.output_tokens - usage.reasoning_tokens
    return (
        f"本次输出 {usage.output_tokens} token 中思考占 {usage.reasoning_tokens}、"
        f"正文占 {body}。可在该模型配置的「额外请求参数」里按服务商文档降低思考强度。"
    )


@dataclass(frozen=True)
class CompletionResponse:
    """一次模型调用的响应。"""

    text: str
    model_name: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    # 供应商原始响应的裁剪版，仅用于排错。不含完整正文。
    raw_meta: dict[str, Any] = field(default_factory=dict)
    #: 模型这一轮要求调用的工具。空列表表示它给了最终答复。
    #:
    #: ## 为什么 text 可以为空
    #:
    #: 只发工具调用、不带任何正文是**正常**的一轮（实测 Claude 与 GPT 都会
    #: 这样）。所以适配器层不能再把「content 为空」一律当成 EMPTY_RESPONSE：
    #: 判据变成「正文与工具调用都为空」才是真的空响应。
    tool_calls: list[ToolCall] = field(default_factory=list)
    #: 部分兼容协议要求下一轮原样回传；不作为正文展示，也不写入用量日志。
    reasoning_content: str | None = None

    @property
    def wants_tools(self) -> bool:
        """这一轮模型要求调用工具，循环还没结束。"""
        return bool(self.tool_calls)


class ModelProvider(abc.ABC):
    """Provider 适配器基类。

    每个 Provider 实现负责：Base URL 拼接、鉴权、协议转换、错误分类。
    不负责：选哪个模型（由能力槽位解析决定）、上下文组装（由 Context Builder 决定）。
    """

    #: Provider 类型标识，如 "anthropic" / "openai_compatible" / "fake"。
    provider_type: str = "abstract"

    @abc.abstractmethod
    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        """执行一次非流式调用。"""

    @abc.abstractmethod
    async def stream_complete(
        self,
        request: CompletionRequest,
        usage_sink: Callable[[TokenUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        """执行一次流式调用，逐块产出文本增量。

        `usage_sink` 是可选回调，拿到本次调用的真实 token 用量。

        ## 为什么用回调而不是返回值

        这是个异步生成器，没法在产出文本之余再返回一个值。而 usage 只在**最后
        一个 chunk** 里出现（`stream_options.include_usage`），调用方拿不到它就只能
        往 `agent_runs` 写 0 —— 那会让成本统计（规格 3.6）悄悄失真：流式调用越多，
        账面越便宜。宁可多一个回调参数。
        """

    @abc.abstractmethod
    async def test_connection(self) -> dict[str, Any]:
        """连通性自检。

        规格 25.1.1 第 4 条：不能只探测主机可达。必须真发一次业务请求
        并断言返回体里有内容。返回值含延迟与可用模型信息。
        """

    async def embed(self, texts: list[str], *, model_name: str) -> list[list[float]]:
        """把文本批量转成向量。默认不支持，子类按需覆盖。

        ## 为什么声明在这里而不是只放在实现类上

        这个方法此前只存在于 `LiteLLMProvider`。`RetryingProvider` 因此没有
        转发它，而 `build_provider()` 返回的一律是包装后的实例——生产路径上
        谁都拿不到 `embed`，语义检索整条静默失效，症状只是日志里一行
        `'RetryingProvider' object has no attribute 'embed'`。

        声明在基类上，装饰器/包装器类写的时候就会看到这是接口的一部分。

        ## 为什么不设成 abstractmethod

        `FakeProvider` 不需要向量化，强制它实现只会逼出一个空壳。默认实现抛
        明确的中文错误：调用方拿到的是「这个 Provider 不支持向量化」，而不是
        一个需要翻源码才能看懂的 `AttributeError`。
        """
        raise ProviderError(
            ProviderErrorType.INVALID_REQUEST,
            f"当前 Provider（{type(self).__name__}）不支持向量化接口，"
            "无法为语义检索生成向量。请在「模型与设置」里为向量检索槽位"
            "选择一个支持 embedding 的模型与服务商。",
        )


#: 本机无鉴权端点用的占位 Key。
#:
#: 不能传空串：`AsyncOpenAI(api_key="")` 会发出 `Authorization: Bearer `
#: 这样一个空 Bearer 头，部分服务端（以及夹在中间的反代）会当成格式错误的
#: 鉴权直接 400，那个报错看起来像「本地服务坏了」，实际是我们发歪了。
#: 给一个明显是占位的值，本地服务一律忽略，抓包时也一眼能看出它不是真凭据。
LOCAL_PLACEHOLDER_KEY = "local-no-auth"


def is_loopback_base_url(base_url: str) -> bool:
    """判断 Base URL 是否指向本机。

    ## 为什么需要这个判断

    `build_provider()` 原先无条件要求 API Key，理由是充分的：没配 Key 就发
    请求，上游会回 401，而那条错误在用户眼里是「模型不存在」或「服务商挂了」
    —— 与真正的配置错误无法区分。提前拦住并说明「尚未配置 API Key」比
    让它烂在上游好。

    但这条规则把**本机无鉴权端点整个挡在门外**：本地跑的 embedding 服务
    （Ollama、llama.cpp、LM Studio 之类）不需要凭据，用户为了过这道检查只能
    编一个假 Key 填进去 —— 一个必须靠谣传才能知道的偏方，而且会在 UI 上留下
    一个看起来像真凭据的 `has_api_key: true`。

    所以判据从「有没有 Key」改成「**这个地址需不需要 Key**」。只对回环地址
    放宽：`127.0.0.0/8`、`::1`、`localhost`。局域网地址（`192.168.*` 之类）
    **不算** —— 那已经跨机器，凭据该照常要求。

    >>> is_loopback_base_url("http://127.0.0.1:11434")
    True
    >>> is_loopback_base_url("http://localhost:8080/v1")
    True
    >>> is_loopback_base_url("https://api.example.com")
    False
    >>> is_loopback_base_url("http://192.168.1.9:11434")
    False
    """
    try:
        host = urlsplit(strip_base_url_marker(base_url.strip())).hostname
    except ValueError:
        # 地址本身畸形时不放宽：宁可照常要求 Key。
        return False
    if not host:
        return False
    host = host.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        # 不是字面 IP，也不是 localhost —— 当作远端。刻意不做 DNS 解析：
        # 那会让一次配置校验依赖网络，且 DNS 可以把任意域名指到 127.0.0.1，
        # 「地址看起来是本机」才是这里要表达的意思。
        return False


def redact_error_detail(detail: str) -> str:
    """删除上游错误文本里可能回显的凭据或请求正文（规格 19.1）。

    上游的错误响应经常把整个请求体或鉴权头回显出来。这段文本会进
    `ConnectionTestResult.message`、`model_test_results.error_detail` 与日志，
    所以必须在进 `ProviderError` 之前过一遍。

    判据故意宽松：检测到 `authorization` / `bearer` / `messages` / `prompt`
    任一字样就整段替换，不做精细的部分遮盖。宁可丢失排错信息，
    也不能漏出一个 Key —— 部分遮盖的正则总有绕过的输入形态。

    本函数原先是 `openai_compatible.py` 的私有静态方法。改用 LiteLLM 之后
    两个手写适配器都删了，脱敏这一层必须保留，所以提到 base 成为共享函数，
    语义与原实现完全一致（有测试钉住）。
    """
    compact = " ".join(detail.split())
    lowered = compact.lower()
    if "authorization" in lowered or "bearer " in lowered:
        return "上游错误响应包含敏感鉴权信息，已脱敏"
    if any(
        marker in lowered
        for marker in ('"messages"', "'messages'", '"prompt"', "'prompt'")
    ):
        return "上游错误响应包含请求正文，已脱敏"
    return compact[:300] or "无响应内容"


#: 「原样使用」标记。用户在 Base URL 末尾写 `#` 时保留它作为模式标记。
EXACT_MARKER = "#"

#: 「不要插入版本号」标记。用户在末尾写 `/` 时保留一个尾斜杠作为模式标记。
NO_VERSION_MARKER = "/"


def base_url_mode(stored: str) -> str:
    """判断已存 Base URL 的拼接模式。

    返回 `"exact"` / `"no_version"` / `"versioned"` 三者之一。

    ## 为什么需要三种模式

    原先只有一种：强行剥掉 `/v1`，适配器必定补回 `/v1`。这对标准布局是对的，
    但有两类中转站会因此永远用不了：

    - API 根不在 `/v1` 下（形如 `https://host/api/openai/`），补 `/v1` 就 404；
    - 用户拿到的就是一个完整端点地址，任何拼接都是错的。

    成熟客户端的解法是把控制权交给用户，用后缀约定表达意图，而不是替他猜。
    这里采用同一套约定，因为它已经是这个生态的既成惯例，用户不需要重新学：

    | 用户填 | 模式 | 最终 URL |
    |---|---|---|
    | `https://host` | `versioned` | `https://host/v1/chat/completions` |
    | `https://host/api/` | `no_version` | `https://host/api/chat/completions` |
    | `https://host/any/path#` | `exact` | `https://host/any/path` |

    `versioned` 是默认值，行为与改动前完全一致——绝大多数中转站属于这一类，
    不该让所有人为少数非标准布局付学习成本。
    """
    if stored.endswith(EXACT_MARKER):
        return "exact"
    if stored.endswith(NO_VERSION_MARKER):
        # 尾斜杠要算模式标记，必须真的有一段子路径。
        #
        # `https://host/` 只是裸主机多打了个斜杠，它没有子路径，
        # 谈不上「API 根在那个子路径下」——把它当标记会让最终 URL 掉成
        # `/chat/completions`，标准中转站直接 404。
        #
        # 这条规则必须与 `normalize_base_url()` 里的 `looks_standard` 一致：
        # 两处判定分叉过一次，代价是一个只在未规范化输入上出现的错拼。
        parts = urlsplit(stored)
        path = parts.path.rstrip("/")
        if path and not (
            path.endswith("/v1")
            or path.endswith("/chat/completions")
            or path.endswith("/messages")
        ):
            return "no_version"
    return "versioned"


def strip_base_url_marker(stored: str) -> str:
    """去掉模式标记，得到可直接拼接的前缀（末尾无斜杠）。

    >>> strip_base_url_marker("https://example.com/any#")
    'https://example.com/any'
    >>> strip_base_url_marker("https://example.com/api/")
    'https://example.com/api'
    >>> strip_base_url_marker("https://example.com")
    'https://example.com'
    """
    trimmed = stored.rstrip(EXACT_MARKER) if stored.endswith(EXACT_MARKER) else stored
    return trimmed.rstrip("/")


def normalize_base_url(raw: str) -> str:
    """规范化 Provider 的 Base URL，并保留用户表达的拼接模式。

    规格依据：第 25.1.1 节。

    ## 默认模式（不带任何后缀标记）

    只存协议加主机，末尾不加 `/`，也不加 `/v1`；请求路径由适配器统一补全为
    `/v1/messages` 等。两边都带 `/v1` 会拼出 `/v1/v1/messages`，上游返回 404，
    然后被误报成「模型不存在」。这是高频误诊来源，所以默认必须剥。

    >>> normalize_base_url("https://example.com/")
    'https://example.com'
    >>> normalize_base_url("https://example.com/v1")
    'https://example.com'
    >>> normalize_base_url("https://example.com/v1/")
    'https://example.com'

    ## 两个逃生口（`base_url_mode()` 有完整说明）

    默认模式覆盖不了两类中转站，所以保留用户的显式意图：

    >>> normalize_base_url("https://example.com/api/openai/")
    'https://example.com/api/openai/'
    >>> normalize_base_url("https://example.com/hooks/chat#")
    'https://example.com/hooks/chat#'

    尾斜杠与井号在这里是**模式标记**，不是笔误——所以它们被保留下来，
    而不是像默认模式那样被剥掉。
    """
    url = raw.strip()
    if not url:
        raise ValueError("Base URL 不能为空。")

    # 先摘出模式标记，剩下的部分再走各自的校验。
    exact = url.endswith(EXACT_MARKER)
    if exact:
        url = url[: -len(EXACT_MARKER)].strip()
        if not url:
            raise ValueError("Base URL 只有一个 # 标记，缺少实际地址。")

    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头，并包含主机。")
    if parts.query:
        # 查询参数可能夹带凭据，任何模式下都不接受。
        raise ValueError("Base URL 不应包含查询参数。")
    if parts.fragment:
        raise ValueError(
            "Base URL 的 # 只能写在最末尾，用来表示「原样使用这个地址」，"
            "后面不能再跟内容。"
        )

    if exact:
        # 原样模式：用户明确说了别动他的地址，所以不剥任何路径。
        # 只去掉尾斜杠再把标记加回去，保证同一个地址只有一种存储形态。
        path = parts.path.rstrip("/")
        normalized = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        return f"{normalized}{EXACT_MARKER}"

    path = parts.path.rstrip("/")

    # 尾斜杠只有在「剩下的路径不是标准版本段或接口路径」时才算模式标记。
    #
    # 这个先后顺序很关键：`https://host/v1/` 是「标准布局多打了个斜杠」，
    # 必须和 `https://host/v1` 完全等价；把它当成「别加版本号」会让
    # 最终 URL 掉成 `/chat/completions`，上游 404。
    # 真正需要逃生口的是 `https://host/api/openai/` 这种根本没有 /v1 的布局。
    looks_standard = (
        path == ""
        or path.endswith("/v1")
        or path.endswith("/chat/completions")
        or path.endswith("/messages")
    )
    no_version = parts.path.endswith("/") and path != "" and not looks_standard

    if no_version:
        # 「别插版本号」模式：保留用户给的子路径，用一个尾斜杠记住这个意图。
        if "/chat/completions" in path or path.endswith("/messages"):
            raise ValueError(
                "Base URL 不应包含具体接口路径。若这个地址就是完整端点，"
                "请在末尾加 # 表示原样使用。"
            )
        normalized = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        return f"{normalized}{NO_VERSION_MARKER}"

    # 默认模式：剥掉尾部的接口路径与版本段，行为与改动前一致。
    changed = True
    while changed:
        changed = False
        for suffix in ("/chat/completions", "/messages", "/v1"):
            if path.endswith(suffix):
                path = path[: -len(suffix)].rstrip("/")
                changed = True
                break
    if "/chat/completions" in path or path.endswith("/messages"):
        raise ValueError("Base URL 不应包含具体接口路径，请只填写 API 根地址。")

    normalized = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
    if not normalized:
        raise ValueError("Base URL 规范化后为空，请检查输入。")
    return normalized


def model_accepts_sampling_params(wire_model_id: str) -> bool:
    """该 wire model ID 是否接受 temperature / top_p。

    ## 为什么需要这个探测

    litellm 自带一张模型能力表，对标了 `supports_sampling_params: false` 的
    模型会**在本地**抛 400，请求根本不发出去。实测 `claude-opus-5` 就是这种
    情况：同一个 base_url 直连发 `temperature=0.6` 返回 200，经 litellm 却被
    拒绝。请求侧已经用 `drop_params` 兜住（不再整链失败），但丢弃这件事必须
    让用户看见——所以需要在解析阶段就问出答案，装配成兼容性告警。

    ## 为什么把私有 API 包在这里

    `AnthropicModelInfo._supports_sampling_params` 是 litellm 的私有函数，
    升级可能改名或消失。集中在这一处，将来它坏掉只需要改一个地方；探测失败
    时返回 True（假定接受），因为那只会让告警少一条，而请求侧的 `drop_params`
    仍然保证不会整链失败——反过来（默认 False）会对绝大多数正常模型误报。
    """
    try:
        from litellm.llms.anthropic.common_utils import AnthropicModelInfo

        return bool(AnthropicModelInfo._supports_sampling_params(wire_model_id))
    except Exception:  # noqa: BLE001 —— 探测失败不该影响解析，理由见 docstring
        return True
