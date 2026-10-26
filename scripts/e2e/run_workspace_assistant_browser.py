"""确定性决策驱动真实助手、浏览器回执和候选审批，不调用上游模型。"""

import argparse
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from workspace_assistant_browser import LiveBrowser
from workspace_assistant_live_runner import live_server
from workspace_assistant_scenarios import SCENARIOS, SOURCE, TITLES, seed, verify


def install_script(app, decisions):
    from agents.tool_conversation import RoundResult, ToolConversationAgent
    from database.agent_run_audit import AgentRunAuditStore
    from providers.base import ToolCall, TokenUsage
    from providers.fake import FakeProvider
    app.state.deterministic_errors = []
    class Agent(ToolConversationAgent):
        def __init__(self):
            super().__init__(FakeProvider(), model_id="fake/browser-evidence", price_input_per_1m=0, price_output_per_1m=0)

        def call_round(self, *, system_prompt, messages, allow_tools=True):
            index = sum(item["role"] == "assistant" for item in messages)
            try:
                step = decisions[index]
                step = step(messages) if callable(step) else step
            except Exception as error:
                # 只记录合成替身自身的错误；生产模型错误仍按正式脱敏策略处理。
                app.state.deterministic_errors.append({"index": index, "defined_steps": len(decisions),
                    "type": type(error).__name__, "message": str(error)})
                raise
            if isinstance(step, str):
                return RoundResult(text=step, usage=TokenUsage(input_tokens=10, output_tokens=5))
            return RoundResult(text="", usage=TokenUsage(input_tokens=10, output_tokens=5), tool_calls=[
                ToolCall(call_id=f"browser-{index}-{number}", tool_name=name, arguments=json.dumps(arguments, ensure_ascii=False))
                for number, (name, arguments) in enumerate(step)])
    def unused(**_):
        raise RuntimeError("确定性浏览器验收只使用执行任务入口。")
    app.state.chat_agent_factory = SimpleNamespace(build_tool_conversation=Agent,
        record=AgentRunAuditStore(app.state.db).record, run_intent=unused,
        run_structurer=unused, run_responder=unused)


def wait_task(client, fixture, task_id, *, wanted="completed"):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        task = client.get(f"/api/chat/sessions/{fixture['session_id']}/tasks/{task_id}").json()
        if task["status"] == wanted:
            return task
        if task["status"] in {"paused", "failed", "cancelled"}:
            raise RuntimeError("浏览器验收任务提前停止：" + json.dumps(task, ensure_ascii=False))
        time.sleep(.2)
    raise RuntimeError("浏览器验收未收到预期状态：" + json.dumps(task, ensure_ascii=False))


def submit(client, fixture, prompt):
    payload = {"request_id": uuid4().hex, "requested_action": "execute", "content": prompt}
    response = client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks", json=payload)
    response.raise_for_status()
    return response.json()["task_id"], payload


