"""日志配置。

规格依据：第 19.3 节。
- 不记录完整 API Key，只记录尾 4 位。
- 不记录完整小说正文与完整 prompt，只记录 hash、长度、来源清单。
- 日志文件本地滚动。
"""

from __future__ import annotations

import hashlib
import logging
import logging.handlers
import sys
from pathlib import Path

LOG_FILENAME = "sidecar.log"
MAX_BYTES = 8 * 1024 * 1024  # 单文件 8 MiB
BACKUP_COUNT = 5  # 保留 5 个历史文件，总量上限约 48 MiB

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class _NonBlockingStreamHandler(logging.StreamHandler):
    """写失败或写阻塞时自我禁用的 stderr handler。

    ## 为什么必须有这一层

    实测过一个会让整个应用瘫掉的缺陷：父进程用管道接住 sidecar 的 stderr，
    读完握手行后就不再读。日志逐条累积把管道缓冲区填满（Windows 约
    4–64 KiB），下一次 `write()` **永久阻塞**——而它发生在 asyncio 的线程里，
    于是整个事件循环冻结。

    表现极具误导性：
      - `GET` 不写业务日志，一直正常；
      - 建项目、建卷、建章、保存草稿这类会写日志的请求，头几次成功，
        之后全部无响应，前端看到的是 `Failed to fetch` 之类的传输层错误。

    而且开发态完全测不出来：直接跑 uvicorn 时 stderr 连着终端，没人不读。
    2500 多个后端测试全绿也照样漏掉它。

    ## 处置原则

    滚动日志文件已经完整记录了一切，stdio 上的那一份只是开发期便利。
    便利不值得用「可能整个进程冻死」去换，所以这里的策略是：
    **一旦写 stderr 出问题，永久放弃 stderr，只留文件日志。**
    """

    def __init__(self, stream) -> None:  # noqa: ANN001 - 与父类签名一致
        super().__init__(stream)
        self._disabled = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._disabled:
            return
        super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - 父类命名
        """写失败后永久禁用自己。

        必须覆盖 `handleError` 而不是在 `emit` 外面套 `try/except`：
        `logging.StreamHandler.emit` 内部已经把异常吞掉并转交给这个方法，
        外层的 except 永远收不到。
        """
        self._disabled = True


def setup_logging(logs_dir: Path, level: str = "INFO") -> None:
    """配置根 logger：滚动文件 + 尽力而为的 stderr。

    注意 stdout 不能用于日志。stdout 被 Tauri 握手协议占用，
    写日志进去会污染那一行 JSON（见 main.py 的握手逻辑）；而且父进程读完
    握手行后就关掉了读端，之后再写就是写坏管道。

    stderr 用 `_NonBlockingStreamHandler` 包一层，理由见那个类的说明：
    父进程若用管道接 stderr 又不持续读，裸 `StreamHandler` 会把整个
    事件循环写死。
    """
    logs_dir.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # 清掉可能已有的 handler，避免重复引入时日志写两遍。
    # 必须先 close 再移除，否则文件句柄会泄漏（重复调用时尤其明显）。
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            # 关闭旧 handler 失败不应阻断日志初始化。
            pass

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    file_handler = logging.handlers.RotatingFileHandler(
        logs_dir / LOG_FILENAME,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # 打包态一律不往 stderr 写日志。
    #
    # `try/except` 挡不住这个缺陷：管道满时 `write()` 是**阻塞**而不是抛异常，
    # 永远不返回，也就永远进不了 except。所以唯一可靠的做法是不写。
    #
    # 取舍很清楚：打包后的 sidecar 由 GUI 父进程拉起，父进程没有控制台，
    # stderr 那一份日志没有任何人在看；而滚动日志文件是完整的。
    # 用「可能整个进程冻死」换一份没人看的输出，不值得。
    #
    # 开发态保留 stderr：直接跑 uvicorn 时终端一直在读，不存在这个风险，
    # 而即时看到日志对开发很有用。
    if not getattr(sys, "frozen", False):
        stderr_handler = _NonBlockingStreamHandler(sys.stderr)
        stderr_handler.setFormatter(formatter)
        root.addHandler(stderr_handler)

    _route_uvicorn_logs_to_file()


def _route_uvicorn_logs_to_file() -> None:
    """让 uvicorn 的日志汇入根 logger，从而进滚动文件。

    ## 为什么必须做这件事

    uvicorn 默认给自己的 logger 挂 `StreamHandler` 并设 `propagate=False`，
    所以它的输出**只走 stderr**。打包态我们已经不挂 stderr handler（见
    `_NonBlockingStreamHandler` 的说明），两者相加的后果是：

        未捕获异常的完整堆栈无处可去，500 变成一个没有任何线索的黑盒。

    这个副作用实测踩到过一次：一个 `/api/providers/{id}/test` 的 500 在
    日志里完全没有痕迹，只能靠反复二分猜测。可诊断性不能是修一个缺陷的代价。

    做法：摘掉 uvicorn 自带的 handler 并打开 propagate，让它的记录顺着根
    logger 落到滚动文件里。stderr 那一份该不该有由上面的 frozen 判断决定，
    这里不重复决策。
    """
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi"):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass
        logger.propagate = True


def mask_api_key(api_key: str | None) -> str:
    """把 API Key 脱敏成只剩尾 4 位（规格 19.3）。

    任何要写进日志或返回给前端的 Key 都必须先过这个函数。
    """
    if not api_key:
        return "<未配置>"
    if len(api_key) <= 4:
        # 太短的串本身就不是有效 Key，整体遮掉，不泄露长度以外的信息。
        return "*" * len(api_key)
    return "*" * (len(api_key) - 4) + api_key[-4:]


def content_digest(text: str) -> str:
    """给正文或 prompt 生成短摘要标识（规格 19.3）。

    日志里只允许出现这个值和长度，不允许出现原文。
    """
    full = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return f"sha256:{full[:16]}"


def describe_content(text: str) -> str:
    """生成可安全写入日志的内容描述：长度 + 摘要，不含原文。"""
    return f"len={len(text)} {content_digest(text)}"
