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
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.request_url = request_url
        self.status_code = status_code

    def __str__(self) -> str:
        parts = [self.message]
        if self.status_code is not None:
            parts.append(f"HTTP 状态码 {self.status_code}")
        if self.request_url:
            parts.append(f"实际请求地址 {self.request_url}")
        return "；".join(parts)


@dataclass(frozen=True)
class CompletionRequest:
    """一次模型调用的请求。

    这里刻意不含 provider 名与 model 名之外的供应商细节：
    具体协议差异由各 Adapter 内部消化。
    """

    model_name: str
    system_prompt: str | None
    messages: list[dict[str, str]]
    max_output_tokens: int
    temperature: float | None = None
    top_p: float | None = None
    # 需要结构化输出时传入 JSON Schema（规格 3.4、17 章）。
    response_schema: dict[str, Any] | None = None
    stream: bool = False


@dataclass(frozen=True)
class TokenUsage:
    """token 用量。对应规格 3.6 的运行记录字段。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class CompletionResponse:
    """一次模型调用的响应。"""

    text: str
    model_name: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    # 供应商原始响应的裁剪版，仅用于排错。不含完整正文。
    raw_meta: dict[str, Any] = field(default_factory=dict)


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
