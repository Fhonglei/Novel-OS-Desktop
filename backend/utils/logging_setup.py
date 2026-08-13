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


def setup_logging(logs_dir: Path, level: str = "INFO") -> None:
    """配置根 logger：滚动文件 + stderr。

    注意 stdout 不能用于日志。stdout 被 Tauri 握手协议占用，
    写日志进去会污染那一行 JSON（见 main.py 的握手逻辑）。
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

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    root.addHandler(stderr_handler)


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
