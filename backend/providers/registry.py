"""Provider 实例工厂。

规格依据：第 3 章（Provider 类型）、第 9.5 节（所有模型调用必须经过本项目
自己的 Model Provider Adapter）、第 19.1 节（前端不得持有明文 Key）。

## 唯一的解密点

所有 Provider 实例都必须经这里构造。好处是**明文 Key 的解密只在此处发生**：
上层代码（Agent、工作流节点、API 路由）拿到的是已构造好的 Provider 实例，
接触不到明文 Key。

`transport` 参数是统一的测试注入口：传 `httpx.MockTransport` 即可全程无网络
（规格 24.1：CI 与本地测试不得依赖真实 API Key）。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from providers.base import (
    LOCAL_PLACEHOLDER_KEY,
    ModelProvider,
    is_loopback_base_url,
)
from providers.litellm_provider import LiteLLMProvider
from providers.retrying import RetryingProvider
from schemas.model_config import (
    IMPLEMENTED_PROVIDER_TYPES,
    ModelConfig,
    ProviderType,
    ResolvedModel,
)
from services.secret_store import SecretStore

logger = logging.getLogger("novel_os.providers.registry")

class UnsupportedProviderTypeError(RuntimeError):
    """选了尚未实现适配器的 Provider 类型。

    规格第 3 章把 `local` 与 `custom` 列为「预留」。枚举里有，但没有实现——
    用户选了要给明确的中文提示，不能静默失败（规格 23.1）。
    """

    def __init__(self, provider_type: ProviderType) -> None:
        self.provider_type = provider_type
        supported = "、".join(sorted(t.value for t in IMPLEMENTED_PROVIDER_TYPES))
        super().__init__(
            f"Provider 类型 {provider_type.value} 尚未实现适配器。"
            f"当前支持：{supported}。"
        )


class MissingApiKeyError(RuntimeError):
    """Provider 没配 API Key。"""

    def __init__(self, provider_id: str) -> None:
        self.provider_id = provider_id
        super().__init__(
            f"Provider {provider_id} 尚未配置 API Key，无法发起模型调用。"
            "请到「设置 → 模型设置」中填写该 Provider 的 API Key。"
            "本机地址（127.0.0.1 / localhost）的无鉴权服务可以留空。"
        )


class UnsupportedProbeError(RuntimeError):
    """这个 Provider 实现不支持所要求的探测方式。

    只会在 Fake Provider 上出现（它没有 embedding 能力）。真实适配器两种
    探针都有。刻意抛错而不是回退到聊天探针：一个「通过」如果没测到真正要用
    的接口，比失败更有害。
    """

    def __init__(self, probe: str) -> None:
        self.probe = probe
        super().__init__(
            f"当前 Provider 实现不支持 {probe} 类型的连接测试。"
        )


def build_provider(
    resolved: ResolvedModel,
    secret_store: SecretStore,
    *,
    timeout_seconds: float = 120.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ModelProvider:
    """按解析结果构造 Provider 实例。

    Args:
        resolved: `ModelResolver.resolve()` 的产物，含 Provider 类型、
            Base URL 与密钥引用键。
        secret_store: 用于解密 Key。
        transport: 测试注入 `httpx.MockTransport`。生产传 None。

    Raises:
        UnsupportedProviderTypeError: 类型尚未实现。
        MissingApiKeyError: 没配 Key，且地址不是本机回环。
        SecretStoreError: 密文解不开（换了 Windows 用户或机器）。
    """
    provider_type = resolved.provider_type

    if provider_type not in IMPLEMENTED_PROVIDER_TYPES:
        raise UnsupportedProviderTypeError(provider_type)

    if resolved.api_key_ref:
        # 唯一的解密点。明文只在本函数栈内存在，构造完 Provider 即出作用域。
        api_key = secret_store.load_key(resolved.api_key_ref)
    elif is_loopback_base_url(resolved.base_url):
        # 本机端点（Ollama / llama.cpp / LM Studio 之类）不需要凭据。
        # 判据是**地址**而不是「用户填没填」：远端少了 Key 依旧要拦住，
        # 否则错误会变成上游 401，而 401 在用户眼里跟「模型名写错了」
        # 长得一样。详见 `is_loopback_base_url` 的注释。
        api_key = LOCAL_PLACEHOLDER_KEY
    else:
        raise MissingApiKeyError(resolved.provider_id)

    # 日志只记 Provider 与配置 id，绝不记 Key（规格 19.3）。
    logger.debug(
        "构造 Provider：类型 %s，模型配置 %s",
        provider_type.value, resolved.model_config_id,
    )

    inner = _instantiate(
        provider_type=provider_type,
        base_url=resolved.base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        transport=transport,
        extra_body=resolved.extra_body,
        complete_via_stream=(getattr(resolved, 'completion_transport', 'default') == 'stream'
            or (provider_type is ProviderType.ANTHROPIC and resolved.supports_streaming)),
        structured_output_mode=getattr(resolved, 'structured_output_mode', 'json_schema'),
    )
    # 瞬时错误重试（规格 17.5）。包在这里而不是 `_instantiate` 里：
    # `build_provider_for_test()` 走的是同一个 `_instantiate`，而连接测试
    # 不该重试——它要报告的是「现在通不通」，重试会把限流中的配置显示成正常。
    #
    # 只有生产调用路径经过本函数，所以这一层的作用域恰好正确。
    from services.workspace_budget import budget_for_invocation
    return budget_for_invocation(RetryingProvider(inner), resolved)


def build_provider_for_test(
    *,
    provider_type: ProviderType,
    base_url: str,
    api_key: str,
    timeout_seconds: float = 30.0,
    transport: httpx.AsyncBaseTransport | None = None,
    extra_body: dict[str, Any] | None = None,
    probe_model: ModelConfig | None = None,
) -> ModelProvider:
    """用明文参数直接构造，绕过 SecretStore。

    用途：用户在设置界面填了 Key 但还没保存就点「连接测试」。
    这时 Key 还没落盘，没有 ref 可用。

    这个函数**不**把 Key 存到任何地方，测完即弃。
    """
    if provider_type not in IMPLEMENTED_PROVIDER_TYPES:
        raise UnsupportedProviderTypeError(provider_type)

    inner = _instantiate(
        provider_type=provider_type,
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        transport=transport,
        extra_body=extra_body,
        complete_via_stream=bool(probe_model and (probe_model.completion_transport == 'stream'
            or (provider_type is ProviderType.ANTHROPIC and probe_model.supports_streaming))),
        structured_output_mode=probe_model.structured_output_mode if probe_model else 'json_schema',
    )
    # 助手触发的显式探测同样要计费；界面独立调用没有 invocation，保持原行为。
    from services.workspace_budget import budget_for_invocation
    return budget_for_invocation(inner, probe_model)


def _instantiate(
    *,
    provider_type: ProviderType,
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
    extra_body: dict[str, Any] | None = None,
    complete_via_stream: bool = False,
    structured_output_mode: str = 'json_schema',
) -> ModelProvider:
    """构造 Provider 实例。

    全部类型都走 `LiteLLMProvider`：协议差异由 LiteLLM 消化，本项目只保留
    错误分类、脱敏与 URL 记录。原先的 `anthropic.py` 与
    `openai_compatible.py` 已删除。

    仍然保留这一层而不是让调用方直接 new：类型白名单校验与「未实现类型给
    明确中文提示」的语义（规格 23.1）挂在这里。
    """
    if provider_type not in IMPLEMENTED_PROVIDER_TYPES:
        # local / custom 是规格里的预留项，枚举里有但没有协议映射。
        raise UnsupportedProviderTypeError(provider_type)

    return LiteLLMProvider(
        provider_type=provider_type.value,
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        transport=transport,
        extra_body=extra_body,
        complete_via_stream=complete_via_stream,
        structured_output_mode=structured_output_mode,
    )


async def run_connection_test(
    provider: ModelProvider, model_name: str, *, probe: str = "chat"
) -> dict[str, Any]:
    """跑一次连接测试。

    规格 25.1.1 第 4 条：必须真发一次业务请求并断言返回体里有内容，
    不能只探测主机可达。

    Args:
        probe: 发哪种请求。`"chat"` 发一次最小 completion；`"embed"` 发一次
            embeddings 并断言向量非空。**这个参数不是可选的润色** —— 拿聊天
            请求去测 embedding 模型，上游回的 404 与「模型名写错」无法区分，
            用户会照着错的方向排查。

    两个真实适配器都提供 `test_connection_with_model()`；
    Fake Provider 只有无参的 `test_connection()`。这里统一处理。
    """
    if probe == "embed":
        embed_tester = getattr(provider, "test_embedding_with_model", None)
        if embed_tester is not None:
            return await embed_tester(model_name)
        # 拿不到 embedding 探针时**不降级去发聊天请求**：那会给出一个
        # 与实际用途无关的「通过」，比失败更糟（规格 3.2：不静默降级）。
        raise UnsupportedProbeError(probe)

    tester = getattr(provider, "test_connection_with_model", None)
    if tester is not None:
        return await tester(model_name)
    return await provider.test_connection()