def matrix(browser, output):
    evidence = []
    for theme in ("light", "dark"):
        browser.evaluate("() => { localStorage.setItem('novel-os.theme.v1', " + json.dumps(theme) + "); return true; }")
        browser.reload()
        for width, height in ((1366, 900), (1024, 768)):
            browser.command("resize", str(width), str(height))
            browser.wait_workspace()
            browser.command("snapshot")
            layout = browser.evaluate("""() => ({width:innerWidth,height:innerHeight,theme:document.documentElement.dataset.theme,
                scrollWidth:document.documentElement.scrollWidth,
                dock: (() => { const r=document.querySelector('.dock.workspace-agent').getBoundingClientRect(); return {x:r.x,y:r.y,right:r.right,bottom:r.bottom}; })(),
                composer: !!document.querySelector('.dock textarea')})""")
            image = ROOT / "output/playwright/workspace-agent" / f"final-{browser.session}-{theme}-{width}x{height}.png"
            browser.command("screenshot", "--filename=" + str(image))
            layout["screenshot"] = str(image)
            assert layout["scrollWidth"] <= width and layout["dock"]["right"] <= width + 1 and layout["dock"]["x"] >= 0, layout
            assert layout["theme"] == theme and layout["composer"], layout
            evidence.append(layout)
    (output / "viewport-matrix.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.drive.lower() != "d:" or output.exists():
        raise ValueError("请指定 D 盘上的全新隔离目录。")
    output.mkdir(parents=True)
    report = {"model": "deterministic_fake", "upstream_calls": 0, "checks": {}}
    from providers import registry
    original = registry._instantiate
    def deny_upstream(**_):
        raise RuntimeError("确定性浏览器验收禁止构造上游 Provider。")
    registry._instantiate = deny_upstream
    try:
        with live_server(SimpleNamespace(web=True, port=0), output / "data") as (app, client, url), LiveBrowser(url, output, headed=args.headed) as browser:
            fixture = seed(client, app.state.db, "C10", 1)
            browser.prepare(fixture)
            install_script(app, [[("set_workspace_preferences", {"theme": "light", "font_size_delta": 1, "reason": "按作者要求调整主题与字号"})], "主题与字号已经保存并回读。"])
            task_id, _ = submit(client, fixture, SCENARIOS["C10"]["prompts"][0])
            wait_task(client, fixture, task_id)
            browser.verify(fixture, "C10")
            report["checks"]["C10"] = verify(client, app.state.db, fixture, [task_id])
            assert all(report["checks"]["C10"].values()), report["checks"]["C10"]
            report["viewports"] = matrix(browser, output)
            print("C10 与四种主题/窗口组合已核验。", flush=True)

            fixture = seed(client, app.state.db, "C01", 1)
            browser.prepare(fixture)
            volume_operation, chapter_operation = "projects.create_volume", "volumes.create_chapter"
            def chapter_calls(_):
                volume_id = app.state.db.query_scalar("SELECT volume_id FROM volumes WHERE project_id=?", (fixture["project_id"],))
                return [("execute_operation", {"operation": chapter_operation, "path": {"volume_id": volume_id}, "body": {"title": title}, "reason": "创建约定的空章节"}) for title in TITLES[:3]]
            def navigation(_):
                chapter_id = app.state.db.query_scalar("SELECT chapter_id FROM chapters WHERE project_id=? ORDER BY chapter_number", (fixture["project_id"],))
                return [("open_workspace_view", {"view": "chapter", "chapter_id": chapter_id, "reason": "打开刚创建的第一章"})]
            install_script(app, [[("discover_operations", {"operation": volume_operation}), ("discover_operations", {"operation": chapter_operation}),
                ("execute_operation", {"operation": volume_operation, "path": {"project_id": fixture["project_id"]}, "body": {"title": "航海卷"}, "reason": "创建航海卷"})],
                chapter_calls, navigation, "已创建一卷三章并打开第一章。"])
            task_id, payload = submit(client, fixture, SCENARIOS["C01"]["prompts"][0])
            wait_task(client, fixture, task_id)
            repeated = client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks", json=payload).json()
            assert repeated["task_id"] == task_id
            browser.verify(fixture, "C01")
            report["checks"]["C01"] = verify(client, app.state.db, fixture, [task_id])
            assert all(report["checks"]["C01"].values()), report["checks"]["C01"]
            print("C01 目录、刷新定位与同键重放已核验。", flush=True)

            fixture = seed(client, app.state.db, "C03", 1)
            browser.prepare(fixture)
            items = [{"name": name, "asset_type": kind, "content": SOURCE.splitlines()[index], "rationale": f"航海合成资料.txt，第 {index + 1} 行原文"}
                for index, (name, kind) in enumerate((("林舟", "character"), ("北港", "location"), ("潮汐规则", "world_rule")))]
            install_script(app, [[("propose_settings", {"items": items})], "已保存作者选中的两条候选。"])
            task_id, _ = submit(client, fixture, "先提出三条候选，由我部分批准。")
            wait_task(client, fixture, task_id, wanted="awaiting_user")
            browser.command("snapshot")
            browser.command("run-code", "async page => { await page.locator('.proposal-content > summary').filter({hasText:/^北港$/}).click(); }")
            browser.command("snapshot")
            browser.command("run-code", "async page => { await page.getByRole('checkbox', {name:'批准北港', exact:true}).uncheck(); }")
            browser.command("snapshot")
            browser.command("run-code", "async page => { await page.getByRole('button', {name:'批准所选（2 项）', exact:true}).click(); }")
            wait_task(client, fixture, task_id)
            browser.verify(fixture, "partial-candidates")
            assets = [dict(row) for row in app.state.db.query_all("SELECT name,status FROM bible_assets WHERE project_id=? ORDER BY name", (fixture["project_id"],))]
            report["checks"]["partial_candidates"] = {"selected_only": {row["name"] for row in assets} == {"林舟", "潮汐规则"}, "candidate_only": all(row["status"] == "candidate" for row in assets)}
            assert all(report["checks"]["partial_candidates"].values()), assets
            print("候选部分批准已核验。", flush=True)

            fixture = seed(client, app.state.db, "C03", 2)
            browser.prepare(fixture)
            read = "chat.read_workspace_attachment"
            def candidates_from_source(messages):
                source = json.loads(messages[-1]["content"])["data"]["data"]
                assert source["text"] == SOURCE and source["next_offset"] is None
                return [("propose_settings", {"items": items})]
            install_script(app, [[("discover_operations", {"operation": read}), ("read_workspace", {"operation": read,
                "path": {"session_id": fixture["session_id"], "attachment_id": fixture["attachment"]["attachment_id"]},
                "reason": "完整读取本会话的上传原文"})], candidates_from_source,
                [("read_settings", {"include_proposals": True})],
                [("open_workspace_view", {"view": "bible", "reason": "打开设定库核对三条候选"})],
                "三条候选已回读，正式设定保持不变。"])
            task_id, payload = submit(client, fixture, SCENARIOS["C03"]["prompts"][1])
            waiting = wait_task(client, fixture, task_id, wanted="awaiting_user")
            browser.reload()
            assert client.get(f"/api/chat/sessions/{fixture['session_id']}/tasks/{task_id}").json()["task_id"] == waiting["task_id"]
            browser.command("snapshot")
            browser.command("run-code", "async page => { await page.getByRole('button', {name:'批准并继续', exact:true}).click(); }")
            wait_task(client, fixture, task_id)
            assert client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks", json=payload).json()["task_id"] == task_id
            report["checks"]["C03"] = verify(client, app.state.db, fixture, [task_id])
            assert all(report["checks"]["C03"].values()), report["checks"]["C03"]
            browser.command("snapshot")
            screenshot = ROOT / "output/playwright/workspace-agent" / f"{browser.session}-C03-bible.png"
            browser.command("screenshot", "--filename=" + str(screenshot))
            report["C03_screenshot"] = str(screenshot)
            print("C03 附件读取、刷新审批、候选回读与结果定位已核验。", flush=True)
            report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        registry._instantiate = original
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("确定性浏览器验收通过：" + str(output / "report.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
