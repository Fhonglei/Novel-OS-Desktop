"""扫描真实路由与前端操作清单；报告未注册项，不修改权限注册表。"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--docs", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    # 只枚举路由，不进入 lifespan，不打开作者运行库或构造上游模型。
    os.environ.setdefault("CREWAI_STORAGE_DIR", str(args.output.resolve() / "crewai"))
    from main import create_app
    from utils.paths import RuntimePaths
    from services.workspace_operation_catalog import WorkspaceOperationCatalog
    app = create_app(launch_token="inventory-only", paths=RuntimePaths.resolve(str(args.output.resolve() / "runtime")))
    catalog = WorkspaceOperationCatalog(app.openapi())
    report = catalog.inventory()
    commands = json.loads((ROOT / "frontend/src/features/dock/workspaceCommands.json").read_text(encoding="utf-8"))
    report["frontend_commands"] = commands
    report["frontend_command_count"] = len(commands)
    report["missing_frontend_sources"] = [item["source"] for item in commands if not (ROOT / item["source"]).is_file()]
    report["deterministic_passed"] = None
    report["live_passed"] = None
    report["evidence_note"] = "本报告只验证清单覆盖；测试通过数量以对应测试报告为准，未执行真实模型验收。"
    (args.output / "operation-inventory.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.docs:
        lines = ["# 工作台操作清单", "", "由 scripts/audits/workspace_operation_inventory.py 生成。分类不等于功能已验收，not_verified 表示尚无专用完成验证器。", "",
                 f"生产业务路由 {report['business_routes']} 项，已分类 {report['classified_routes']} 项，前端主要操作 {len(commands)} 项。", "",
                 "| 操作键 | 功能 | 效果 | 确认策略 | 完成验证 | 入口或限制 |", "|---|---|---|---|---|---|"]
        for item in report["operations"]:
            values = [item[k] for k in ["operation_key", "name", "effect", "confirmation", "verification"]]
            values.append(item["reason"] or item["route"])
            lines.append("| " + " | ".join(str(v).replace("|", "/").replace("\n", " ") for v in values) + " |")
        lines.extend(["", "## 前端主要操作", "", "| 命令 | 功能 | 接入状态 | 源文件 |", "|---|---|---|---|"])
        lines.extend(f"| {c['command']} | {c['name']} | {c['status']} | {c['source']} |" for c in commands)
        args.docs.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in {"operations", "frontend_commands"}}, ensure_ascii=True))
    return 1 if report["unknown_routes"] or report["stale_routes"] or report["missing_frontend_sources"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
