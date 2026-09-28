"""工作流产物的稳定版本标识，供生成请求与只读视图共同使用。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def blueprint_fingerprint(blueprint: dict[str, Any]) -> str:
    # 排序后序列化，避免 JSON 键顺序让同一份蓝图被误判成另一版。
    serialized = json.dumps(blueprint, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
