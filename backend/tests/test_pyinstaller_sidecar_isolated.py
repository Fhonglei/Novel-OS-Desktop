from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DIST_DIR = PROJECT_ROOT / ".build" / "sidecar" / "dist"
ARTIFACT_DIR = Path(os.environ.get("NOVEL_OS_SIDECAR_ARTIFACT_DIR", str(DIST_DIR)))
ARTIFACT = ARTIFACT_DIR / "novel-os-sidecar.exe"
MANIFEST = ARTIFACT_DIR / "sidecar-manifest.json"
RUN_FLAG = "NOVEL_OS_RUN_PYINSTALLER_ISOLATED"


pytestmark = pytest.mark.skipif(
    os.environ.get(RUN_FLAG) != "1",
    reason="PyInstaller 隔离 sidecar 验收只在显式构建产物后运行。",
)


def _request(url: str, token: str | None, *, method: str = "GET") -> tuple[int, dict[str, Any]]:
    headers = {"X-Novel-OS-Token": token} if token is not None else {}
    request = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _wait_for_health(url: str, token: str, process: subprocess.Popen[bytes], timeout: float = 30.0) -> tuple[int, dict[str, Any]]:
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"PyInstaller sidecar 在健康检查前退出，exit code={process.returncode}。")
        try:
            return _request(url, token)
        except urllib.error.URLError as exc:
            last_error = exc
            time.sleep(0.1)
    raise TimeoutError("PyInstaller sidecar 在握手后未在规定时间内通过健康检查。") from last_error


def _read_handshake(stdout, timeout: float = 60.0) -> dict[str, Any]:
    messages: queue.Queue[bytes] = queue.Queue(maxsize=1)

    def read_line() -> None:
        try:
            messages.put(stdout.readline(), block=False)
        except BaseException:  # noqa: BLE001 - 仅把启动管道异常传递为握手失败。
            messages.put(b"", block=False)

    thread = threading.Thread(target=read_line, daemon=True)
    thread.start()
    try:
        raw = messages.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError("等待 PyInstaller sidecar 握手超时。") from exc
    try:
        handshake = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("PyInstaller sidecar 未输出有效握手。") from exc
    if handshake.get("type") != "novel-os-sidecar-ready":
        raise RuntimeError("PyInstaller sidecar 握手类型错误。")
    return handshake


def _matching_isolated_sidecars(executable: Path, data_dir: Path) -> list[int]:
    environment = os.environ.copy()
    environment["PHASE11_EXE"] = str(executable)
    environment["PHASE11_DATA_DIR"] = str(data_dir)
    command = (
        "$items = Get-CimInstance Win32_Process -Filter \"Name = 'novel-os-sidecar.exe'\" | "
        "Where-Object { $_.ExecutablePath -eq $env:PHASE11_EXE -and $_.CommandLine -like ('*--data-dir*' + $env:PHASE11_DATA_DIR + '*') }; "
        "@($items | ForEach-Object { $_.ProcessId }) | ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        check=True,
        text=True,
        env=environment,
        timeout=15,
    )
    raw = result.stdout.strip()
    if not raw:
        return []
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else [parsed]


class IsolatedSidecar(AbstractContextManager["IsolatedSidecar"]):
    """隔离启动的测试所有者；任意退出路径都以进程树 kill + wait 收口。"""

    def __init__(self, tmp_path: Path) -> None:
        self.run_root = tmp_path / f"phase11-isolated-sidecar-{uuid.uuid4().hex}"
        self.install_dir = self.run_root / "install"
        self.data_dir = self.run_root / "data"
        self.executable: Path | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self.handshake: dict[str, Any] | None = None

    def __enter__(self) -> "IsolatedSidecar":
        if not ARTIFACT.is_file() or not MANIFEST.is_file():
            pytest.fail("缺少 PyInstaller sidecar 或 manifest；请先运行 scripts\\build-sidecar.ps1。")
        self.install_dir.mkdir(parents=True)
        self.data_dir.mkdir()
        executable = self.install_dir / ARTIFACT.name
        self.executable = executable
        shutil.copy2(ARTIFACT, executable)
        shutil.copy2(MANIFEST, self.install_dir / MANIFEST.name)
        environment = os.environ.copy()
        environment.pop("NOVEL_OS_PROJECT_ROOT", None)
        environment.pop("PYTHONPATH", None)
        environment["NOVEL_OS_DATA_DIR"] = str(self.data_dir)
        environment["CREWAI_DISABLE_TELEMETRY"] = "true"
        environment["OTEL_SDK_DISABLED"] = "true"
        environment["CREWAI_DISABLE_TRACKING"] = "true"
        self.process = subprocess.Popen(
            [str(executable), "--parent-pid", "0", "--data-dir", str(self.data_dir)],
            cwd=self.install_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
        )
        assert self.process.stdout is not None
        self.handshake = _read_handshake(self.process.stdout)
        return self

    @property
    def health_url(self) -> str:
        assert self.handshake is not None
        return f"http://{self.handshake['host']}:{self.handshake['port']}/health"

    def shutdown(self) -> None:
        process = self.process
        if process is None or process.poll() is not None or self.handshake is None:
            return
        _request(f"http://{self.handshake['host']}:{self.handshake['port']}/internal/shutdown", self.handshake["token"], method="POST")
        process.wait(timeout=15)

    def __exit__(self, exc_type, exc, traceback) -> bool:
        process = self.process
        if process is None:
            return False
        if process.poll() is None:
            try:
                self.shutdown()
            except (OSError, TimeoutError, urllib.error.URLError):
                pass
        if process.poll() is None:
            # Windows taskkill /T 覆盖 PyInstaller onefile/子进程层级，随后 wait 回收直接子进程。
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=15,
            )
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=15)
        finally:
            if process.stdout is not None:
                process.stdout.close()
        assert process.poll() is not None, "isolated sidecar 未在 cleanup 后退出"
        assert self.executable is not None
        assert _matching_isolated_sidecars(self.executable, self.data_dir) == []
        return False


