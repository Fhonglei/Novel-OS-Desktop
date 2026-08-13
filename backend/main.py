# ============================================================================
# 遥测关闭：必须是本文件最前面的可执行代码，早于任何 crewai / opentelemetry 导入。
#
# 规格依据：第 9.8 节。CrewAI 内置 OpenTelemetry 上报，默认开启，
# 上报地址 https://telemetry.crewai.com:4319/v1/traces。
# 判定逻辑位于 vendor 源码 crewai_core/telemetry.py:222-227，
# 读取 OTEL_SDK_DISABLED / CREWAI_DISABLE_TELEMETRY / CREWAI_DISABLE_TRACKING，
# 任一为 "true" 即禁用。这里三个都设，不留缝隙。
#
# 为什么必须在导入之前：telemetry.py 在模块导入期就会构造 provider 与
# BatchSpanProcessor。等 import 完再设环境变量已经晚了。
#
# 本项目承诺数据不出本机，这不是可选项。
# ============================================================================
import os

os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_DISABLE_TRACKING"] = "true"

# 同时确保不启用 LangSmith / LangChain 云端追踪（规格 9.8）。
# 外部环境可能已经设过，这里主动清除，避免开发机上误开云端上报。
for _trace_var in (
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "LANGCHAIN_ENDPOINT",
    "LANGSMITH_ENDPOINT",
):
    os.environ.pop(_trace_var, None)

# --- 以上是遥测硬关闭，以下才允许其他导入 ---

import argparse
import json
import logging
import secrets
import socket
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from api.health import build_health_router
from utils.auth import LaunchTokenMiddleware
from utils.logging_setup import setup_logging
from utils.paths import RuntimePaths

logger = logging.getLogger("novel_os.main")

APP_VERSION = "0.1.0-phase0"


