"""补齐 C02/C04–C09/C11–C14 的确定性助手入口与真实页面验收。"""

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from run_workspace_assistant_browser import install_script, submit
from workspace_assistant_browser import LiveBrowser
from workspace_assistant_deterministic import PLAN, PROSE, ORIGINAL_MOTIVE, REVISED_MOTIVE, ScenarioProvider, configure_specialists, decisions, delegate, inspect, outline_patch
from workspace_assistant_live_runner import correction_fault, live_server
from workspace_assistant_scenarios import SCENARIOS, SOURCE, SOURCE_TITLE, automatic_step_allowed, fingerprint, seed, verify

CASES = ["C02", "C04", "C05", "C06", "C07", "C08", "C09", "C11", "C12", "C13", "C14"]


def drive(client, app, fixture, task_id, evidence, browser=None):
    prefix = f"/api/chat/sessions/{fixture['session_id']}"
    deadline = time.monotonic() + (180 if browser else 90)
    while time.monotonic() < deadline:
        response = client.get(prefix + "/tasks/" + task_id)
        response.raise_for_status()
        task = response.json()
        evidence["last_task"] = task
        if task["status"] in {"failed", "paused", "cancelled"}:
            raise AssertionError("助手未完成：" + json.dumps(task, ensure_ascii=False))
        if task["status"] == "completed":
            return task
        steps = client.get(prefix + f"/tasks/{task_id}/steps", params={"limit": 100}).json()["items"]
        if fixture["scenario"] == "C04":
            fixture["library_ids"] = [row["library_id"] for row in app.state.db.query_all("SELECT library_id FROM knowledge_libraries WHERE project_id=? AND name='航海资料库'", (fixture["project_id"],))]
        for step in steps:
            if step["status"] == "pending":
                if fixture["scenario"] == "C13" and step["arguments"].get("path", {}).get("chapter_id") == fixture["chapters"][3] and not fixture.get("revised"):
                    revision = client.post(prefix + f"/tasks/{task_id}/revisions", json={"request_id": "protect-fourth", "content": "第四章先别动，其他继续；已经改好的保留。"})
                    revision.raise_for_status()
                    evidence["revision"] = revision.json()
                    fixture["revised"] = True
                    break
                assert automatic_step_allowed(step, fixture), ("出现未预定义的审批", step)
                client.post(prefix + f"/steps/{step['step_id']}/decision", json={"approved": True}).raise_for_status()
                evidence["confirmations"].append({"kind": "operation", "step_id": step["step_id"], "fingerprint": fingerprint(step["arguments"])})
            if step["status"] == "waiting_proposal":
                assert fixture["scenario"] == "C05"
                proposal = step["result"]["proposal"]
                expected_patch = outline_patch(fixture["project_id"])
                assert proposal["patch"] == expected_patch, proposal
                assert not app.state.db.query_scalar("SELECT COUNT(*) FROM outlines WHERE project_id=?", (fixture["project_id"],))
                client.post(prefix + f"/tasks/{task_id}/proposals/{step['step_id']}/decision", json={"approved": True, "proposal_hash": proposal["hash"]}).raise_for_status()
                evidence["confirmations"].append({"kind": "outline", "hash": proposal["hash"]})
        for child in task.get("children", []):
            if child["status"] != "awaiting_user":
                continue
            state = client.get(f"/api/jobs/{child['job_id']}/workflow-state").json()
            original = fixture["before_chapters"][child["chapter_id"]]
            expected = None
            if fixture["scenario"] == "C07" and state["operation"] == "chapter_generate":
                expected = PROSE
            elif fixture["scenario"] == "C08":
                if state["operation"] == "chapter_review":
                    expected = original["draft_content"]
                elif state["operation"] == "chapter_revise":
                    expected = original["draft_content"].replace(ORIGINAL_MOTIVE, REVISED_MOTIVE)
            assert expected and state["prose_draft"] == expected, ("人审草稿与预定义内容不符", state)
            saved = app.state.db.query_one("SELECT content,draft_content FROM chapters WHERE chapter_id=?", (child["chapter_id"],))
            assert dict(saved) == {key: original[key] for key in ("content", "draft_content")}
            if browser:
                # 冻结父任务的后续派发再检查导航，避免把后台获准启动的另一个
                # 专业任务算成「查看原任务」按钮新增的任务。
                client.post(prefix + f"/tasks/{task_id}/pause").raise_for_status()
                pause_deadline = time.monotonic() + 15
                while time.monotonic() < pause_deadline:
                    paused = client.get(prefix + f"/tasks/{task_id}").json()
                    if paused["status"] == "paused":
                        break
                    time.sleep(.05)
                assert paused["status"] == "paused", paused
                step = next(item for item in steps if (item.get("job") or {}).get("job_id") == child["job_id"])
                verify_job_navigation(browser, app, fixture, step, evidence, expected_draft=expected)
            client.post(f"/api/jobs/{child['job_id']}/resolve-interrupt", json={"decision": "approved",
                "payload": {"draft_hash": state["draft_hash"], "candidate_id": state["selected_candidate_id"]}}).raise_for_status()
            evidence["confirmations"].append({"kind": "predefined_draft", "job_id": child["job_id"], "hash": state["draft_hash"]})
            if browser:
                client.post(prefix + f"/tasks/{task_id}/resume").raise_for_status()
                evidence.setdefault("navigation_pauses", []).append({"task_id": task_id, "child_job_id": child["job_id"]})
        time.sleep(.1)
    raise AssertionError("助手任务等待超时：" + json.dumps(evidence.get("last_task"), ensure_ascii=False))


