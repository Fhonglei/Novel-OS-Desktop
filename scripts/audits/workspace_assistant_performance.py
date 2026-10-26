"""在独立数据中测量长篇调查、资料目录、操作发现、任务分页与上下文上限。"""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chapters", type=int, default=500)
    parser.add_argument("--documents", type=int, default=2000)
    parser.add_argument("--libraries", type=int, default=40)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if (output.drive.lower() != "d:" or output.exists() or args.chapters < 500 or args.repeats < 5
            or args.documents < 1000 or not 1 <= args.libraries <= args.documents):
        raise ValueError("使用 D 盘新目录，至少 500 章、1000 份资料和 5 次测量，资料库数量须在资料数以内。")
    from main import create_app
    from utils.paths import RuntimePaths
    from fastapi.testclient import TestClient
    from database.state_manager import StateManager
    from database.workspace_assistant_store import WorkspaceAssistantStore
    from services.workspace_agent import WorkspaceAgentGateway, WorkspaceAgentStore
    from services.workspace_context import compact_messages
    app = create_app(launch_token="isolated-performance", paths=RuntimePaths.resolve(str(output / "data")))
    report = {"model_calls": 0, "chapters": args.chapters, "documents": args.documents,
              "custom_libraries": args.libraries, "repeats": args.repeats, "measurements": {}}
    with TestClient(app, headers={"X-Novel-OS-Token": "isolated-performance"}) as client:
        db, sm = app.state.db, StateManager(app.state.db)
        with db.transaction():
            project = sm.create_project(title="500章合成性能作品")
            volume = sm.create_volume(project_id=project, volume_number=1, title="性能卷")
            chapters = [sm.create_chapter(volume_id=volume, chapter_number=n+1, title=f"性能章{n+1}") for n in range(args.chapters)]
            body = "林舟沿着码头检查船舱，水手记录当天风向。" * 300
            db.execute_many("UPDATE chapters SET content=? WHERE chapter_id=?", [(body + (" 船舶吨位三千吨" if n % 25 == 0 else ""), cid) for n, cid in enumerate(chapters)])
            session = sm.create_chat_session(project_id=project, mode="chat")
            libraries = [uuid4().hex for _ in range(args.libraries)]
            now = datetime.now(timezone.utc).isoformat()
            db.execute_many("INSERT INTO knowledge_libraries (project_id,library_id,name,description,retrieval_enabled,sort_order,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                [(project, lid, f"性能资料库{n+1}", "合成资料目录", 0, n, now, now) for n, lid in enumerate(libraries)])
            documents = [uuid4().hex for _ in range(args.documents)]
            document_texts = [f"第{n+1}份合成资料\n" + body for n in range(args.documents)]
            # 只构造合成存储，不触发导入解析、向量索引或上游调用。
            db.execute_many("INSERT INTO knowledge_documents (document_id,project_id,category,title,stored_path,source_format,byte_size,extracted_text,char_count,content_hash,parse_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(did, project, libraries[n % len(libraries)], f"性能资料{n+1}.txt", "", "txt", len(document_texts[n].encode()),
                  document_texts[n], len(document_texts[n]), hashlib.sha256(document_texts[n].encode()).hexdigest(), "parsed", now, now)
                 for n, did in enumerate(documents)])
        store = WorkspaceAssistantStore(db)
        def create(number):
            return store.create(session_id=session, request_id=f"performance-{number}",
                request={"content": "调查作品，不调用模型", "requested_action": "execute"},
                budget={"max_calls": 1, "max_total_tokens": 1000, "max_output_tokens": 100, "max_seconds": 30})
        with db.transaction():
            tasks = [create(n) for n in range(100)]
            steps = WorkspaceAgentStore(db)
            for n in range(2000):
                steps.add(session, tasks[-1]["job_id"], "GET evidence", f"证据{n}", {}, "succeeded")
        prefix = f"/api/chat/sessions/{session}/tasks"
        history_cursor = db.query_scalar("SELECT rowid FROM workspace_assistant_tasks WHERE job_id=?", (tasks[60]["job_id"],))
        def get(path, params=None):
            response = client.get(path, params=params)
            response.raise_for_status()
            return response.json()
        gateway = WorkspaceAgentGateway(app=app, token="isolated-performance", loop=client.portal.call(asyncio.get_running_loop),
            store=steps, session_id=session, turn_id=tasks[-1]["job_id"], project_id=project, cancelled=lambda: False, allow_execute=True)
        directory = get(f"/api/knowledge/{project}")
        directory_json = json.dumps(directory, ensure_ascii=False)
        context = [{"role": "user", "content": "调查这部作品，先从资料目录中找合适的来源。"},
                   {"role": "assistant", "content": "", "tool_calls": [{"id": "directory", "type": "function", "function": {
                       "name": "execute_operation", "arguments": "{}"}}]},
                   {"role": "tool", "tool_call_id": "directory", "content": directory_json}]
        records = [{"logical_action_id": "round-1:tool-0", "operation_key": "knowledge.overview", "state": "succeeded"}]
        operations = {
            "cross_chapter_search": lambda n: get(f"/api/projects/{project}/evidence", {"kind": "chapter", "query": "船舶吨位", "search_content": True}),
            "chapter_excerpt": lambda n: get(f"/api/projects/{project}/evidence", {"kind": "chapter", "object_id": chapters[-1], "offset": 2000, "limit": 2000}),
            "operation_discovery": lambda n: gateway.discover(),
            "document_catalog": lambda n: get(f"/api/knowledge/{project}"),
            "document_read": lambda n: get(f"/api/knowledge/{project}/documents/{documents[-1]}/content"),
            "context_compaction": lambda n: compact_messages(context, records=records, contract={}),
            "task_history": lambda n: get(prefix + "/history", {"before": history_cursor}),
            "step_history": lambda n: get(prefix + f"/{tasks[-1]['job_id']}/steps", {"before": 1500}),
            "submit_snapshot": lambda n: create(100 + n),
        }
        for name, operation in operations.items():
            values = []
            for number in range(args.repeats):
                started = time.perf_counter()
                result = operation(number)
                values.append((time.perf_counter() - started) * 1000)
                if name == "cross_chapter_search":
                    assert len(result["objects"]) == math.ceil(args.chapters / 25)
                if name.endswith("history"):
                    assert result["items"] and result["next_cursor"] is not None
                if name == "chapter_excerpt":
                    assert len(result["text"]) == 2000 and result["next_offset"] == 4000
                if name == "operation_discovery":
                    assert len(result["operations"]) == 30 and result["next_offset"] == 30
                    assert result["total"] > 30 and "requestBody" not in json.dumps(result)
                if name == "document_catalog":
                    assert len(result["documents"]) == args.documents
                    assert sum(item["document_count"] for item in result["libraries"]) == args.documents
                    assert all("text" not in item and "extracted_text" not in item for item in result["documents"])
                if name == "document_read":
                    assert result["document_id"] == documents[-1] and result["text"] == document_texts[-1]
                if name == "context_compaction":
                    assert len(json.dumps(result, ensure_ascii=False)) <= 80000
                    preview = json.loads(result[-1]["content"])
                    assert preview["truncated"] and preview["action_id"] == "round-1:tool-0"
            ordered = sorted(values)
            report["measurements"][name] = {"median_ms": round(statistics.median(values), 3),
                "p95_ms": round(ordered[math.ceil(len(ordered) * .95) - 1], 3), "max_ms": round(max(values), 3), "samples_ms": values}
        report["chapter_chars"] = len(body)
        report["history_tasks"] = 100
        report["history_steps"] = 2000
        report["context"] = {"catalog_chars": len(directory_json), "compacted_chars": len(json.dumps(
            compact_messages(context, records=records, contract={}), ensure_ascii=False)),
            "limit_chars": 80000, "full_text_in_catalog": False, "readback_reference_preserved": True}
        assert db.query_scalar("SELECT COUNT(*) FROM agent_runs") == 0
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: {k: v for k, v in data.items() if k != "samples_ms"} for key, data in report["measurements"].items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