def pick_free_port() -> int:
    """向系统申请一个空闲端口。

    规格 19.2 要求端口随机分配，不使用固定端口。做法是绑定到 0 号端口让
    操作系统挑一个空闲的，读出来再立刻释放，交给 uvicorn 复用。

    这中间存在极小的竞争窗口（释放到 uvicorn 重新绑定之间），单机自用场景
    可以接受；uvicorn 若绑定失败会直接报错退出，不会静默降级到其他端口。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def generate_launch_token() -> str:
    """生成高熵启动令牌（规格 19.2）。

    32 字节 urlsafe 随机串，约 256 位熵。每次启动重新生成，不落盘持久化，
    仅通过 stdout 的握手行交给 Tauri 父进程。
    """
    return secrets.token_urlsafe(32)


def create_app(launch_token: str, paths: RuntimePaths) -> FastAPI:
    """组装 FastAPI 应用。

    Phase 1 起在 lifespan 中打开数据库并跑迁移。
    后续 Phase 的路由在这里逐步注册。
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 打开 SQLite 并升级到最新 schema（规格 21.1 第 3 项）。
        # 迁移失败必须阻止启动：带着不完整的 schema 运行会在写入时
        # 报出难以定位的错误，不如在这里直接失败并给出明确原因。
        from database.migrations.runner import get_current_version, init_database
        from services.secret_store import SecretStore

        logger.info("正在打开数据库 %s", paths.db_path)
        database = init_database(paths.db_path)
        app.state.db = database
        logger.info(
            "数据库就绪，schema 版本 %s，数据目录 %s",
            get_current_version(database),
            paths.data_dir,
        )

        # DPAPI 密钥存储（规格 19.1、25.1）。密文落 Data\secrets\。
        # SecretStore 的构造函数会校验目录不在 %APPDATA% 之下，
        # 路径配错时启动即失败，而不是悄悄把密钥写到 C 盘。
        app.state.secret_store = SecretStore(paths.secrets_dir)
        logger.info("密钥存储就绪，目录 %s", paths.secrets_dir)

        try:
            yield
        finally:
            logger.info("sidecar 正在退出，关闭数据库")
            # 关闭前把 WAL 合并回主库，保证下次备份拿到的是完整文件。
            try:
                database.checkpoint_wal()
            except Exception as exc:  # noqa: BLE001
                logger.warning("退出前合并 WAL 失败：%s", exc)
            database.close()

    app = FastAPI(
        title="Novel OS Desktop Sidecar",
        version=APP_VERSION,
        lifespan=lifespan,
        # 自用桌面应用，不需要对外的交互式文档端点。
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    # 令牌校验中间件必须最先注册，保证覆盖所有后续路由（规格 19.2）。
    app.add_middleware(LaunchTokenMiddleware, launch_token=launch_token)

    app.include_router(build_health_router(version=APP_VERSION, paths=paths))

    # 模型配置路由（规格 26.1 的 12 个接口）。Phase 2 起注册。
    from api.models_router import build_models_router

    app.include_router(build_models_router())

    # Lorebook 与 ContextPacket（规格 26.3、11.3）。Phase 4 起注册。
    #
    # 必须在 projects_router 之前注册：本路由有
    # `/api/chapters/{chapter_id}/context`，projects_router 有
    # `/api/chapters/{chapter_id}`。两者段数不同不会冲突，
    # 但 `/api/context-packets/{id}` 与 `/api/context-budget` 段数相同，
    # 前者带路径参数、后者是字面量——Starlette 按注册顺序匹配，
    # 同一路由内的声明顺序已保证字面量在前。
    from api.context_router import build_context_router

    app.include_router(build_context_router())

    # 项目、卷、章节与全文检索（规格 26.2）。Phase 3 起注册。
    #
    # 注册顺序有讲究：projects_router 里有 `/api/projects/{project_id}`，
    # bible_router 里有 `/api/projects/{project_id}/bible` 等更长的路径。
    # Starlette 按注册顺序逐个匹配，但两者路径段数不同，不会互相遮蔽。
    # 真正需要注意的是同段数路径的先后，本阶段没有这种冲突。
    from api.projects_router import build_projects_router

    app.include_router(build_projects_router())

    # Story Bible 16 类资产与提案流程（规格 26.3）。Phase 3 起注册。
    from api.bible_router import build_bible_router

    app.include_router(build_bible_router())

    return app


def start_parent_watchdog(parent_pid: int, timeout_seconds: float = 5.0) -> None:
    """监视父进程（Tauri）。父进程消失后自行退出，避免僵尸进程。

    规格 19.2 要求「进程随主窗口退出而终止，不留僵尸进程」。
    Tauri 侧退出时会主动 kill sidecar，这个看门狗是第二道保险：
    覆盖 Tauri 自身被强杀、来不及清理子进程的情况。

    做法：轮询父进程是否存活。Windows 上用 OpenProcess 查询退出码，
    比 os.kill(pid, 0) 更可靠（后者在 Windows 上语义不一致）。
    """
    if parent_pid <= 0:
        return

    def _watch() -> None:
        while True:
            time.sleep(1.0)
            if not _process_alive(parent_pid):
                logger.warning("父进程 %s 已退出，sidecar 将在 %.1f 秒内终止", parent_pid, timeout_seconds)
                time.sleep(timeout_seconds)
                # 用 os._exit 而不是 sys.exit：这是守护线程，
                # sys.exit 只会结束当前线程，进程仍然挂着。
                os._exit(0)

    thread = threading.Thread(target=_watch, name="parent-watchdog", daemon=True)
    thread.start()


def _process_alive(pid: int) -> bool:
    """判断给定 pid 的进程是否存活。"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError):
            return False
        return True


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="novel-os-sidecar",
        description="Novel OS Desktop 的 Python 后端 sidecar",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=0,
        help="Tauri 父进程 PID。给定时启用看门狗，父进程退出后自动终止。",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="运行数据根目录。默认读环境变量 NOVEL_OS_DATA_DIR。",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        help="日志级别，默认 INFO。",
    )
    args = parser.parse_args()

    paths = RuntimePaths.resolve(args.data_dir)
    setup_logging(paths.logs_dir, level=args.log_level)

    port = pick_free_port()
    launch_token = generate_launch_token()

    # 与 Tauri 的握手：把端口与令牌用一行 JSON 写到 stdout。
    # 父进程按行读取，遇到 type == "novel-os-sidecar-ready" 即视为就绪。
    # 令牌只走 stdout 管道，不写文件、不进日志、不进命令行参数
    # （命令行参数在 Windows 上可被其他进程通过 WMI 读到）。
    handshake = {
        "type": "novel-os-sidecar-ready",
        "version": APP_VERSION,
        "host": "127.0.0.1",
        "port": port,
        "token": launch_token,
        "pid": os.getpid(),
    }
    sys.stdout.write(json.dumps(handshake, ensure_ascii=False) + "\n")
    sys.stdout.flush()

    logger.info("sidecar 监听 127.0.0.1:%s（令牌已通过 stdout 交给父进程）", port)

    start_parent_watchdog(args.parent_pid)

    app = create_app(launch_token=launch_token, paths=paths)

    config = uvicorn.Config(
        app,
        # 只监听回环地址（规格 19.2）。不要改成 0.0.0.0，
        # 那会把后端暴露到局域网。
        host="127.0.0.1",
        port=port,
        log_level=args.log_level.lower(),
        access_log=False,
        # 自用单实例，不需要多 worker。
        workers=1,
    )
    server = uvicorn.Server(config)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