def prepare_blueprint(client, app, fixture, evidence):
    install_script(app, [delegate(fixture, "plot_planner", "approved-plan", "只规划第一章，先别写正文。"),
        inspect("approved-plan"), "章节蓝图已经生成，等作者核对后再写。"])
    task_id, _ = submit(client, fixture, "只规划第一章，先别写正文。")
    drive(client, app, fixture, task_id, evidence)
    child_id = app.state.db.query_scalar("SELECT child_job_id FROM workspace_assistant_dependencies WHERE task_id=?", (task_id,))
    state = client.get(f"/api/jobs/{child_id}/workflow-state").json()
    assert state["blueprint"] == PLAN["chapter_blueprint"]
    assert not app.state.db.query_scalar("SELECT draft_content FROM chapters WHERE chapter_id=?", (fixture["chapters"][0],))
    fixture["confirmed_blueprint"] = {"job_id": child_id, "chapter_id": fixture["chapters"][0], "blueprint": state["blueprint"], "blueprint_hash": state["blueprint_hash"]}
    evidence["confirmations"].append({"kind": "predefined_blueprint", **fixture["confirmed_blueprint"]})
    evidence["task_ids"].append(task_id)


def result_screenshot(browser, evidence, label):
    images = ROOT / "output/playwright/workspace-agent"
    images.mkdir(parents=True, exist_ok=True)
    filename = images / f"{browser.session}-{evidence['scenario']}-{label}.png"
    browser.command("screenshot", "--filename=" + str(filename))
    evidence.setdefault("result_screenshots", []).append(str(filename))


def click_result(browser, step_id, label):
    target = json.dumps({"step": step_id, "label": label})
    browser.command("run-code", """async page => {
        const target = """ + target + """;
        const row = page.locator('[data-step-id="' + target.step + '"]');
        await row.waitFor({state:'attached'});
        if (!await row.evaluate(el => el.open)) await row.locator('summary').first().click();
        await row.getByRole('button', {name:target.label, exact:true}).click();
    }""")


def verify_job_navigation(browser, app, fixture, step, evidence, *, expected_draft=None):
    job_id = step["job"]["job_id"]
    before = app.state.db.query_scalar("SELECT COUNT(*) FROM jobs WHERE project_id=?", (fixture["project_id"],))
    click_result(browser, step["step_id"], "打开任务人审" if expected_draft is not None else "查看任务成果")
    browser.command("run-code", """async page => {
        await page.locator('.wizard').waitFor({state:'visible'});
        await page.locator('.wizard').getByText('任务信息', {exact:true}).click();
        await page.locator('.wizard .job-line code').filter({hasText:""" + json.dumps(job_id) + """}).waitFor({state:'visible'});
    }""")
    if expected_draft is not None:
        browser.command("run-code", "async page => { await page.getByRole('button', {name:'接受当前稿，进入本章确认',exact:true}).waitFor({state:'visible'}); }")
    else:
        browser.command("run-code", "async page => { await page.locator('.wizard .job-line').getByText('任务已完成', {exact:true}).waitFor({state:'visible'}); }")
    observed = browser.evaluate(r"""() => ({
        job_id:document.querySelector('.wizard .job-line code')?.textContent,
        status:document.querySelector('.wizard .job-line')?.innerText,
        draft:[...document.querySelectorAll('.wizard-prose p')].map(el => el.textContent).join('\n'),
        chapter_id:JSON.parse(localStorage.getItem('novel-os.lastPlace.v1')).chapterId
    })""")
    assert observed["job_id"] == job_id, observed
    assert observed["chapter_id"] == app.state.db.query_scalar("SELECT chapter_id FROM jobs WHERE job_id=?", (job_id,))
    assert app.state.db.query_scalar("SELECT COUNT(*) FROM jobs WHERE project_id=?", (fixture["project_id"],)) == before
    if expected_draft is not None:
        assert observed["draft"] == expected_draft, observed
        assert app.state.db.query_scalar("SELECT status FROM jobs WHERE job_id=?", (job_id,)) == "awaiting_user"
    evidence.setdefault("job_navigation", []).append({**observed, "created_jobs": 0})
    result_screenshot(browser, evidence, "job-" + str(len(evidence["job_navigation"])))
    browser.command("run-code", "async page => { await page.locator('.overlay-panel').getByRole('button', {name:'关闭',exact:true}).click(); }")