def test_handshake_means_ready_without_any_retry(tmp_path: Path):
    """握手行发出后，**第一次**请求就该成功——不重试。

    ## 为什么这条不能用 `_wait_for_health`

    `_wait_for_health` 有 30 秒重试循环。它让本文件其余用例免疫于一个真实缺陷：
    握手行原先发在 `create_app()` 与端口 `listen()` **之前**，而握手的契约就是
    「就绪」（父进程读到它即视为可用）。那段窗口里夹着数据库迁移，首次启动最长。
    产品侧 `stores/sidecarStore.ts` 的 `checkHealth()` 只试一次，于是
    **测试因为重试而通过、应用不重试所以会失败**。

    所以这一条刻意复制产品的行为：读到握手，立刻发一次，不给第二次机会。

    ## 这条不 flaky

    修复后 socket 在握手之前就进入 listen，所以 connect() 必定成功——请求排在
    backlog 里等 uvicorn 来 accept。而 `create_app()`（含迁移）也已在握手前
    跑完，剩下的只是 uvicorn 自身启动，毫秒级，10 秒超时绰绰有余。
    顺序若被改回去，connect() 立刻被拒，这条确定性地红。
    """
    with IsolatedSidecar(tmp_path) as sidecar:
        handshake = sidecar.handshake
        assert handshake is not None
        assert sidecar.process is not None

        # 不 sleep、不重试。握手之后的第一个动作就是这次请求。
        status, body = _request(sidecar.health_url, handshake["token"])

        assert status == 200, (
            "握手后第一次健康检查就失败了。这说明握手行又发在「端口已 listen 且 "
            "create_app() 完成」之前——见 backend/main.py 里那段「位置要紧」的注释。"
        )
        assert body["status"] == "ok"
        # 迁移必须在握手前跑完，否则「就绪」仍然名不副实。
        assert (sidecar.data_dir / "novel_os.db").is_file(), (
            "握手时数据库还没建出来：create_app() 应当排在握手之前。"
        )
        sidecar.shutdown()


def test_isolated_pyinstaller_sidecar_handshake_health_and_cleanup(tmp_path: Path):
    with IsolatedSidecar(tmp_path) as sidecar:
        handshake = sidecar.handshake
        assert handshake is not None
        assert handshake["host"] == "127.0.0.1"
        assert isinstance(handshake["port"], int) and handshake["port"] > 0
        assert isinstance(handshake["token"], str) and len(handshake["token"]) >= 40
        assert sidecar.process is not None
        status, body = _wait_for_health(sidecar.health_url, handshake["token"], sidecar.process)
        assert status == 200
        assert body["status"] == "ok"
        assert Path(body["data_dir"]).resolve() == sidecar.data_dir.resolve()
        assert (sidecar.data_dir / "novel_os.db").is_file()
        assert _request(sidecar.health_url, None)[0] == 401
        assert _request(sidecar.health_url, "wrong-token")[0] == 403
        sidecar.shutdown()
        assert sidecar.process is not None and sidecar.process.poll() is not None


def test_isolated_pyinstaller_sidecar_cleanup_on_test_exception(tmp_path: Path):
    with pytest.raises(RuntimeError, match="模拟测试异常"):
        with IsolatedSidecar(tmp_path) as sidecar:
            assert sidecar.process is not None and sidecar.process.poll() is None
            raise RuntimeError("模拟测试异常")


def test_isolated_pyinstaller_sidecar_timeout_cleanup(tmp_path: Path):
    with pytest.raises(TimeoutError, match="模拟测试超时"):
        with IsolatedSidecar(tmp_path) as sidecar:
            assert sidecar.process is not None and sidecar.process.poll() is None
            # 模拟测试自身等待超时；__exit__ 必须仍执行进程树回收与 wait。
            raise TimeoutError("模拟测试超时")


def test_isolated_pyinstaller_sidecar_startup_failure_has_no_child(tmp_path: Path):
    broken = tmp_path / "broken-install"
    broken.mkdir()
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(
            [str(broken / "novel-os-sidecar.exe"), "--parent-pid", "0", "--data-dir", str(tmp_path / "data")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
