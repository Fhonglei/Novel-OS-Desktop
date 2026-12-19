"""基于 LiteLLM 的统一 Provider 适配器。

规格依据：第 3 章（Provider 类型）、第 9.5 节（所有模型调用必须经过本项目
自己的 Model Provider Adapter）、第 25.1.1 节（Base URL 拼接）、
第 23.1 节（错误处理）、第 19.1 节（凭据不外泄）。

替代原先手写的 `openai_compatible.py` 与 `anthropic.py`。协议差异、请求体
构造、流式解析交给 LiteLLM；**错误分类、脱敏、request_url 记录仍由本项目
自己做** —— 那三样是本项目的安全资产，litellm 的原始异常类型不允许泄漏到
Agent 层（`agents/` 下 14 个文件只认 `providers.base` 的契约）。

## 模型串映射规则（本文件最容易出错的部分）

数据库里的 `base_url` 经 `normalize_base_url()` 规范化后是**纯协议加主机**，
无 `/v1`、无尾斜杠。而 litellm 两条协议的 URL 拼接规则**不同**：

- OpenAI 家族（`llms/openai/chat/gpt_transformation.py` 的 `get_complete_url`）
  只补 `chat/completions`，**不补 `/v1`**。
- Anthropic（`main.py` 的 anthropic 分支）自己补完整的 `/v1/messages`。

因此：

| provider_type | litellm model 参数 | litellm api_base | 最终 URL |
| --- | --- | --- | --- |
| `anthropic` | `anthropic/<wire_id>` | `<base_url>` | `<base>/v1/messages` |
| `openai` | `openai/<wire_id>` | `<base_url>/v1` | `<base>/v1/chat/completions` |
| `openai_compatible` | `openai/<wire_id>` | `<base_url>/v1` | 同上 |
| `deepseek` | `openai/<wire_id>` | `<base_url>/v1` | 同上 |

**deepseek 刻意走 `openai/` 前缀而不是 litellm 的 `deepseek/`。**
litellm 的 `deepseek` 分支会读 `DEEPSEEK_API_BASE` 环境变量并硬编码一个
默认域名（`get_llm_provider_logic.py`）。那违反最高原则 15、16（不硬编码
供应商），而且环境变量会静默覆盖用户在 UI 里填的 Base URL —— 用户会调到
一个自己没配过的地址。用 `openai/` + 显式 `api_base` 完全绕开那套逻辑。
同理不使用 litellm 其余 40+ 个 openai 兼容别名。

## 环境变量隔离

litellm 到处 `get_secret("XXX_API_KEY")` / `os.environ.get(...)`。如果用户
机器上恰好有这些变量，会污染请求。本类**始终显式传** `api_key=` 与
`api_base=`（显式值在 litellm 里优先级最高），有测试断言：设一个假的
`OPENAI_API_KEY` 后调用，实际请求头用的仍是传入的 Key。

## 重试

`num_retries=0`：重试策略由本项目按规格 17.5 控制。litellm 自带重试叠加
本项目重试会让真实调用次数不可预测 —— 在按 token 计费的场景下这是钱的问题。

## 为什么 import litellm 放在方法内部

`import litellm` 实测约 3.3 秒（要加载 1842 个子模块与 1.6 MB 价格表）。
放模块顶层会让 sidecar 每次启动都付这个代价，而模型调用往往发生在启动后
很久 —— 用户感受到的是「启动慢」。改为首次真正调用时才导入：启动不受影响，
第一次生成请求多等约 3 秒。

`LITELLM_LOCAL_MODEL_COST_MAP=True` 由 `main.py` 顶部设置，惰性导入时仍然
生效（环境变量在进程内全局有效，与导入时机无关）。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import Any

import httpx

from providers.base import (
    CompletionRequest,
    CompletionResponse,
    ModelProvider,
    ProviderError,
    ProviderErrorType,
    TokenUsage,
    ToolCall,
    base_url_mode,
    reasoning_split_note,
    redact_error_detail,
    strip_base_url_marker,
)

logger = logging.getLogger("novel_os.providers.litellm")

#: 单次模型调用的超时上限。
#:
#: ## 为什么是 600 而不是 120
#:
#: 120 秒对「写一章小说」这档任务不够。实测同一个上游：输出 2138 token
#: （约 1200 中文字）耗时 76.6 秒，吞吐约 28 tok/s。而正文写手的输出上限是
#: 8192 token，规划 Agent 要产出的结构化蓝图也常在两三千 token——按这个吞吐，
#: 一次正常调用就能超过 120 秒。
#:
#: 这个值此前从未暴露问题，因为桩上游瞬间返回。接真实模型后症状是
#: `litellm.Timeout: Connection timed out`，而它看起来像网络故障或服务商
#: 故障——实际是本地把一次正常的长文生成掐断了。误诊方向与规格 25.1.1
#: 那条教训同形。
#:
#: 600 秒的取值依据：8192 token ÷ 28 tok/s ≈ 293 秒，留一倍余量给更慢的
#: 服务商与网络抖动。不设成无限：超时是防线，真正挂死的连接必须能被掐断，
#: 否则任务会永远停在 running 而用户看不出所以然。
DEFAULT_TIMEOUT_SECONDS = 600.0

#: 走 Anthropic Messages 协议的类型。
_ANTHROPIC_TYPES = frozenset({"anthropic"})

#: 走 OpenAI Chat Completions 协议的类型。协议一致，共用同一套映射。
_OPENAI_FAMILY_TYPES = frozenset({"openai", "openai_compatible", "deepseek"})


def litellm_model_string(provider_type: str, wire_model_id: str) -> str:
    """按 provider_type 拼出 litellm 的 model 参数。

    >>> litellm_model_string("anthropic", "some-model-id")
    'anthropic/some-model-id'
    >>> litellm_model_string("deepseek", "some-model-id")
    'openai/some-model-id'

    deepseek / openai_compatible 都映射到 `openai/`：见模块文档的说明。
    """
    if provider_type in _ANTHROPIC_TYPES:
        return f"anthropic/{wire_model_id}"
    if provider_type in _OPENAI_FAMILY_TYPES:
        return f"openai/{wire_model_id}"
    raise ProviderError(
        ProviderErrorType.INVALID_REQUEST,
        f"Provider 类型 {provider_type} 没有对应的协议映射，无法发起模型调用。",
    )


def litellm_api_base(provider_type: str, base_url: str) -> str:
    """按 provider_type 与用户表达的拼接模式补全 api_base。

    三种模式见 `providers.base.base_url_mode()`：

    - `versioned`（默认）：OpenAI 家族补 `/v1`（litellm 只补 `chat/completions`），
      Anthropic 不补（litellm 自己补 `/v1/messages`）。
    - `no_version`：用户以 `/` 结尾，明确表示 API 根就在那里，不插版本段。
    - `exact`：用户以 `#` 结尾，原样使用，任何拼接都不做。

    >>> litellm_api_base("anthropic", "https://example.com")
    'https://example.com'
    >>> litellm_api_base("openai_compatible", "https://example.com")
    'https://example.com/v1'
    >>> litellm_api_base("openai_compatible", "https://example.com/api/")
    'https://example.com/api'
    >>> litellm_api_base("openai_compatible", "https://example.com/hooks/x#")
    'https://example.com/hooks/x'
    """
    mode = base_url_mode(base_url)
    trimmed = strip_base_url_marker(base_url)

    if provider_type not in _ANTHROPIC_TYPES and provider_type not in _OPENAI_FAMILY_TYPES:
        raise ProviderError(
            ProviderErrorType.INVALID_REQUEST,
            f"Provider 类型 {provider_type} 没有对应的协议映射。",
        )

    # 两个逃生口都表示「用户知道自己在干什么」，所以不再叠加任何路径。
    if mode in ("exact", "no_version"):
        return trimmed

    if provider_type in _ANTHROPIC_TYPES:
        return trimmed
    # 幂等：规范化后不该带 /v1，但外部直接构造时可能带上。
    if trimmed.endswith("/v1"):
        return trimmed
    return f"{trimmed}/v1"


def protocol_path(provider_type: str, base_url: str | None = None) -> str:
    """该类型最终会打到的协议路径。用于错误信息与审计。

    只返回路径，不含主机 —— 主机可能带凭据信息，不进日志与响应。

    给了 `base_url` 时会反映用户选的拼接模式，这样错误信息里显示的路径
    与真实请求一致；不给时退回默认模式的路径，保持旧调用点可用。
    """
    if base_url is not None:
        mode = base_url_mode(base_url)
        if mode == "exact":
            return "（原样使用配置的地址）"
        if mode == "no_version":
            return "/messages" if provider_type in _ANTHROPIC_TYPES else "/chat/completions"
    if provider_type in _ANTHROPIC_TYPES:
        return "/v1/messages"
    return "/v1/chat/completions"


# ============================================================================
# 异常映射
# ============================================================================
#
# litellm 的异常全部继承自 openai.* 的异常，带 status_code / message /
# llm_provider / model 属性。这里把它们收敛到本项目的 9+1 种分类。
#
# 映射的三条原则：
# 1. 能收到上游 HTTP 状态码的，绝不归为 NETWORK（NETWORK 专指本地网络问题）。
# 2. 5xx 一律 UPSTREAM_UNAVAILABLE，不与 NETWORK 混同 —— 那是本次故障的核心教训。
# 3. 所有面向用户的 message 必须是中文，且必须过 redact_error_detail()。


def _map_by_class_name(name: str) -> ProviderErrorType | None:
    """按异常类名映射。

    用类名而非 isinstance 判断，原因：litellm 的异常类要 import litellm 才能
    引用，而本模块是惰性导入的。用类名可以在不持有类对象的情况下完成映射，
    也避免了 isinstance 的继承歧义（ContextWindowExceededError 同时是
    BadRequestError 的子类，isinstance 链的顺序会决定结果，容易写错）。
    """
    return {
        # 超时
        "Timeout": ProviderErrorType.TIMEOUT,
        "APITimeoutError": ProviderErrorType.TIMEOUT,
        # 限流
        "RateLimitError": ProviderErrorType.RATE_LIMITED,
        # 鉴权
        "AuthenticationError": ProviderErrorType.AUTH_FAILED,
        "PermissionDeniedError": ProviderErrorType.AUTH_FAILED,
        # 找不到
        "NotFoundError": ProviderErrorType.NOT_FOUND,
        # 请求本身有问题
        "BadRequestError": ProviderErrorType.INVALID_REQUEST,
        "InvalidRequestError": ProviderErrorType.INVALID_REQUEST,
        "UnprocessableEntityError": ProviderErrorType.INVALID_REQUEST,
        "ContextWindowExceededError": ProviderErrorType.INVALID_REQUEST,
        "ContentPolicyViolationError": ProviderErrorType.INVALID_REQUEST,
        "RejectedRequestError": ProviderErrorType.INVALID_REQUEST,
        "UnsupportedParamsError": ProviderErrorType.INVALID_REQUEST,
        "LiteLLMUnknownProvider": ProviderErrorType.INVALID_REQUEST,
        # 上游可用性 —— 与 NETWORK 分开
        "ServiceUnavailableError": ProviderErrorType.UPSTREAM_UNAVAILABLE,
        "BadGatewayError": ProviderErrorType.UPSTREAM_UNAVAILABLE,
        "InternalServerError": ProviderErrorType.UPSTREAM_UNAVAILABLE,
        # 本地网络
        "APIConnectionError": ProviderErrorType.NETWORK,
        # 响应格式不对
        "APIResponseValidationError": ProviderErrorType.INVALID_RESPONSE,
        "JSONSchemaValidationError": ProviderErrorType.INVALID_RESPONSE,
    }.get(name)


#: 各分类的中文说明模板。要说明「发生了什么、可以怎么做」（规格 23.1）。
_MESSAGE_TEMPLATES: dict[ProviderErrorType, str] = {
    ProviderErrorType.TIMEOUT: (
        "模型调用超时（{detail}）。可以稍后重试，或在设置中调大超时时间。"
    ),
    ProviderErrorType.RATE_LIMITED: (
        "触发上游限流（{detail}）。请稍后重试，或降低并发运行的 Agent 数量。"
    ),
    ProviderErrorType.AUTH_FAILED: (
        "鉴权失败（{detail}）。请检查该 Provider 的 API Key 是否正确、是否已过期，"
        "以及该 Key 是否有调用这个模型的权限。"
    ),
    ProviderErrorType.NOT_FOUND: (
        "上游返回 404（{detail}）。实际请求的是 {path}。"
        "请先确认 Base URL 是否多写了 /v1（配置里只应填协议加主机），"
        "再确认模型 ID 是否为上游要求的精确值。"
    ),
    ProviderErrorType.INVALID_REQUEST: (
        "上游拒绝了本次请求（{detail}）。请确认该服务商支持 {path} 协议，"
        "以及该模型允许的请求字段与上下文长度。"
    ),
    ProviderErrorType.UPSTREAM_UNAVAILABLE: (
        "上游服务不可用（{detail}）。请求已到达服务商并通过鉴权，"
        "是服务商侧暂时无法处理：可能是该模型在服务商处没有可用渠道、"
        "配额已用尽，或服务商正在故障。请确认模型 ID 是上游真实存在的 ID，"
        "再稍后重试。"
    ),
    ProviderErrorType.NETWORK: (
        "无法连接到上游（{detail}）。请检查本机网络连接与 Base URL 是否可达。"
    ),
    ProviderErrorType.INVALID_RESPONSE: (
        "上游返回的内容不符合预期格式（{detail}）。"
        "请确认 Base URL 指向的是该协议的兼容接口。"
    ),
    ProviderErrorType.EMPTY_RESPONSE: (
        "上游返回了空内容（{detail}）。可能是触发了内容过滤，或输出上限设得过小。"
    ),
    ProviderErrorType.UNKNOWN: "模型调用失败（{detail}）。",
}


def _classify_by_status(status_code: int) -> ProviderErrorType:
    """按真实 HTTP 状态码分类。这是最可靠的判据。"""
    if status_code in (401, 403):
        return ProviderErrorType.AUTH_FAILED
    if status_code == 404:
        return ProviderErrorType.NOT_FOUND
    if status_code == 408:
        return ProviderErrorType.TIMEOUT
    if status_code == 429:
        return ProviderErrorType.RATE_LIMITED
    if 400 <= status_code < 500:
        return ProviderErrorType.INVALID_REQUEST
    if status_code >= 500:
        # 5xx 一律上游可用性问题，绝不归 NETWORK：能收到状态码就说明
        # 本地网络是通的。这是本项目踩过的坑（见 UPSTREAM_UNAVAILABLE 的注释）。
        return ProviderErrorType.UPSTREAM_UNAVAILABLE
    return ProviderErrorType.UNKNOWN


def map_litellm_error(
    exc: BaseException,
    *,
    request_url: str | None,
    timeout_seconds: float,
    observed_status: int | None = None,
    observed_transport_error: BaseException | None = None,
    streaming: bool = False,
) -> ProviderError:
    """把 litellm / httpx 的异常翻译成本项目的 ProviderError。

    这是**唯一**的翻译点。litellm 的原始异常类型绝不允许向上传播：
    Agent 层只认 `providers.base` 的契约，让第三方异常泄漏进去会让
    错误处理与重试判定在将来某次 litellm 升级时静默失效。

    ## 为什么优先用 observed_status 而不是 litellm 的 status_code

    实测 litellm 的异常类型与 status_code **都不可靠**：

    | 真实情况 | litellm 报的 |
    | --- | --- |
    | anthropic 返回 403 | `APIConnectionError`，status_code=500 |
    | 响应缺字段 / 非 JSON | `APIConnectionError`，status_code=500 |
    | 本机连不上上游 | `InternalServerError`，status_code=500 |
    | openai 响应缺 choices | `InternalServerError`，status_code=500 |

    照它的说法分类，就会把鉴权失败、响应格式错误、本地网络故障全报成
    「上游 5xx」——与「把 503 报成 network」是同一类误诊，只是方向相反，
    而误诊的代价一样：用户按错误的方向排查。

    因此 `LiteLLMProvider` 自己在传输层记录**真实**的 HTTP 状态码
    （见 `_RecordingTransport`），并优先用它。判据链：

    1. 传输层就没连上（`observed_transport_error`）→ NETWORK / TIMEOUT
    2. 收到了 >= 400 的响应 → 按该状态码分类
    3. 收到了 2xx 却抛异常 → 响应体解析失败 → INVALID_RESPONSE
    4. 没有任何观测数据 → 退回按 litellm 的异常类名与状态码猜
    """
    name = type(exc).__name__
    litellm_status = getattr(exc, "status_code", None)
    if isinstance(litellm_status, str):
        try:
            litellm_status = int(litellm_status)
        except ValueError:
            litellm_status = None

    error_type: ProviderErrorType | None = None
    status_code: int | None = observed_status

    # 判据 1：传输层错误。此时根本没有 HTTP 响应，是本地网络或超时问题。
    if observed_transport_error is not None:
        if isinstance(observed_transport_error, httpx.TimeoutException):
            error_type = ProviderErrorType.TIMEOUT
        else:
            error_type = ProviderErrorType.NETWORK
        status_code = None

    # 判据 2：收到了错误状态码，按它分类。
    elif observed_status is not None and observed_status >= 400:
        error_type = _classify_by_status(observed_status)

    # 判据 3：收到 2xx 却抛异常 —— 响应到达了但解析不了。
    elif observed_status is not None:
        error_type = ProviderErrorType.INVALID_RESPONSE

    # 判据 4：没有观测数据（例如异常发生在发请求之前），退回猜。
    if error_type is None:
        error_type = _map_by_class_name(name)
        status_code = litellm_status
    if error_type is None:
        if isinstance(exc, httpx.TimeoutException):
            error_type = ProviderErrorType.TIMEOUT
        elif isinstance(exc, httpx.HTTPError):
            error_type = ProviderErrorType.NETWORK
        elif litellm_status is None:
            error_type = ProviderErrorType.UNKNOWN
        else:
            error_type = _classify_by_status(litellm_status)

    # 脱敏必须在这里做：litellm 的异常 message 常把整个请求体拼进去。
    raw_detail = getattr(exc, "message", None) or str(exc) or name
    detail = redact_error_detail(str(raw_detail))

    if error_type is ProviderErrorType.TIMEOUT and "超时" not in detail:
        detail = f"超过 {timeout_seconds:.0f} 秒；{detail}"

    template = _MESSAGE_TEMPLATES.get(error_type, _MESSAGE_TEMPLATES[ProviderErrorType.UNKNOWN])

    # 协议路径进文案：规格 25.1.1 的高频误诊场景里，用户需要一眼看到
    # 「实际请求的是哪个路径」，才能判断是不是 Base URL 多写了 /v1。
    # 只取路径，不带主机与查询参数（主机可能含凭据）。
    path = "该协议接口"
    if request_url:
        from urllib.parse import urlsplit

        path = urlsplit(request_url).path or path

    message = template.format(detail=detail, path=path)

    if streaming and error_type in (
        ProviderErrorType.TIMEOUT,
        ProviderErrorType.NETWORK,
        ProviderErrorType.UPSTREAM_UNAVAILABLE,
    ):
        # 流式中断与非流式失败的后果不同：已经吐出来的部分不会丢。
        # 用户最关心的正是这一点，所以必须说出来。
        message += "已生成的部分会保留为草稿。"

    return ProviderError(error_type, message, request_url=request_url, status_code=status_code)


def _raise_if_http_error_swallowed(
    recorder: "_RecordingTransport",
    *,
    request_url: str | None,
    timeout_seconds: float,
    streaming: bool = False,
) -> None:
    """litellm 把错误状态码吞成成功响应时，按真实状态码分类。

    实测：CrewAI 用字符串 llm 装配过一次之后，openai_compatible 的 422
    不再抛异常，而是返回没有 choices 的 ModelResponse。随后
    `_parse_response` 会把它报成「响应格式不对、请确认 Base URL」——
    用户去查协议路径，真正该改的却是请求本身。流式路径更糟：空流被当成
    「生成了空草稿」。传输层已经记下真实状态码，按它分类。
    """
    if recorder.last_status is None or recorder.last_status < 400:
        return
    raise map_litellm_error(
        RuntimeError(
            f"上游返回 HTTP {recorder.last_status}，"
            "但 litellm 没有把它作为异常抛出。"
        ),
        request_url=request_url,
        timeout_seconds=timeout_seconds,
        observed_status=recorder.last_status,
        observed_transport_error=recorder.last_error,
        streaming=streaming,
    )


# ============================================================================
# Provider
# ============================================================================


class _RecordingTransport(httpx.AsyncBaseTransport):
    """记录真实 HTTP 状态码的传输层包装。

    存在的唯一理由：litellm 的异常类型与 status_code 不足以区分
    「鉴权失败」「上游 5xx」「响应格式错误」「本地连不上」四种情况
    （见 `map_litellm_error` 的表格）。而这四种对用户意味着完全不同的动作。

    包一层传输层就能拿到真实状态码，判据从「猜 litellm 的异常语义」
    变成「看实际收到了什么」。

    只记状态码与是否发生传输层异常，**不记响应体、不记请求头** ——
    响应体可能含正文，请求头含 Authorization。

    第二个职责：把用户配的额外请求体参数（迁移 026）合并进**真正发出去的**
    JSON 请求体。放在这一层而不是交给 litellm 的 `extra_body`，是实测的结论：
    openai 家族会合并，anthropic 适配器却把它原样当成一个名叫 `extra_body`
    的字段发出去（真 Anthropic 会 400）；改放顶层又会被它按自己的参数表
    转换或丢弃（`thinking` 就被吞掉）。在发送前合并与协议、与 litellm 的
    参数表都无关，「用户填什么，上游就收到什么」才成立。
    """

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self._inner = inner
        self._extra_body = extra_body
        self.last_status: int | None = None
        self.last_error: BaseException | None = None
        self.stream_evidence = None

    def _with_extra_body(self, request: httpx.Request) -> httpx.Request:
        if not self._extra_body or request.method != "POST":
            return request
        if "json" not in request.headers.get("content-type", ""):
            return request
        try:
            body = json.loads(request.content)
        except (ValueError, httpx.RequestNotRead):
            return request
        if not isinstance(body, dict):
            return request
        # 保留字段在写入配置时已拦掉，这里不再判断覆盖；用户字段整体覆盖同名键。
        body.update(self._extra_body)
        headers = httpx.Headers(request.headers)
        headers.pop("content-length", None)
        return httpx.Request(
            request.method,
            request.url,
            headers=headers,
            content=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            extensions=request.extensions,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request = self._with_extra_body(request)
        try:
            response = await self._inner.handle_async_request(request)
        except BaseException as exc:
            self.last_error = exc
            raise
        self.last_status = response.status_code
        if self.stream_evidence is not None:
            from providers.stream_completion import ObservedStream
            response.stream = ObservedStream(response.stream, self.stream_evidence)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _empty_response_message(
    *, finish_reason: Any, reasoning: Any, max_output_tokens: int,
    usage: TokenUsage | None = None,
) -> str:
    """空正文的诊断文案：按上游给的证据区分成因，不再一律猜「内容过滤」。

    实测（2026-09-29，一个中转站上的模型）：模型默认开思考，思考 token 计入
    max_tokens；额度用完时 `content` 为空、`finish_reason=length`，全部输出都在
    `reasoning_content` 里。原文案指向内容过滤与输出上限，用户会去调提示词或
    盲目加大上限——真正该改的是关掉思考。规格 23.1：说清发生了什么、怎么做。

    上游单列了思考 Token 时再补一句实际比例（`reasoning_split_note`）。
    """
    note = reasoning_split_note(usage)
    message = _empty_response_cause(finish_reason, reasoning, max_output_tokens)
    return f"{message}{note}" if note else message


def _empty_response_cause(finish_reason: Any, reasoning: Any, max_output_tokens: int) -> str:
    """按 finish_reason 与思考内容区分空正文的成因。"""
    reasoning_chars = len(reasoning) if isinstance(reasoning, str) else 0
    if finish_reason == "length" and reasoning_chars:
        return (
            f"上游返回了空正文：输出额度（本次上限 {max_output_tokens} token）被模型的"
            f"思考过程用完了（finish_reason=length，思考内容约 {reasoning_chars} 字，"
            "正文一个字都没来得及写）。可以在该模型配置的「额外请求参数」里按服务商"
            "文档关闭思考（很多服务商用 {\"thinking\": {\"type\": \"disabled\"}}），"
            "或调大模型的输出上限。"
        )
    if finish_reason == "length":
        return (
            f"上游返回了空正文且 finish_reason=length：输出上限（本次 {max_output_tokens} "
            "token）在正文开始前就用完了。请调大该模型的输出上限；若服务商有思考模式，"
            "思考 token 通常也计入上限。"
        )
    if finish_reason == "content_filter":
        return "上游返回了空内容，finish_reason=content_filter：触发了服务商的内容过滤。"
    return (
        "上游返回了空内容"
        + (f"（finish_reason={finish_reason}）" if finish_reason else "")
        + "。可能是触发了内容过滤，或输出上限设得过小。"
    )


class LiteLLMProvider(ModelProvider):
    """用 LiteLLM 作协议层的 Provider，覆盖全部已实现的 provider_type。"""

    def __init__(
        self,
        *,
        provider_type: str,
        base_url: str,
        api_key: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        extra_body: dict[str, Any] | None = None,
        complete_via_stream: bool = False,
        structured_output_mode: str = 'json_schema',
    ) -> None:
        """
        Args:
            provider_type: `anthropic` / `openai` / `openai_compatible` / `deepseek`。
            base_url: 已由 `normalize_base_url()` 规范化的 Base URL。
                默认模式下是纯协议加主机；若用户选了逃生口，末尾会带一个
                模式标记（`/` 或 `#`），**必须原样保留**。
            api_key: 明文 Key。**只在本对象生命周期内持有**，不写库不进日志。
            transport: 测试注入 `httpx.MockTransport`，全程无网络。
            extra_body: 用户为这个模型填的额外请求体参数（迁移 026），由
                `_RecordingTransport` 在发送前合并进请求体。挂在实例上而不是
                `CompletionRequest` 上：
                Provider 本就按解析出的模型逐个构造，挂这里一处覆盖全部 15 个
                构造请求的调用点（含 CrewAI 那条路），不会漏掉某一个。
        """
        self.provider_type = provider_type
        # 不能无条件 rstrip("/")：尾斜杠在这里是「别插版本号」的模式标记，
        # 剥掉就等于把用户的显式选择静默丢弃，最终又拼回 /v1。
        self._base_url = (
            base_url if base_url.endswith(("/", "#")) else base_url.rstrip("/")
        )
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport
        self._extra_body = dict(extra_body) if extra_body else None
        self._complete_via_stream = complete_via_stream
        if structured_output_mode not in {'json_schema', 'json_object'}:
            raise ValueError('不支持的结构化输出格式。')
        if structured_output_mode == 'json_object' and provider_type in _ANTHROPIC_TYPES:
            raise ValueError('JSON Object 模式仅适用于 OpenAI 兼容协议，请选择 JSON Schema。')
        self._structured_output_mode = structured_output_mode

    # ---------- 映射结果的只读视图 ----------

    @property
    def api_base(self) -> str:
        """传给 litellm 的 api_base。"""
        return litellm_api_base(self.provider_type, self._base_url)

    @property
    def base_mode(self) -> str:
        """用户为这个 Provider 选的拼接模式。"""
        return base_url_mode(self._base_url)

    def _endpoint(self, versioned_suffix: str, bare_suffix: str) -> str:
        """按拼接模式拼一个端点。

        所有端点属性都走这一个函数，避免三种模式的判定在五个地方各写一遍
        然后慢慢长歪——那正是 `/v1/v1` 这类缺陷的温床。

        Args:
            versioned_suffix: 默认模式下要补的完整后缀，例如 `/v1/messages`。
            bare_suffix: 已知 API 根位置时要补的后缀，例如 `/messages`。
        """
        trimmed = strip_base_url_marker(self._base_url)
        mode = self.base_mode
        if mode == "exact":
            # 用户说了原样用，那就一个字符都不加。
            return trimmed
        if mode == "no_version":
            return f"{trimmed}{bare_suffix}"
        return f"{trimmed}{versioned_suffix}"

    @property
    def request_url(self) -> str:
        """本 Provider 实际会打到的完整 URL。

        错误信息里必须给出它（规格 25.1.1 第 5 条）：Base URL 多写 `/v1`
        会拼出 `/v1/v1/...` 然后被误诊成「模型不存在」，只有把实际 URL
        摆出来才能一眼看破。
        """
        if self.provider_type in _ANTHROPIC_TYPES:
            return self.messages_url
        return self.chat_url

    @property
    def models_url(self) -> str:
        """模型发现用的端点。"""
        return self._endpoint("/v1/models", "/models")

    # 以下几个 URL 属性只用于测试断言与错误信息 —— 实际请求由 LiteLLM 发出。
    # 保留它们是因为 Base URL 拼接是规格 25.1.1 点名的高频误诊来源：
    # 两边都带 /v1 会拼出 /v1/v1/messages，上游 404，然后被误报成
    # 「模型不存在」。有一组测试用这些属性钉死各种输入形式下只拼一次路径。

    @property
    def messages_url(self) -> str:
        """Anthropic Messages 端点。"""
        return self._endpoint("/v1/messages", "/messages")

    @property
    def chat_url(self) -> str:
        """OpenAI Chat Completions 端点。"""
        return self._endpoint("/v1/chat/completions", "/chat/completions")

    @property
    def embeddings_url(self) -> str:
        return self._endpoint("/v1/embeddings", "/embeddings")

    @property
    def count_tokens_url(self) -> str:
        """Anthropic 的 token 计数端点。"""
        return self._endpoint("/v1/messages/count_tokens", "/messages/count_tokens")

    def model_string(self, wire_model_id: str) -> str:
        return litellm_model_string(self.provider_type, wire_model_id)

    # ---------- litellm 调用 ----------

    def _make_client(self) -> tuple[dict[str, Any], _RecordingTransport]:
        """构造传给 litellm 的 client，并返回用于观测真实状态码的包装。

        **本项目始终自持 client**，生产与测试同一条路径。两个理由：

        1. 只有自持 client 才能包上 `_RecordingTransport` 拿到真实 HTTP
           状态码 —— 否则错误分类只能靠猜 litellm 的异常语义，那已经证明
           不可靠（见 `map_litellm_error`）。
        2. 生产与测试走同一条构造路径，测试才真的在测生产行为。
           「测试注入时才包一层」会让两条路径分叉。

        两条协议在 litellm 内部用**不同的 client 类型**，所以分开包：
        - openai 家族要 `AsyncOpenAI`（`llms/openai/openai.py` 的 `_get_openai_client`）
        - anthropic 要 `AsyncHTTPHandler`（`custom_httpx/llm_http_handler.py`）
        """
        inner = self._transport or httpx.AsyncHTTPTransport()
        recorder = _RecordingTransport(inner, extra_body=self._extra_body)
        http_client = httpx.AsyncClient(transport=recorder, timeout=self._timeout)

        if self.provider_type in _ANTHROPIC_TYPES:
            from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

            handler = AsyncHTTPHandler(timeout=self._timeout)
            # client setter 会接管外部传入的 client 并把 _owns_client 置 False，
            # 正是我们要的注入方式。
            handler.client = http_client
            return {"client": handler}, recorder

        from openai import AsyncOpenAI

        return (
            {
                "client": AsyncOpenAI(
                    api_key=self._api_key,
                    base_url=self.api_base,
                    http_client=http_client,
                    # 重试由本项目控制，SDK 层也要关掉，否则三层重试叠加。
                    max_retries=0,
                )
            },
            recorder,
        )

    def _build_kwargs(
        self, request: CompletionRequest
    ) -> tuple[dict[str, Any], _RecordingTransport]:
        """把 CompletionRequest 转成 litellm 的调用参数。"""
        messages: list[dict[str, Any]] = []
        if request.system_prompt:
            # litellm 会按目标协议自行处理 system：Anthropic 提到顶层字段，
            # OpenAI 留在 messages 里。本层不需要区分。
            messages.append({"role": "system", "content": request.system_prompt})
        messages.extend(request.messages)
        if request.response_schema is not None and self._structured_output_mode == 'json_object':
            # JSON Object 仅保证语法，完整业务契约仍交给模型并由原 Agent 严格校验。
            messages.insert(0, {'role': 'system', 'content': '仅输出一个符合以下 JSON Schema 的 JSON 对象，'
                '不要省略必填字段，不要添加解释或 Markdown：\n' + json.dumps(request.response_schema, ensure_ascii=False)})

        kwargs: dict[str, Any] = {
            "model": self.model_string(request.model_name),
            "messages": messages,
            "api_key": self._api_key,
            "api_base": self.api_base,
            "max_tokens": request.max_output_tokens,
            "timeout": self._timeout,
            # 重试由本项目按规格 17.5 控制。litellm 自带重试叠加本项目重试
            # 会让真实调用次数不可预测，按 token 计费时那是钱的问题。
            "num_retries": 0,
            # 不上报任何遥测（规格 9.8、19.4）。
            "litellm_call_id": None,
            # 采样参数不被模型接受时丢掉它，而不是让整条链失败。
            #
            # ## 为什么必须加这一条
            #
            # 实测：绑一个 litellm 内置能力表标了
            # `supports_sampling_params: false` 的模型（那次是 claude-opus-5），
            # 第一个 Agent 就 HTTP 400，整条生成链 6 秒内失败：
            #   claude-opus-5 does not support temperature=0.6.
            #   Only temperature=1 is supported.
            # 而这个 400 **是 litellm 在本地抛的**，请求根本没发出去——同一个
            # base_url 直连发 temperature=0.6 返回 200。也就是说本项目会因为
            # 第三方的一张表而拒绝一个上游明明接受的请求。
            #
            # 这与规格 25.1.1 那条教训同形：错误文案把用户指向「确认服务商
            # 支持什么」，真正该改的却是本地请求构造。
            #
            # ## 为什么丢弃是可接受的，以及代价
            #
            # 九个 Agent 的温度差异是刻意的（写手 0.9、检查器 0.1）。丢掉温度
            # 意味着检查器按模型默认值跑，确定性下降——这是真实代价，所以
            # **不能静默**：解析层会同时给出 `sampling_params_unsupported`
            # 告警（models/resolver.py），UI 必须显示。
            #
            # 只按调用传、不设 `litellm.drop_params` 全局开关：全局标志会影响
            # 同进程内所有调用方（含 CrewAI 那条路），而那条路的参数不由这里
            # 决定。作用域越小，将来出问题越容易定位。
            #
            # 丢弃范围经查证只涉及采样参数与 speed / reasoning effort / stop：
            # `response_format` 在 anthropic 适配器的支持清单里，不会被丢，
            # 所以结构化输出不受影响（Agent 全靠它，这一点必须确认过再开）。
            "drop_params": True,
        }

        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.top_p is not None:
            kwargs["top_p"] = request.top_p
        if request.response_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "agent_output",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }
            if self._structured_output_mode == 'json_object':
                kwargs['response_format'] = {'type': 'json_object'}
        # 工具清单原样透传：litellm 负责把 OpenAI function-calling 格式翻译成
        # 目标协议（Anthropic 的 `tools` 顶层字段与 `input_schema`）。
        #
        # 这里**不能**依赖 `drop_params` 兜底：那个开关丢的是采样参数，而
        # `tools` 被丢掉的后果是模型收不到工具、只能用自然语言描述它想干什么，
        # 而调用方仍然在等一个 tool_calls —— 表现为「AI 光说不做」，
        # 且没有任何报错。所以要么上游支持，要么必须显式失败。
        if request.tools:
            kwargs["tools"] = request.tools
            if request.tool_choice is not None:
                kwargs["tool_choice"] = request.tool_choice

        client_kwargs, recorder = self._make_client()
        kwargs.update(client_kwargs)
        return kwargs, recorder

    # ---------- ModelProvider 接口 ----------

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        # 惰性导入：见模块文档。import litellm 约 3.3 秒，不能压在启动路径上。
        import litellm

        url = self.request_url
        kwargs, recorder = self._build_kwargs(request)
        stream = None
        if self._complete_via_stream:
            from providers.stream_completion import AnthropicStreamEvidence, OpenAIStreamEvidence
            recorder.stream_evidence = (AnthropicStreamEvidence() if self.provider_type in _ANTHROPIC_TYPES
                else OpenAIStreamEvidence())
            kwargs.update(stream=True, stream_options={"include_usage": True})
        try:
            if self._complete_via_stream:
                stream = await litellm.acompletion(**kwargs)
                _raise_if_http_error_swallowed(recorder, request_url=url, timeout_seconds=self._timeout)
                chunks = [chunk async for chunk in stream]
                try:
                    usage = recorder.stream_evidence.verified_usage(url)
                except ProviderError as truncated:
                    _attach_partial_text(truncated, chunks, request)
                    raise
                response = litellm.stream_chunk_builder(chunks, messages=request.messages)
            else:
                response = await litellm.acompletion(**kwargs)
        except ProviderError:
            raise
        except Exception as orig:  # noqa: BLE001
            # 全部翻译成 ProviderError。这里必须 catch 宽泛的 Exception：
            # litellm 的异常层次会随版本变化，漏掉一类就会让原始异常
            # 穿透到 Agent 层，破坏 providers.base 的契约。
            raise map_litellm_error(
                orig,
                request_url=url,
                timeout_seconds=self._timeout,
                observed_status=recorder.last_status,
                observed_transport_error=recorder.last_error,
            ) from orig
        finally:
            if stream is not None:
                await stream.aclose()

        _raise_if_http_error_swallowed(
            recorder, request_url=url, timeout_seconds=self._timeout,
        )
        try:
            result = self._parse_response(response, request, url)
        except ProviderError as exc:
            if self._complete_via_stream:
                exc.usage = usage
            raise
        return replace(result, usage=usage) if self._complete_via_stream else result

    def _parse_response(
        self, response: Any, request: CompletionRequest, url: str
    ) -> CompletionResponse:
        """从 litellm 的 ModelResponse 取出正文与用量。"""
        choices = getattr(response, "choices", None)
        if not choices:
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "上游响应里没有任何候选内容，不符合预期格式。"
                "请确认 Base URL 指向的是该协议的兼容接口。",
                request_url=url,
            )

        message = getattr(choices[0], "message", None)
        text = getattr(message, "content", None) if message is not None else None
        tool_calls = _tool_calls_from(message)

        # 判据是「正文与工具调用都为空」。
        #
        # 原先只判 `not text`：模型只发工具调用、不带正文是完全正常的一轮
        # （实测 Claude 与 GPT 都这样），那会让工具循环第一轮就被自己的
        # 适配器判成「上游返回了空内容」。而错误文案指向内容过滤与输出上限，
        # 两个都不是真因——排查会从一开始就走错方向。
        # 用量先取再判空：空正文最常见的成因是思考吃满了额度，那次调用照样计费。
        # 此前判空在前，这笔用量没进 `_charge`，成本闸门与审计都少记了它。
        raw_usage = getattr(response, "usage", None)
        usage = _usage_from(raw_usage)
        finish_reason = getattr(choices[0], "finish_reason", None)
        if finish_reason == "length" and (tool_calls or getattr(message, "tool_calls", None)):
            # 截断的工具调用不交付，与两条流式汇总路径同一规则。半截参数可能恰好拼成
            # 合法 JSON，执行助手会把它当成模型真想发的调用执行。纯正文截断照常返回
            # （finish_reason 在 raw_meta 里），正文写手据此续写。
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "上游输出达到长度上限，工具调用被截断，未交付执行。可以调大该模型的输出上限后重试。",
                request_url=url,
                usage=usage if raw_usage is not None else None,
                finish_reason=finish_reason,
            )
        if not text and not tool_calls:
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                _empty_response_message(
                    finish_reason=finish_reason,
                    reasoning=getattr(message, "reasoning_content", None) if message else None,
                    max_output_tokens=request.max_output_tokens,
                    usage=usage,
                ),
                request_url=url,
                usage=usage if raw_usage is not None else None,
                finish_reason=finish_reason,
            )

        return CompletionResponse(
            # 只有工具调用时 text 为空串而不是 None：下游多数是字符串拼接，
            # None 会在离这里很远的地方炸成 TypeError。
            text=text or "",
            tool_calls=tool_calls,
            # 上游回报的 model 可能带 litellm 的前缀，剥掉后再暴露给上层，
            # 否则会把 "openai/xxx" 这种内部表示泄漏到 agent_runs 记录里。
            model_name=_strip_provider_prefix(
                getattr(response, "model", None) or request.model_name
            ),
            usage=usage,
            raw_meta={
                "provider": self.provider_type,
                "finish_reason": finish_reason,
                "response_id": getattr(response, "id", None),
            },
            reasoning_content=getattr(message, 'reasoning_content', None),
        )

    async def stream_complete(
        self,
        request: CompletionRequest,
        usage_sink: Callable[[TokenUsage], None] | None = None,
    ) -> AsyncIterator[str]:
        import litellm

        url = self.request_url
        kwargs, recorder = self._build_kwargs(request)
        kwargs["stream"] = True
        # 流式下也要拿 usage，否则 token 统计会缺失（规格 3.6）。
        kwargs["stream_options"] = {"include_usage": True}

        try:
            stream = await litellm.acompletion(**kwargs)
            _raise_if_http_error_swallowed(
                recorder, request_url=url, timeout_seconds=self._timeout,
                streaming=True,
            )
            async for chunk in stream:
                delta = _chunk_text(chunk)
                if delta:
                    yield delta
                #: usage 只在最后一个 chunk 上，且那个 chunk 通常没有文本。
                #: 原先这里只取文本、把它整个丢掉，于是流式调用往
                #: `agent_runs` 写的 tokens 恒为 0 —— 用得越多账面越便宜。
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None and usage_sink is not None:
                    usage_sink(_usage_from(chunk_usage))
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise map_litellm_error(
                exc,
                request_url=url,
                timeout_seconds=self._timeout,
                observed_status=recorder.last_status,
                observed_transport_error=recorder.last_error,
                streaming=True,
            ) from exc

    async def test_connection(self) -> dict[str, Any]:
        raise ProviderError(
            ProviderErrorType.UNKNOWN,
            "连接测试需要指定一个模型配置。请先为该 Provider 添加至少一个模型配置。",
        )

    async def test_connection_with_model(
        self, model_name: str, *, max_output_tokens: int = 16
    ) -> dict[str, Any]:
        """真发一次最小请求并断言返回体有内容（规格 25.1.1 第 4 条）。

        不能只探测主机可达：那样中转站没有该模型渠道的情况会「测试通过、
        实际生成失败」，正是本项目踩过的坑。
        """
        request = CompletionRequest(
            model_name=model_name,
            system_prompt=None,
            messages=[{"role": "user", "content": "ping"}],
            max_output_tokens=max_output_tokens,
        )

        started = time.perf_counter()
        response = await self.complete(request)
        latency_ms = int((time.perf_counter() - started) * 1000)

        return {
            "ok": True,
            "provider_type": self.provider_type,
            "latency_ms": latency_ms,
            "request_url": self.request_url,
            "model_name": response.model_name,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }

    async def embed(self, texts: list[str], *, model_name: str) -> list[list[float]]:
        """生成 embedding（规格 3.1 的 embedding 槽位）。"""
        import litellm

        url = f"{self.api_base}/embeddings"
        kwargs: dict[str, Any] = {
            "model": self.model_string(model_name),
            "input": texts,
            "api_key": self._api_key,
            "api_base": self.api_base,
            "timeout": self._timeout,
            "num_retries": 0,
        }
        client_kwargs, recorder = self._make_client()
        kwargs.update(client_kwargs)

        try:
            response = await litellm.aembedding(**kwargs)
        except Exception as exc:  # noqa: BLE001
            raise map_litellm_error(
                exc,
                request_url=url,
                timeout_seconds=self._timeout,
                observed_status=recorder.last_status,
                observed_transport_error=recorder.last_error,
            ) from exc

        data = getattr(response, "data", None)
        if not data:
            raise ProviderError(
                ProviderErrorType.INVALID_RESPONSE,
                "embedding 响应里没有向量数据。",
                request_url=url,
            )
        return [item["embedding"] for item in data]

    async def test_embedding_with_model(self, model_name: str) -> dict[str, Any]:
        """给 embedding 模型做连接测试：发 embeddings 请求，不发聊天。

        ## 为什么不能复用 `test_connection_with_model`

        那个方法固定发一次 chat completion。对 embedding 模型来说这是**发错
        了协议**：上游会回 404 或「该模型不支持 chat」，而这条错误与「模型名
        写错了」「Base URL 多带了 /v1」长得一模一样 —— 用户拿到的结论是
        「测试失败」，方向却全指错了。

        规格 25.1.1 第 4 条要求连接测试真发一次最小请求并断言响应有内容。
        这里照办，只是请求类型换成正确的那种：真发一次 embeddings，断言
        **拿到了非空向量**。只探测主机可达是不够的 —— 那样「服务活着但没
        加载这个模型」会测试通过、实际检索时才炸。

        返回里带上 `dimensions`：换 embedding 模型时维度变了必须重建索引
        （`MemoryService` 会检测到不一致），把它摆在测试结果里，用户当场就
        知道这次换模型要不要重建。
        """
        started = time.perf_counter()
        vectors = await self.embed(["ping"], model_name=model_name)
        latency_ms = int((time.perf_counter() - started) * 1000)

        first = vectors[0] if vectors else []
        if not first:
            # `embed()` 只保证 data 非空，没保证向量本身非空。空向量进了索引
            # 是「静默的坏」：写入不报错，检索永远命不中。
            raise ProviderError(
                ProviderErrorType.EMPTY_RESPONSE,
                "embedding 接口返回了空向量，无法用于检索。"
                "请确认该模型确实是嵌入模型，且服务端已加载它。",
                request_url=self.embeddings_url,
            )

        return {
            "ok": True,
            "provider_type": self.provider_type,
            "latency_ms": latency_ms,
            "request_url": f"{self.api_base}/embeddings",
            "model_name": model_name,
            "dimensions": len(first),
        }


def _attach_partial_text(
    error: ProviderError, chunks: list[Any], request: CompletionRequest
) -> None:
    """流式截断时把已生成的正文挂到异常上，供正文写手从断点续写。

    只在三件事同时成立时挂：终止原因是 `length`、用量已核实、**没有工具调用**。

    - 工具调用一律不挂：执行助手依赖「截断的工具调用不执行」，半截参数哪怕
      能拼成合法 JSON 也不是模型想发的那次调用。
    - 用量没核实不挂：续写要先记账再用这段正文，拿不到真实用量就等于让这次
      调用免费，成本闸门随之失效（规格 3.3）。
    - 仍然抛异常：不读 `partial_text` 的调用方照旧把截断当失败，行为不变。
    """
    if error.finish_reason != "length" or error.usage is None:
        return
    import litellm

    try:
        built = litellm.stream_chunk_builder(chunks, messages=request.messages)
    except Exception:  # noqa: BLE001 - 拼不出来就当没有正文，原异常照常抛出
        return
    choices = getattr(built, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    # 看原始字段而不是 `_tool_calls_from`：后者会丢掉缺 id 的条目，
    # 半截的工具调用恰恰可能缺 id，那样会被误当成「纯正文」。
    if message is None or getattr(message, "tool_calls", None):
        return
    text = getattr(message, "content", None)
    if isinstance(text, str) and text:
        error.partial_text = text


def _strip_provider_prefix(model: str) -> str:
    """剥掉 litellm 的 `<provider>/` 前缀，还原成用户配置的 wire ID。"""
    for prefix in ("anthropic/", "openai/"):
        if model.startswith(prefix):
            return model[len(prefix):]
    return model


def _usage_from(usage_obj: Any) -> TokenUsage:
    """把上游的 usage 对象读成 `TokenUsage`。

    流式与非流式共用：两条路的 usage 字段名一致，差别只在它出现在哪个
    响应对象上（非流式在响应体里，流式在最后一个 chunk 里）。抄两份的后果是
    只改一份 —— 而两条路的成本统计进的是同一张 `agent_runs`。

    读不到就是 0：这里不猜。缺 usage 的成本统计会偏低，但编一个数字会让
    偏差无从发现。
    """
    details = getattr(usage_obj, "prompt_tokens_details", None)
    cached = getattr(details, "cached_tokens", 0) if details is not None else 0
    output = int(getattr(usage_obj, "completion_tokens", 0) or 0)
    # 思考 Token 只作诊断（见 TokenUsage.reasoning_tokens）。大于总输出说明上游
    # 报得不自洽，宁可当作没报，也不让文案写出「思考占 120%」。
    completion = getattr(usage_obj, "completion_tokens_details", None)
    reasoning = getattr(completion, "reasoning_tokens", 0) if completion is not None else 0
    reasoning = int(reasoning or 0) if isinstance(reasoning, int) else 0
    return TokenUsage(
        input_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
        output_tokens=output,
        cached_tokens=int(cached or 0),
        reasoning_tokens=reasoning if 0 <= reasoning <= output else 0,
    )


def _tool_calls_from(message: Any) -> list[ToolCall]:
    """从响应消息里取出工具调用。

    ## 为什么逐个字段兜空而不是直接索引

    litellm 把各家协议归一到 OpenAI 形状，但归一得不彻底：不同上游、不同
    版本下 `function` 可能是对象也可能是 dict，`id` 偶尔缺失。这一层的职责是
    「把能用的取出来」，不是替上游校验协议。

    缺 `id` 或缺 `name` 的条目**丢弃而不是补默认值**：补一个假 call_id 会让
    结果回传时对不上号，而那种错位不报错，只让模型读到错误的数据。丢弃至少
    会让循环层看到「模型要调工具但一个都没取到」，那是可诊断的。
    """
    raw_calls = getattr(message, "tool_calls", None) if message is not None else None
    if not raw_calls:
        return []

    calls: list[ToolCall] = []
    for raw in raw_calls:
        function = getattr(raw, "function", None)
        if function is None and isinstance(raw, dict):
            function = raw.get("function")
        if function is None:
            continue

        if isinstance(function, dict):
            name = function.get("name")
            arguments = function.get("arguments")
        else:
            name = getattr(function, "name", None)
            arguments = getattr(function, "arguments", None)

        call_id = getattr(raw, "id", None)
        if call_id is None and isinstance(raw, dict):
            call_id = raw.get("id")

        if not call_id or not name:
            logger.warning(
                "上游返回的工具调用缺少 id 或名称，已丢弃该条（name=%r）。", name,
            )
            continue

        # arguments 缺失按空对象处理：无参工具（例如「列出所有角色」）本来
        # 就没有参数，上游给 None 或省略都见过。这与「丢弃缺 id 的条目」
        # 不同——空参数不会造成错位，只是这次调用没带参数。
        calls.append(
            ToolCall(
                call_id=str(call_id),
                tool_name=str(name),
                arguments=str(arguments) if arguments else "{}",
            )
        )
    return calls


def _chunk_text(chunk: Any) -> str | None:
    """从流式 chunk 里取文本增量。

    末尾只带 usage 的 chunk 没有 delta.content，正常忽略。
    """
    choices = getattr(chunk, "choices", None)
    if not choices:
        return None
    delta = getattr(choices[0], "delta", None)
    content = getattr(delta, "content", None) if delta is not None else None
    return content if isinstance(content, str) and content else None