def verify_asset_or_document(browser, fixture):
    if fixture["scenario"] == "C04":
        browser.command("run-code", "async page => { await page.locator('.kb-original-text').waitFor({state:'visible'}); }")
        original = browser.evaluate("() => ({text:document.querySelector('.kb-original-text')?.textContent, selected:document.querySelector('.kb-table button[aria-pressed=\"true\"]')?.textContent})")
        assert original["text"] == SOURCE and original["selected"] == SOURCE_TITLE, original
        return {"document_id": fixture["document_id"], **original}
    browser.command("run-code", "async page => { await page.locator('.outline-item[aria-current=\"true\"]').getByText('航海卷纲', {exact:true}).waitFor({state:'visible'}); }")
    selected = browser.evaluate("() => { const item=document.querySelector('.outline-item[aria-current=\"true\"]'); return {asset_id:item?.dataset.assetId, name:item?.querySelector('.asset-name')?.textContent, text:item?.innerText}; }")
    assert selected["asset_id"] == fixture["outline_asset_id"] and selected["name"] == "航海卷纲" and "林舟抵达北港，追查妹妹留下的航海线索。" in selected["text"], selected
    return selected


def browser_result(browser, client, app, fixture, evidence):
    browser.command("snapshot")
    before = browser.observe()
    observed = browser.evaluate("() => ({text:document.body.innerText, editor:document.querySelector('.cm-content')?.textContent || ''})")
    scenario = fixture["scenario"]
    if scenario in {"C02", "C06", "C07", "C08", "C11", "C12", "C13", "C14"}:
        index = 1 if scenario in {"C02", "C08"} else 2 if scenario == "C11" else 4 if scenario == "C13" else 0
        assert before["last_place"]["chapterId"] == fixture["chapters"][index], before
    if scenario == "C07":
        assert "林舟把海图放在桌上" in observed["editor"], observed
    if scenario == "C08":
        assert REVISED_MOTIVE in observed["editor"] and ORIGINAL_MOTIVE not in observed["editor"], observed
    if scenario == "C09":
        browser.command("run-code", "async page => { for (const item of await page.locator('.workspace-step').all()) await item.evaluate(el => { el.open=true; }); }")
        assert browser.evaluate("() => [...document.querySelectorAll('.workspace-step button')].some(el => /下载/.test(el.textContent))")
    if scenario in {"C04", "C05"}:
        evidence["result_navigation"] = verify_asset_or_document(browser, fixture)
        result_screenshot(browser, evidence, "target")
    evidence["browser"] = browser.verify(fixture, scenario)
    after = evidence["browser"]["after_reload"]
    assert before["last_place"] == after["last_place"]
    evidence["checks"]["browser_refreshed_same_result"] = True
    steps = client.get(f"/api/chat/sessions/{fixture['session_id']}/tasks/{evidence['task_ids'][-1]}/steps", params={"limit": 100}).json()["items"]
    if scenario in {"C04", "C05"}:
        step = next(item for item in steps if ((item.get("result") or {}).get("data") or {}).get("document")
            or scenario == "C05" and ((item.get("result") or {}).get("data") or {}).get("asset_ids"))
        click_result(browser, step["step_id"], "查看资料原文" if scenario == "C04" else "打开设定成果")
        assert verify_asset_or_document(browser, fixture) == evidence["result_navigation"]
        evidence["checks"]["refresh_then_open_exact_result"] = True
        result_screenshot(browser, evidence, "reopened-target")
    if scenario in {"C06", "C07", "C08"}:
        step = next(item for item in reversed(steps) if item.get("job"))
        verify_job_navigation(browser, app, fixture, step, evidence)
        evidence["checks"]["existing_job_opened_without_creation"] = True
    if scenario in {"C12", "C13"}:
        browser.command("run-code", "async page => { await page.getByText('目标、验收与追加记录', {exact:true}).click(); await page.getByText('当前结果核验', {exact:true}).waitFor({state:'visible'}); }")
        if scenario == "C12":
            browser.command("run-code", "async page => { await page.getByText('逐章保存目标标题', {exact:true}).waitFor({state:'visible'}); }")
        else:
            browser.command("run-code", "async page => { await page.getByText('第 2 版：第四章先别动，其他继续；已经改好的保留。', {exact:true}).waitFor({state:'visible'}); }")
        details = browser.evaluate("() => [...document.querySelectorAll('details')].find(el => el.querySelector(':scope > summary')?.textContent === '目标、验收与追加记录')?.innerText")
        assert "未满足" not in details, details
        if scenario == "C12":
            assert details.count("已满足") == 9 and "正文与草稿保持不变" in details, details
        else:
            assert "第四章先别动" in details, details
        evidence["task_details_after_reload"] = details
        evidence["checks"]["task_details_persisted"] = True
        result_screenshot(browser, evidence, "task-details")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", choices=CASES, action="append")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--no-browser", action="store_true", help="仅供排错，报告不计为完整场景通过")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.drive.lower() != "d:" or output.exists():
        raise ValueError("请指定 D 盘上的全新隔离目录。")
    output.mkdir(parents=True)
    report = {"model": "deterministic_fake", "upstream_calls": 0, "attempts": [], "status": "running"}
    from providers import registry
    original = registry._instantiate
    provider = None
    def instantiate(**_):
        if provider is None:
            raise RuntimeError("确定性验收禁止构造真实 Provider。")
        return provider
    registry._instantiate = instantiate
    try:
        with live_server(SimpleNamespace(web=True, port=0), output / "data") as (app, client, url):
            provider = ScenarioProvider(app.state.db)
            configure_specialists(client)
            with (LiveBrowser(url, output, headed=args.headed) if not args.no_browser else nullcontext()) as browser:
                for scenario in args.scenario or CASES:
                    evidence = {"scenario": scenario, "status": "running", "confirmations": [], "task_ids": []}
                    report["attempts"].append(evidence)
                    fixture = seed(client, app.state.db, scenario, 1)
                    provider.fixture, provider.revised = fixture, False
                    if browser:
                        browser.prepare(fixture)
                    try:
                        if scenario == "C07":
                            prepare_blueprint(client, app, fixture, evidence)
                        script = decisions(app.state.db, fixture, include_navigation=not args.no_browser)
                        if args.no_browser:
                            # API 排错不模拟浏览器回执，明确省略导航且不计完整场景通过。
                            script = [item for item in script if not (isinstance(item, list)
                                and any(name == "open_workspace_view" for name, _ in item))]
                        install_script(app, script)
                        with correction_fault(fixture):
                            task_id, request = submit(client, fixture, SCENARIOS[scenario]["prompts"][0])
                            evidence["task_ids"].append(task_id)
                            drive(client, app, fixture, task_id, evidence, browser)
                        response = client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks", json=request)
                        assert response.json()["task_id"] == task_id
                        evidence["checks"] = verify(client, app.state.db, fixture, evidence["task_ids"])
                        assert all(value is not False for value in evidence["checks"].values()), evidence["checks"]
                        if browser:
                            browser_result(browser, client, app, fixture, evidence)
                        else:
                            evidence["checks"]["browser_refreshed_same_result"] = None
                        evidence["status"] = "passed" if browser else "api_only_passed"
                        print(f"{scenario} {evidence['status']}", flush=True)
                    except Exception as error:
                        evidence.update(status="failed", error=str(error))
                        evidence["deterministic_errors"] = getattr(app.state, "deterministic_errors", [])
                        # 只停止本次隔离场景持有的任务，避免异常退出后挂在人审等待。
                        for failed_task in evidence["task_ids"]:
                            try:
                                client.post(f"/api/chat/sessions/{fixture['session_id']}/tasks/{failed_task}/cancel", json={"include_children": True}).raise_for_status()
                            except Exception as cleanup_error:
                                evidence.setdefault("cleanup_errors", []).append(str(cleanup_error))
                        raise
                    finally:
                        (output / f"{scenario}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        report["status"] = "passed" if not args.no_browser else "api_only_passed"
    except Exception as error:
        report.update(status="failed", error=str(error))
        raise
    finally:
        registry._instantiate = original
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
