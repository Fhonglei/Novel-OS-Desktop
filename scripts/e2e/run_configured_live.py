"""使用明确指定的既有模型配置，执行隔离的两章真实验收。

源库只读，Key 仅在进程内由 SecretStore 解密；不复制小说，不使用环境中的旧 Key。
固定一候选、零自动修订、每个 Agent 一次尝试；最多 16 次真实模型调用。
本入口会调用付费上游。只运行 --help 或导入模块不会读取 Key 或发出请求。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from collections import Counter
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[2]
MAX_CALLS = 16
#: 单次调用的输出上限，是本入口的**花费闸门**，不是模型能力。
#:
#: 原先是 8192。2026-10-26 起正文写手按目标字数申请额度：3000 字、容差 20%
#: 申请 13574（正文约 5400 + 思考预留 8192，见 backend/utils/prose_budget.py）。
#: 夹在 8192 会把思考预留吃掉，测出来的是「被截断」而不是模型能力，白付一轮钱。
#: 16384 覆盖默认目标字数；写更长的章节用 `--max-output-tokens` 显式调高。
MAX_OUTPUT_TOKENS = 16384


def read_configuration(source_dir: Path, model_config_id: str,
                       output_cap: int = MAX_OUTPUT_TOKENS) -> tuple[dict, str]:
    """只读取选定模型及其 Provider 元数据，返回配置和未解密的引用键。"""
    source_dir = source_dir.resolve(strict=True)
    if source_dir.drive.lower() != "d:":
        raise ValueError("配置来源必须位于 D 盘。")
    database_path = source_dir / "novel_os.db"
    connection = sqlite3.connect(database_path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        identity = "model_config_identity" in tables
        options = "model_request_options" in tables
        response_options = 'model_response_options' in tables
        mode = "COALESCE(rsp.structured_output_mode, 'json_schema')" if response_options else "'json_schema'"
        transport = "COALESCE(rsp.completion_transport, 'default')" if response_options else "'default'"
        wire = "COALESCE(mi.wire_model_id, mc.model_name)" if identity else "mc.model_name"
        extra = "ro.extra_body" if options else "NULL"
        query = f"""SELECT mc.*, p.provider_type, p.base_url, p.api_key_ref,
                    p.enabled AS provider_enabled, {wire} AS selected_wire_id, {extra} AS extra_body,
                    {mode} AS structured_output_mode, {transport} AS completion_transport
                    FROM model_configs mc JOIN model_providers p ON p.provider_id=mc.provider_id
                    {'LEFT JOIN model_config_identity mi ON mi.model_config_id=mc.model_config_id' if identity else ''}
                    {'LEFT JOIN model_request_options ro ON ro.model_config_id=mc.model_config_id' if options else ''}
                    {'LEFT JOIN model_response_options rsp ON rsp.model_config_id=mc.model_config_id' if response_options else ''}
                    WHERE mc.model_config_id=?"""
        row = connection.execute(query, (model_config_id,)).fetchone()
        if row is None or not row["enabled"] or not row["provider_enabled"]:
            raise ValueError("指定模型不存在，或模型/Provider 已禁用。")
        if not row["supports_structured"]:
            raise ValueError("指定模型尚未标记支持结构化输出；请先在隔离配置来源中验证并配置。")
        ref = row["api_key_ref"]
        if not ref or Path(ref).name != ref or not (source_dir / "secrets" / f"{ref}.bin").is_file():
            raise ValueError("指定 Provider 没有可用的密钥引用。")
        parsed = urlsplit(row["base_url"])
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Base URL 不得包含凭据、查询参数或片段。")
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Base URL 必须是有效的 HTTP/HTTPS 地址。")
        configuration = {
            "provider": {"display_name": "隔离验收上游", "provider_type": row["provider_type"],
                         "base_url": row["base_url"]},
            "model": {
                "wire_model_id": row["selected_wire_id"], "display_name": "隔离验收模型",
                "context_window": row["context_window"],
                # 写进隔离库的模型上限也取这个闸门：生成前预检按它判「整章放不放得下」，
                # 与下面请求层的夹取用同一个数，两处不会判出不同结论。
                "max_output_tokens": min(row["max_output_tokens"] or output_cap, output_cap),
                "supports_structured": True, "supports_streaming": bool(row["supports_streaming"]),
                'structured_output_mode': row['structured_output_mode'],
                'completion_transport': row['completion_transport'],
                "price_input_per_1m": row["price_input_per_1m"],
                "price_output_per_1m": row["price_output_per_1m"],
                "extra_body": json.loads(row["extra_body"]) if row["extra_body"] else None,
            },
        }
        return configuration, ref
    finally:
        connection.close()


def summarize_calls(calls: list[dict], configuration: dict) -> dict:
    """缺失 usage 或价格时保留未知，不能把账面零当成免费。"""
    known = all(call.get("input_tokens") is not None and call.get("output_tokens") is not None for call in calls)
    input_tokens = sum(call["input_tokens"] for call in calls) if known else None
    output_tokens = sum(call["output_tokens"] for call in calls) if known else None
    prices = configuration["model"]
    cost = None
    if known and prices.get("price_input_per_1m") is not None and prices.get("price_output_per_1m") is not None:
        cost = (input_tokens * prices["price_input_per_1m"] + output_tokens * prices["price_output_per_1m"]) / 1_000_000
    return {"model_call_count": len(calls), "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cost_estimate": cost, "usage_complete": known,
            "calls_by_chapter": dict(Counter(str(call["chapter_number"]) for call in calls))}


def measured_provider_factory(driver, calls: list[dict], configuration: dict,  # noqa: ANN001
                              output_cap: int = MAX_OUTPUT_TOKENS):
    """仅改变隔离验收的重试与计量，不替换上游响应或业务逻辑。"""
    from providers.base import ProviderError, ProviderErrorType
    from providers.retrying import RetryingProvider

    lock = threading.Lock()
    idle = threading.Condition(lock)
    failed = threading.Event()
    closed = threading.Event()
    active = 0

    class MeasuredProvider(RetryingProvider):
        def __init__(self, inner):  # noqa: ANN001
            super().__init__(inner, max_retries=0)

        @classmethod
        def close_gate(cls) -> None:
            with lock:
                closed.set()

        @classmethod
        def wait_until_idle(cls) -> None:
            with idle:
                while active:
                    idle.wait(timeout=1)

        async def complete(self, request):  # noqa: ANN001
            nonlocal active
            with lock:
                if closed.is_set() or failed.is_set() or len(calls) >= MAX_CALLS:
                    raise RuntimeError("真实验收已遇上游失败或达到 16 次调用上限，停止后续请求。")
                record = {"call_number": len(calls) + 1, "chapter_number": driver.CURRENT_CHAPTER,
                          "phase": driver.CURRENT_PHASE, "schema": (request.response_schema or {}).get("title"),
                          "input_tokens": None, "output_tokens": None, "cached_tokens": None,
                          "status": "running", "elapsed_seconds": None}
                calls.append(record)
                active += 1
            started = time.monotonic()
            try:
                request = replace(request, max_output_tokens=min(request.max_output_tokens, output_cap))
                result = await self.inner.complete(request)
                usage = result.usage
                # 适配器在缺 usage 时填零；真实非空请求不应把这种零当作已知用量。
                if usage.input_tokens or usage.output_tokens:
                    record.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                                  cached_tokens=usage.cached_tokens)
                record["status"] = "completed"
                return result
            except Exception as error:
                failed.set()
                record.update(status="failed", error_type=type(error).__name__)
                if isinstance(error, ProviderError):
                    # 只保留项目枚举与合法整数，不读取可能回显凭据的异常正文/URL。
                    record["provider_error_type"] = (
                        error.error_type.value if isinstance(error.error_type, ProviderErrorType) else None
                    )
                    record["status_code"] = (
                        error.status_code if type(error.status_code) is int and 100 <= error.status_code <= 599 else None
                    )
                # 第三方异常可能带裸 Key；业务层也会持久化错误，不能只清理工件。
                raise RuntimeError(f"真实模型调用失败，错误类别：{type(error).__name__}。已停止后续调用。") from None
            finally:
                with idle:
                    try:
                        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
                        # 后处理可能并行完成，串行写证据防止多个线程互相截断文件。
                        # 从不写请求或响应正文，意外退出仍能知道已经发起哪些调用。
                        (driver.WORK / "live-calls.json").write_text(json.dumps(calls, ensure_ascii=False, indent=2), encoding="utf-8")
                    finally:
                        active -= 1
                        idle.notify_all()

        async def stream_complete(self, request, usage_sink=None):  # noqa: ANN001
            # 核心两章链使用非流式结构化输出；拒绝意外扩展，避免漏记额外调用。
            raise RuntimeError("小规模真实验收不包含流式聊天调用。")
            yield ""  # pragma: no cover - 保持异步生成器接口。

    return MeasuredProvider


def collect_chapters(work: Path, configuration: dict) -> list[dict]:
    """只读隔离库收集稿件与审计；源库从不进入这条路径。"""
    db_path = work / "novel_os.db"
    if not db_path.is_file():
        return []
    connection = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        result = []
        rows = connection.execute("SELECT chapter_id, chapter_number, status, content, draft_content FROM chapters ORDER BY chapter_number")
        for row in rows:
            body = row["draft_content"] if row["draft_content"] is not None else row["content"] or ""
            filename = f"chapter-{row['chapter_number']:02d}.md"
            (work / filename).write_text(body, encoding="utf-8")
            result.append({"chapter_id": row["chapter_id"], "chapter_number": row["chapter_number"],
                           "status": row["status"], "body_characters": len(body), "manuscript": filename})
        return result
    finally:
        connection.close()


def drain_runtime(driver, bounded_factory, registry, original_factory) -> None:  # noqa: ANN001
    """闸门关闭且请求/工作流和所有计量调用结束后，才允许恢复默认工厂。"""
    bounded_factory.close_gate()
    if not driver.stop_resources():
        raise RuntimeError("隔离运行时未确认收敛。")
    bounded_factory.wait_until_idle()
    registry.RetryingProvider = original_factory
    driver.BEFORE_STOP = None
    driver.LIVE_KEY_LOADER = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-data-dir", required=True, type=Path, help="仅供读取指定模型配置和密钥的 D 盘目录")
    parser.add_argument("--model-config-id", required=True, help="明确指定已配置模型的 ID")
    parser.add_argument("--max-output-tokens", type=int, default=MAX_OUTPUT_TOKENS,
                        help=f"单次调用输出上限（花费闸门），默认 {MAX_OUTPUT_TOKENS}；不会超过模型自己填的上限")
    args = parser.parse_args(argv)
    if args.max_output_tokens <= 0:
        parser.error("--max-output-tokens 必须是正整数。")
    source = args.source_data_dir.resolve(strict=True)
    configuration, key_ref = read_configuration(source, args.model_config_id, args.max_output_tokens)
    # 只认显式配置来源；不让旧会话中的 live/续跑/Key 变量改变这次验收范围。
    for name in list(os.environ):
        if name.startswith("NOVEL_OS_E2E_"):
            os.environ.pop(name, None)
    sys.path.insert(0, str(REPO / "backend"))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import write_chapter as driver
    from providers import registry
    from services.secret_store import SecretStore

    work = REPO / ".tmp" / f"live-two-chapters-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    if work.exists() or work.resolve() == source:
        raise ValueError("验收目录必须是全新目录，且不能与配置来源相同。")
    driver.LIVE = True
    driver.CORE_ONLY = True
    driver.TOTAL_CHAPTERS = 2
    driver.RESUME = False
    driver.WORK = work
    driver.CURRENT_CHAPTER = 1
    driver.CURRENT_PHASE = "generation"
    driver.LIVE_CONFIGURATION = configuration
    secrets_dir = source / "secrets"
    if not secrets_dir.is_dir():
        raise ValueError("配置来源的密钥目录不存在。")
    # 构造时目录已存在，load_key 只读密文；明文立即交给本机 Provider 创建接口。
    driver.LIVE_KEY_LOADER = lambda: SecretStore(secrets_dir).load_key(key_ref)
    for name in ("CREWAI_DISABLE_TELEMETRY", "OTEL_SDK_DISABLED"):
        os.environ[name] = "true"
    calls: list[dict] = []
    original_factory = registry.RetryingProvider
    bounded_factory = measured_provider_factory(driver, calls, configuration, args.max_output_tokens)
    registry.RetryingProvider = bounded_factory
    driver.BEFORE_STOP = bounded_factory.close_gate
    started = time.monotonic()
    exit_code = 1
    failure_type = None
    print(f"隔离两章验收：{work}；每次输出最多 {args.max_output_tokens} token，总调用最多 {MAX_CALLS} 次。")
    try:
        exit_code = driver.main()
    except (Exception, SystemExit) as error:
        # 不回显任意第三方异常文本；错误类别和逐次调用状态足以定位失败阶段。
        failure_type = type(error).__name__
        print(f"真实验收未完成，错误类别：{failure_type}。不自动重跑。")
    finally:
        # 即使 _run 在 HTTP 超时/异常处退出，新构造的 Provider 仍必须共用关闭的闸门。
        bounded_factory.close_gate()
        drained = False
        try:
            drain_runtime(driver, bounded_factory, registry, original_factory)
            drained = True
        except Exception as error:
            exit_code = 1
            failure_type = type(error).__name__
            print("隔离服务尚未确认收敛；保持调用闸门关闭，不恢复默认重试，不写最终用量。")
        if work.is_dir() and not drained:
            (work / "live-incomplete.json").write_text(json.dumps({
                "live": True, "exit_code": 1, "resources_drained": False,
                "failure_type": failure_type, "usage": None,
                "message": "隔离服务尚未确认收敛，live-calls.json 仅为过程记录。",
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        if work.is_dir() and drained:
            report = {"live": True, "scope": "two_chapter_core", "exit_code": exit_code,
                      "resources_drained": True, "usage_finalized": True,
                      "failure_type": failure_type, "elapsed_seconds": round(time.monotonic() - started, 3),
                      "model_config_id": args.model_config_id,
                      "wire_model_id": configuration["model"]["wire_model_id"],
                      "candidate_count": 1, "revision_max_rounds": 0, "agent_max_attempts": 1,
                      "provider_retries": 0, "max_model_calls": MAX_CALLS,
                      "max_output_tokens": configuration["model"]["max_output_tokens"],
                      "chat_checked": False, "embedding": "local_stub",
                      "compact_workflow_ok": len(driver.COMPACT_CHECKS) == 2 and all(driver.COMPACT_CHECKS),
                      "generation_jobs": driver.CHAPTER_RESULTS,
                      "usage": summarize_calls(calls, configuration), "calls": calls}
            try:
                report["chapters"] = collect_chapters(work, configuration)
            except sqlite3.Error:
                report["chapters"] = []
                report["artifact_error"] = "隔离数据库尚未完整初始化，未读取稿件。"
            (work / "live-summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"真实验收报告：{work / 'live-summary.json'}（退出码 {exit_code}）")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
