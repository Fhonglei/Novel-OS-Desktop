"""真实验收入口的隔离、计费与调用边界；不读取真实配置，不发网络请求。"""

from __future__ import annotations

import importlib.util
import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from providers.base import CompletionRequest, CompletionResponse, ProviderError, ProviderErrorType, TokenUsage

REPO = Path(__file__).resolve().parents[2]


def load_script(name: str):  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "e2e" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def runner():  # noqa: ANN201
    return load_script("run_configured_live")


def make_source(path: Path) -> None:
    path.mkdir()
    (path / "secrets").mkdir()
    # 只测试密文文件存在性，内容不是可用 DPAPI 数据，也不应被读取。
    (path / "secrets" / "test-ref.bin").write_bytes(b"not-a-real-secret")
    db = sqlite3.connect(path / "novel_os.db")
    try:
        db.executescript("""
            CREATE TABLE model_providers(provider_id TEXT, provider_type TEXT, base_url TEXT,
                api_key_ref TEXT, enabled INTEGER);
            CREATE TABLE model_configs(model_config_id TEXT, provider_id TEXT, model_name TEXT,
                enabled INTEGER, context_window INTEGER, max_output_tokens INTEGER,
                supports_structured INTEGER, supports_streaming INTEGER,
                price_input_per_1m REAL, price_output_per_1m REAL);
            INSERT INTO model_providers VALUES('provider', 'openai_compatible',
                'https://provider.example.com', 'test-ref', 1);
            INSERT INTO model_configs VALUES('selected', 'provider', 'fake-wire-model',
                1, 64000, 32000, 1, 0, NULL, NULL);
        """)
        db.commit()
    finally:
        db.close()


def test_read_configuration_supports_old_schema_without_writing_or_reading_secrets(runner, tmp_path, monkeypatch):
    source = tmp_path / "source"
    make_source(source)
    before = (source / "novel_os.db").read_bytes()
    original_read = Path.read_bytes

    def guarded_read(path):  # noqa: ANN001
        assert path.suffix != ".bin", "配置预检不得读取密文内容"
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    config, ref = runner.read_configuration(source, "selected")
    assert ref == "test-ref"
    assert config["model"]["wire_model_id"] == "fake-wire-model"
    # 模型填了 32000，被花费闸门夹到默认上限；默认值必须放得下默认目标字数的整章。
    assert config["model"]["max_output_tokens"] == runner.MAX_OUTPUT_TOKENS
    from utils.prose_budget import prose_token_budget
    assert runner.MAX_OUTPUT_TOKENS >= prose_token_budget(3000, 0.2).preferred_tokens
    capped, _ = runner.read_configuration(source, "selected", 9000)
    assert capped["model"]["max_output_tokens"] == 9000
    assert config["model"]["price_input_per_1m"] is None
    assert "api_key" not in json.dumps(config)
    assert (source / "novel_os.db").read_bytes() == before


def test_unknown_model_fails_without_creating_or_migrating_source(runner, tmp_path):
    source = tmp_path / "source"
    make_source(source)
    before = (source / "novel_os.db").read_bytes()
    with pytest.raises(ValueError, match="不存在"):
        runner.read_configuration(source, "missing")
    assert (source / "novel_os.db").read_bytes() == before


def test_unknown_price_and_missing_usage_are_not_reported_as_free(runner):
    config = {"model": {"price_input_per_1m": None, "price_output_per_1m": None}}
    calls = [{"chapter_number": 1, "input_tokens": 100, "output_tokens": 50}]
    assert runner.summarize_calls(calls, config)["cost_estimate"] is None
    config["model"].update(price_input_per_1m=2, price_output_per_1m=4)
    assert runner.summarize_calls(calls, config)["cost_estimate"] == 0.0004
    calls.append({"chapter_number": 2, "input_tokens": None, "output_tokens": None})
    result = runner.summarize_calls(calls, config)
    assert result["cost_estimate"] is None
    assert result["input_tokens"] is None
    assert result["usage_complete"] is False


def make_request() -> CompletionRequest:
    return CompletionRequest(model_name="fake-wire-model", system_prompt="不得落盘的提示词",
                             messages=[], max_output_tokens=32000)


@pytest.mark.asyncio
async def test_call_limit_caps_output_and_records_only_usage(runner, tmp_path):
    calls = []
    driver = SimpleNamespace(CURRENT_CHAPTER=2, CURRENT_PHASE="generation", WORK=tmp_path)
    seen = []

    class Inner:
        provider_type = "openai_compatible"

        async def complete(self, request):  # noqa: ANN001
            seen.append(request.max_output_tokens)
            return CompletionResponse(text="不得落盘的响应", model_name="fake-wire-model", usage=TokenUsage(20, 30))

    provider = runner.measured_provider_factory(driver, calls, {})(Inner())
    for _ in range(runner.MAX_CALLS):
        await provider.complete(make_request())
    with pytest.raises(RuntimeError, match="16"):
        await provider.complete(make_request())
    assert seen == [runner.MAX_OUTPUT_TOKENS] * 16
    assert len(calls) == 16
    assert calls[0]["chapter_number"] == 2
    assert calls[0]["input_tokens"] == 20
    content = (tmp_path / "live-calls.json").read_text(encoding="utf-8")
    assert "不得落盘" not in content


