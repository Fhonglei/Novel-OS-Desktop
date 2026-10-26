"""显式操作目录。扫描只报告漂移，不能把新接口自动提升为模型权限。"""

import json
import re
from pathlib import Path
from typing import Any

from schemas.workspace_operations import WorkspaceOperation


CATALOG_PATH = Path(__file__).with_name("workspace_operations.json")
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class WorkspaceOperationCatalog:
    def __init__(self, spec: dict[str, Any], *, definitions: list[WorkspaceOperation] | None = None):
        definitions = definitions if definitions is not None else [
            WorkspaceOperation.model_validate(row)
            for row in json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        ]
        self.registered = {item.route: item for item in definitions}
        self.by_key = {item.operation_key: item for item in definitions}
        if len(self.registered) != len(definitions) or len(self.by_key) != len(definitions):
            raise ValueError("工作台注册表的操作键或路由重复，请修正后重试。")
        self.actual = {
            f"{method.upper()} {path}": detail
            for path, methods in spec.get("paths", {}).items() if path.startswith("/api/")
            for method, detail in methods.items() if method.upper() in HTTP_METHODS
        }
        self.available = {route: item for route, item in self.registered.items() if route in self.actual}

    def resolve(self, value: str) -> WorkspaceOperation:
        item = self.available.get(value) or self.by_key.get(value)
        if item is None or item.route not in self.actual:
            raise ValueError("未知功能或功能尚未注册，请先查询工作台操作清单。")
        return item

    def inventory(self) -> dict[str, Any]:
        unknown = sorted(set(self.actual) - self.registered.keys())
        stale = sorted(self.registered.keys() - self.actual.keys())
        return {
            "schema_version": 1,
            "business_routes": len(self.actual),
            "classified_routes": len(self.available),
            "semantic_operations": len({item.operation_key for item in self.available.values()}),
            "excluded_routes": sum(item.confirmation == "excluded" for item in self.available.values()),
            "interface_routes": sum(item.confirmation == "interface" for item in self.available.values()),
            "unknown_routes": unknown, "stale_routes": stale,
            "operations": [item.model_dump() for item in self.available.values()],
        }

    @staticmethod
    def matches(item: WorkspaceOperation, query: str, detail: dict[str, Any]) -> bool:
        text = " ".join([item.operation_key, item.route, item.name, item.category, *item.aliases,
                         detail.get("summary", ""), detail.get("description", "")]).lower()
        if all(term in text for term in query.lower().split()):
            return True
        # 作者常用完整短句查功能；只清掉语气和量词，不把不相干的词拼成命中。
        normalized = re.sub(r"帮我|请问|请|一下|一个|一条|一份|一章|这一|当前|给我|我要|我想|能否|可以|吗|[，。！？、\s]", "", query.lower())
        if not normalized:
            return False
        for before, after in (("新建", "创建"), ("增加", "创建"), ("添加", "创建"), ("建个", "创建"),
                              ("角色", "人物"), ("章节名称", "章名"), ("更改", "修改"), ("调大", "增大")):
            normalized = normalized.replace(before, after)
            text = text.replace(before, after)
        if normalized in text:
            return True
        return any(len(alias) >= 2 and alias.lower() in query.lower() for alias in item.aliases)
