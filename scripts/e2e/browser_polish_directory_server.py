"""重点打磨与目录浏览器验收实例；只新建 .tmp 隔离库，绝不连接真实模型。

先点号引入 scripts/dev-env.ps1，再用 backend/.venv/Scripts/python.exe 运行。
默认监听 8776；可用 --name 指定新的 .tmp 子目录（必须尚不存在）。
启动成功会写 session.json，里面仅含入口和种子实体 ID，不包含令牌。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "前文保护：沈砚站在渡口。\n"
SELECTION = "他跑得很快，后面的人追不上。"
SUFFIX = "\n后文保护：铜印仍在他的口袋里。"
TEXT = PREFIX + SELECTION + SUFFIX


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="browser-polish-directory")
    parser.add_argument("--port", type=int, default=8776)
    args = parser.parse_args()
    directory = (ROOT / ".tmp" / args.name).resolve()
    if directory.parent != (ROOT / ".tmp").resolve() or directory.exists():
        raise SystemExit("必须指定 .tmp 下尚不存在的直接子目录；不会覆盖任何已有数据。")
    directory.mkdir(parents=True)
    os.environ["NOVEL_OS_DATA_DIR"] = str(directory)
    os.environ["CREWAI_STORAGE_DIR"] = str(directory / "crewai")
    sys.path[:0] = [str(ROOT / "backend"), str(Path(__file__).parent)]

    import httpx
    import uvicorn
    import stub_upstream
    from main import RuntimePaths
    from web_main import build_web_app

    os.environ[stub_upstream.DUMP_DIR_ENV] = str(directory / "prompts")
    original_answer = stub_upstream.Handler._answer

    def answer(self, body):
        schema = (((body.get("response_format") or {}).get("json_schema") or {}).get("schema") or {})
        if schema.get("title") == "RevisionPatch":
            prompt = " ".join(str(item.get("content", "")) for item in body.get("messages", []))
            if SELECTION not in prompt:
                raise ValueError("验收修订请求没有实际选区，拒绝伪造成功。")
            return json.dumps({"patch_id": secrets.token_hex(8), "target_finding_id": "selection_polish",
                "original_text": "很快", "replacement_text": "飞快", "start_offset": 3, "end_offset": 5,
                "reason": "隔离桩：只改选区内的两个字。", "unresolved_finding_ids": [], "summary": "验收局部补丁"}, ensure_ascii=False)
        return original_answer(self, body)

    stub_upstream.Handler._answer = answer
    upstream = stub_upstream.serve()
    token = secrets.token_urlsafe(32)
    listener = socket.socket()
    listener.bind(("127.0.0.1", args.port))
    port = listener.getsockname()[1]
    app = build_web_app(launch_token=token, paths=RuntimePaths.resolve(str(directory)), port=port)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    worker = threading.Thread(target=lambda: server.run(sockets=[listener]), daemon=True)
    worker.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"X-Novel-OS-Token": token}, timeout=30) as client:
            for _ in range(100):
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("隔离后端没有启动。")

            def request(method, path, data):
                response = client.request(method, path, json=data)
                response.raise_for_status()
                return response.json()

            provider = request("POST", "/api/providers", {"display_name": "浏览器验收本机桩",
                "provider_type": "openai_compatible", "base_url": f"http://127.0.0.1:{upstream.server_address[1]}"})
            model = request("POST", "/api/models", {"provider_id": provider["provider_id"],
                "wire_model_id": "browser-audit-writer", "display_name": "验收桩模型", "context_window": 128000,
                "max_output_tokens": 4096, "supports_structured": True, "supports_streaming": True})
            for slot in client.get("/api/capability-bindings").json():
                if slot["capability_slot"] != "embedding":
                    request("PUT", f"/api/capability-bindings/{slot['capability_slot']}", {"model_config_id": model["model_config_id"]})
            project = request("POST", "/api/projects", {"title": "打磨与目录隔离验收", "genre": "悬疑"})
            volumes = [request("POST", f"/api/projects/{project['project_id']}/volumes", {"volume_number": n, "title": title})
                       for n, title in [(1, "原始卷"), (2, "目标卷")]]
            chapter = request("POST", f"/api/volumes/{volumes[0]['volume_id']}/chapters", {"chapter_number": 1, "title": "边界验收章"})
            request("PUT", f"/api/chapters/{chapter['chapter_id']}", {"draft_content": TEXT})
            (directory / "session.json").write_text(json.dumps({"url": f"http://127.0.0.1:{port}",
                "project_id": project["project_id"], "chapter_id": chapter["chapter_id"],
                "volume_ids": [v["volume_id"] for v in volumes], "text": TEXT}, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"隔离验收已就绪：http://127.0.0.1:{port}；数据：{directory}", flush=True)
        worker.join()
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        upstream.shutdown()
        upstream.server_close()


if __name__ == "__main__":
    main()