@pytest.mark.asyncio
async def test_upstream_failure_stops_later_calls_without_retry(runner, tmp_path):
    calls = []
    driver = SimpleNamespace(CURRENT_CHAPTER=1, CURRENT_PHASE="generation", WORK=tmp_path)
    count = 0

    class Inner:
        provider_type = "openai_compatible"

        async def complete(self, request):  # noqa: ANN001
            nonlocal count
            count += 1
            raise TimeoutError("api_key=fake-secret-do-not-leak，不应进入工件的上游文本")

    provider = runner.measured_provider_factory(driver, calls, {})(Inner())
    with pytest.raises(RuntimeError) as error:
        await provider.complete(make_request())
    assert "fake-secret" not in str(error.value)
    assert "不应进入" not in str(error.value)
    assert error.value.__suppress_context__ is True
    with pytest.raises(RuntimeError):
        await provider.complete(make_request())
    assert count == 1
    assert calls[0]["status"] == "failed"
    assert "不应进入" not in (tmp_path / "live-calls.json").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_provider_error_keeps_safe_code_and_status_without_sensitive_text(runner, tmp_path):
    calls = []
    driver = SimpleNamespace(CURRENT_CHAPTER=1, CURRENT_PHASE="generation", WORK=tmp_path)

    class Inner:
        provider_type = "openai_compatible"

        async def complete(self, request):  # noqa: ANN001
            raise ProviderError(
                ProviderErrorType.AUTH_FAILED, "api_key=fake-secret-in-message",
                status_code=401, request_url="https://fake-secret-in-url@example.com/v1?key=fake-secret",
            )

    provider = runner.measured_provider_factory(driver, calls, {})(Inner())
    with pytest.raises(RuntimeError) as error:
        await provider.complete(make_request())
    assert calls[0]["error_type"] == "ProviderError"
    assert calls[0]["provider_error_type"] == "auth_failed"
    assert calls[0]["status_code"] == 401
    assert "fake-secret" not in str(error.value)
    assert error.value.__suppress_context__ is True
    saved = (tmp_path / "live-calls.json").read_text(encoding="utf-8")
    assert "fake-secret" not in saved
    assert "request_url" not in saved
    assert "message" not in saved


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, True, "api_key=fake-secret", 99, 600])
async def test_provider_error_rejects_untrusted_code_and_invalid_status(runner, tmp_path, status):
    calls = []
    driver = SimpleNamespace(CURRENT_CHAPTER=1, CURRENT_PHASE="generation", WORK=tmp_path)

    class Inner:
        provider_type = "openai_compatible"

        async def complete(self, request):  # noqa: ANN001
            raise ProviderError("api_key=fake-secret", "fake-secret", status_code=status)

    provider = runner.measured_provider_factory(driver, calls, {})(Inner())
    with pytest.raises(RuntimeError) as error:
        await provider.complete(make_request())
    assert calls[0]["provider_error_type"] is None
    assert calls[0]["status_code"] is None
    assert "fake-secret" not in str(error.value)
    assert "fake-secret" not in (tmp_path / "live-calls.json").read_text(encoding="utf-8")


def test_live_compact_check_requires_actual_successful_three_agent_records(monkeypatch):
    driver = load_script("write_chapter")
    monkeypatch.setattr(driver, "LIVE", True)
    records = []
    client = SimpleNamespace(get=lambda _: SimpleNamespace(json=lambda: {"entries": records}))
    assert driver._compact_calls_ok(client, "job", [], planning=1) is False
    records.extend({"agent_id": name, "succeeded": True, "retry_count": 0}
                   for name in ("plot_planner", "prose_writer", "reviewer_editor"))
    assert driver._compact_calls_ok(client, "job", [], planning=1) is True
    records[-1]["retry_count"] = 1
    assert driver._compact_calls_ok(client, "job", [], planning=1) is False


def test_core_mode_never_reuses_or_deletes_existing_work_directory(monkeypatch, tmp_path):
    driver = load_script("write_chapter")
    monkeypatch.setattr(driver, "CORE_ONLY", True)
    monkeypatch.setattr(driver, "REPO", tmp_path)
    work = tmp_path / ".tmp" / "existing"
    work.mkdir(parents=True)
    marker = work / "keep.txt"
    marker.write_text("保留", encoding="utf-8")
    monkeypatch.setattr(driver, "WORK", work)
    with pytest.raises(FileExistsError):
        driver.fresh_data_dir()
    assert marker.read_text(encoding="utf-8") == "保留"


