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

from providers.anthropic import AnthropicProvider
from providers.base import ModelProvider, ProviderError, ProviderErrorType
from providers.openai_compatible import OpenAICompatibleProvider
from schemas.model_config import (
    IMPLEMENTED_PROVIDER_TYPES,
    ProviderType,
    ResolvedModel,
)
from services.secret_store import SecretStore

logger = logging.getLogger("novel_os.providers.registry")

#: 走 OpenAI Chat Completions 协议的类型。协议一致，共用适配器。
_OPENAI_FAMILY = frozenset(
    {ProviderType.OPENAI, ProviderType.OPENAI_COMPATIBLE, ProviderType.DEEPSEEK}
)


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
        MissingApiKeyError: 没配 Key。
        SecretStoreError: 密文解不开（换了 Windows 用户或机器）。
    """
    provider_type = resolved.provider_type

    if provider_type not in IMPLEMENTED_PROVIDER_TYPES:
        raise UnsupportedProviderTypeError(provider_type)

    if not resolved.api_key_ref:
        raise MissingApiKeyError(resolved.provider_id)

    # 唯一的解密点。明文只在本函数栈内存在，构造完 Provider 即出作用域。
    api_key = secret_store.load_key(resolved.api_key_ref)

    # 日志只记 Provider 与配置 id，绝不记 Key（规格 19.3）。
    logger.debug(
        "构造 Provider：类型 %s，模型配置 %s",
        provider_type.value, resolved.model_config_id,
    )

    return _instantiate(
        provider_type=provider_type,
        base_url=resolved.base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )


def build_provider_for_test(
    *,
    provider_type: ProviderType,
    base_url: str,
    api_key: str,
    timeout_seconds: float = 30.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ModelProvider:
    """用明文参数直接构造，绕过 SecretStore。

    用途：用户在设置界面填了 Key 但还没保存就点「连接测试」。
    这时 Key 还没落盘，没有 ref 可用。

    这个函数**不**把 Key 存到任何地方，测完即弃。
    """
    if provider_type not in IMPLEMENTED_PROVIDER_TYPES:
        raise UnsupportedProviderTypeError(provider_type)

    return _instantiate(
        provider_type=provider_type,
        base_url=base_url,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        transport=transport,
    )


def _instantiate(
    *,
    provider_type: ProviderType,
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    transport: httpx.AsyncBaseTransport | None,
) -> ModelProvider:
    """按类型选适配器。"""
    if provider_type is ProviderType.ANTHROPIC:
        return AnthropicProvider(
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )

    if provider_type in _OPENAI_FAMILY:
        return OpenAICompatibleProvider(
            base_url=base_url,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            transport=transport,
            provider_type=provider_type.value,
        )

    # 上面两个分支已覆盖 IMPLEMENTED_PROVIDER_TYPES 的全部成员。
    # 走到这里说明枚举加了新成员但忘了加分支。
    raise UnsupportedProviderTypeError(provider_type)


async def run_connection_test(
    provider: ModelProvider, model_name: str
) -> dict[str, Any]:
    """跑一次连接测试。

    规格 25.1.1 第 4 条：必须真发一次业务请求并断言返回体里有内容，
    不能只探测主机可达。

    两个真实适配器都提供 `test_connection_with_model()`；
    Fake Provider 只有无参的 `test_connection()`。这里统一处理。
    """
    tester = getattr(provider, "test_connection_with_model", None)
    if tester is not None:
        return await tester(model_name)
    return await provider.test_connection()