@pytest.mark.asyncio
async def test_drain_closes_new_calls_and_waits_inflight_before_restoring_factory(runner, tmp_path):
    calls = []
    entered = asyncio.Event()
    release = asyncio.Event()
    stop_started = threading.Event()
    driver = SimpleNamespace(CURRENT_CHAPTER=1, CURRENT_PHASE="postcommit", WORK=tmp_path,
                             BEFORE_STOP=None, LIVE_KEY_LOADER=object())

    def stop_resources():
        stop_started.set()
        return True

    driver.stop_resources = stop_resources

    class Inner:
        provider_type = "openai_compatible"

        async def complete(self, request):  # noqa: ANN001
            entered.set()
            await release.wait()
            return CompletionResponse(text="结果", model_name="fake", usage=TokenUsage(40, 60))

    factory = runner.measured_provider_factory(driver, calls, {})
    original = object()
    registry = SimpleNamespace(RetryingProvider=factory)
    active_call = asyncio.create_task(factory(Inner()).complete(make_request()))
    await entered.wait()
    draining = asyncio.create_task(asyncio.to_thread(runner.drain_runtime, driver, factory, registry, original))
    assert await asyncio.to_thread(stop_started.wait, 2)
    assert registry.RetryingProvider is factory
    assert not draining.done(), "在途调用未回传用量时不得结束清理"
    with pytest.raises(RuntimeError):
        await factory(Inner()).complete(make_request())
    assert len(calls) == 1
    release.set()
    await active_call
    await asyncio.wait_for(draining, timeout=2)
    assert registry.RetryingProvider is original
    assert calls[0]["input_tokens"] == 40
    assert calls[0]["status"] == "completed"
    with pytest.raises(RuntimeError):
        await factory(Inner()).complete(make_request())
    assert len(calls) == 1


def test_failed_runtime_drain_never_restores_default_factory(runner):
    order = []
    original = object()
    bounded = SimpleNamespace(close_gate=lambda: order.append("closed"),
                              wait_until_idle=lambda: order.append("idle"))
    registry = SimpleNamespace(RetryingProvider=bounded)
    driver = SimpleNamespace(stop_resources=lambda: False)
    with pytest.raises(RuntimeError, match="未确认收敛"):
        runner.drain_runtime(driver, bounded, registry, original)
    assert order == ["closed"]
    assert registry.RetryingProvider is bounded


def test_driver_cleanup_waits_for_server_and_executor_before_stopping_stub():
    driver = load_script("write_chapter")
    order = []
    resources = driver.DriverResources()

    class ServerThread:
        ident = 1
        alive = True

        def is_alive(self):
            return self.alive

        def join(self, timeout):
            assert resources.server.should_exit is True
            order.append("requests_done")
            self.alive = False

    resources.server = SimpleNamespace(should_exit=False)
    resources.client = SimpleNamespace(close=lambda: order.append("client_closed"))
    resources.server_thread = ServerThread()
    executor = SimpleNamespace(shutdown=lambda: order.append("executor_done"))
    resources.app = SimpleNamespace(state=SimpleNamespace(job_executor=executor))
    resources.listener = SimpleNamespace(close=lambda: order.append("socket_closed"))
    resources.stub_server = SimpleNamespace(shutdown=lambda: order.append("stub_stopped"),
                                            server_close=lambda: order.append("stub_requests_done"))
    resources.stop()
    assert resources.drained is True
    assert order == ["client_closed", "requests_done", "executor_done", "socket_closed", "stub_stopped", "stub_requests_done"]
    resources.stop()
    assert len(order) == 6


@pytest.mark.parametrize("fails", [False, True])
def test_driver_success_and_failure_both_close_gate_and_drain_before_summary(monkeypatch, tmp_path, fails):
    driver = load_script("write_chapter")
    order = []

    class Resources:
        drained = False

        def stop(self):
            assert not (tmp_path / "summary.json").exists()
            order.append("drained")
            self.drained = True

    def run():
        order.append("run")
        driver.PENDING_SUMMARY = {"exit_code": 0}
        if fails:
            raise RuntimeError("模拟驱动退出")
        return 0

    monkeypatch.setattr(driver, "DriverResources", Resources)
    monkeypatch.setattr(driver, "WORK", tmp_path)
    monkeypatch.setattr(driver, "BEFORE_STOP", lambda: order.append("closed"))
    monkeypatch.setattr(driver, "_run", run)
    if fails:
        with pytest.raises(RuntimeError, match="模拟驱动退出"):
            driver.main()
        assert not (tmp_path / "summary.json").exists()
    else:
        assert driver.main() == 0
        assert json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))["resources_drained"] is True
    assert order == ["run", "closed", "drained"]
