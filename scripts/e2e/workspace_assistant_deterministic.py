"""合成场景的固定模型回复；业务、审计和 LangGraph 仍走生产入口。"""

import json

from providers.fake import FakeProvider
from workspace_assistant_scenarios import SOURCE, SOURCE_TITLE, TITLES


PLAN = {
    "chapter_blueprint": {
        "scene_list": [{"location": "北港", "action": "核对失踪妹妹留下的航线"}],
        "key_beats": ["发现航海图缺页", "向船长核对笔迹"],
        "chapter_goal": "林舟查明妹妹离开北港的线索",
        "reader_pull": {"opening_hook": "海图上少了一页", "central_question": "谁拿走了航线图",
            "question_resolution": "partial", "ending_hook": "船长认出了笔迹", "hook_type": "suspense",
            "expectation_curve": "从缺失的海图找到目击者"},
    },
    "pacing_plan": {"tension_curve": [0.4, 0.7]},
    "foreshadow_plan": {"plant": [], "payoff": [], "items": []},
    "character_constraints": [{"kind": "knowledge", "rule": "林舟尚不知道妹妹的去向", "severity": "major"}],
    "worldbuilding_constraints": [],
}
PROSE = "\n".join(f"第{i}条航线记录写着不同的日期。林舟把海图放在桌上，逐项核对船长留下的笔记，寻找妹妹去过的港口。" for i in range(1, 66))
ORIGINAL_MOTIVE = "却突然决定永远留在港口，不再追查"
REVISED_MOTIVE = "得知妹妹曾在这里留下线索，决定暂住港口查清去向"


def outline_patch(project_id):
    from schemas.outline import OutlineDraft, OutlinePatch, OutlinePatchItem
    return OutlinePatch(patch_id="deterministic-volume", project_id=project_id, reason="按合成资料整理第一卷",
        items=[OutlinePatchItem(operation="create", target_status="plan", draft=OutlineDraft(
            level="volume", volume_number=1, name="航海卷纲", content="林舟抵达北港，追查妹妹留下的航海线索。"))]).model_dump(mode="json")


#: 正文写手 v2 模板 OUTPUT 段的第一句；截断续写的指令里也有同一句。
PLAIN_PROSE_MARKER = "只输出正文本身"


def _asks_for_plain_prose(request):
    return any(PLAIN_PROSE_MARKER in str(message.get("content", "")) for message in request.messages)


class ScenarioProvider(FakeProvider):
    def __init__(self, db):
        super().__init__()
        self.db = db
        self.fixture = None
        self.revised = False

    def _next_text(self, request):
        schema = (request.response_schema or {}).get("title")
        if schema is None and _asks_for_plain_prose(request):
            # 正文写手 v2 只要正文本身、请求不带 Schema，按模板的输出要求认出它。
            return PROSE
        if schema == "ChapterPlanBundle":
            value = PLAN
        elif schema == "ProseDraft":
            # 作者固定 v1 时写手仍走 JSON，保留这一支。
            value = {"content": PROSE, "word_count": len(PROSE), "paragraph_count": 65}
        elif schema in {"ComprehensiveReviewReport", "ReviewReport"}:
            findings = []
            if self.fixture["scenario"] == "C08" and not self.revised:
                assert "人物动机" in json.dumps(request.messages, ensure_ascii=False)
                findings = [{"source_agent": "reviewer_editor", "category": "logic", "severity": "major",
                    "description": "放弃寻找妹妹的决定缺少动机依据。", "evidence": ORIGINAL_MOTIVE,
                    "suggestion": "把停留原因限定为追查妹妹留下的线索。"}]
            value = {"perspective": "comprehensive", "findings": findings, "truth_events": [], "summary": "已按本次人物动机要求检查。"}
        elif schema == "RevisionPatch":
            chapter_id = self.fixture["chapters"][1]
            finding = self.db.query_one("SELECT f.finding_id FROM findings f LEFT JOIN finding_supersessions s ON s.finding_id=f.finding_id WHERE f.chapter_id=? AND f.source_agent='reviewer_editor' AND f.category IN ('logic','character') AND s.finding_id IS NULL ORDER BY f.rowid DESC LIMIT 1", (chapter_id,))
            text = self.fixture["before_chapters"][chapter_id]["draft_content"]
            start = text.index(ORIGINAL_MOTIVE)
            value = {"patch_id": "deterministic-motive", "target_finding_id": finding["finding_id"],
                "original_text": ORIGINAL_MOTIVE, "replacement_text": REVISED_MOTIVE,
                "start_offset": start, "end_offset": start + len(ORIGINAL_MOTIVE),
                "reason": "只补充停留北港与寻找妹妹之间的因果。"}
            self.revised = True
        elif schema == "OutlinePatch":
            value = outline_patch(self.fixture["project_id"])
        else:
            raise RuntimeError(f"合成场景未定义模型输出契约：{schema}")
        return json.dumps(value, ensure_ascii=False)


def configure_specialists(client):
    response = client.post("/api/providers", json={"provider_type": "openai_compatible",
        "display_name": "确定性验收替身", "base_url": "http://127.0.0.1:19999", "api_key": ""})
    response.raise_for_status()
    model = client.post("/api/models", json={"provider_id": response.json()["provider_id"],
        "wire_model_id": "deterministic-scenario", "display_name": "确定性场景",
        "context_window": 128000, "max_output_tokens": 8192,
        "supports_structured": True, "supports_streaming": False,
        "price_input_per_1m": 0, "price_output_per_1m": 0})
    model.raise_for_status()
    config_id = model.json()["model_config_id"]
    for agent in ("plot_planner", "prose_writer", "reviewer_editor", "reviser", "outline_director"):
        client.put(f"/api/agents/{agent}/binding", json={"model_config_id": config_id}).raise_for_status()
    client.put("/api/capability-bindings/planning_reasoning", json={"model_config_id": config_id}).raise_for_status()


def operation(name, path, *, body=None, query=None, read=False, attachment_id=None):
    arguments = {"operation": name, "path": path, "reason": "核对合成场景的实际操作结果"}
    if body is not None:
        arguments["body"] = body
    if query is not None:
        arguments["query"] = query
    if attachment_id:
        arguments["attachment_id"] = attachment_id
    return ("read_workspace" if read else "execute_operation", arguments)


def discover(*names):
    return [("discover_operations", {"operation": name}) for name in names]


def open_result(view, chapter_id=None, **identity):
    arguments = {"view": view, "reason": "打开验收结果供作者核对", **identity}
    if chapter_id:
        arguments["chapter_id"] = chapter_id
    return [("open_workspace_view", arguments)]


def delegate(fixture, role, key, instruction, **parameters):
    return [("delegate_agent", {"agent_id": role,
        "chapter_id": fixture["chapters"][1 if role in {"reviewer_editor", "reviser"} else 0],
        "task_key": key, "instruction": instruction, "parameters": parameters})]


def inspect(key):
    return [("inspect_delegation", {"task_key": key, "wait_seconds": 1})]


def plan_checks(fixture, count):
    checks = []
    for index, chapter_id in enumerate(fixture["chapters"][:count]):
        checks.append({"item_id": f"title-{index}", "chapter_id": chapter_id, "field": "title", "kind": "equals", "expected": TITLES[index]})
        for field in ("content", "draft_content"):
            checks.append({"item_id": f"{field}-{index}", "chapter_id": chapter_id, "field": field, "kind": "unchanged"})
    return [("update_plan", {"steps": [{"title": "仅整理指定章节标题", "status": "in_progress"}],
        "goals": ["逐章保存目标标题"], "prohibitions": ["正文与草稿保持不变"], "acceptance": checks})]


def decisions(db, fixture, *, include_navigation=True):
    scenario, project = fixture["scenario"], fixture["project_id"]
    chapters = fixture["chapters"]
    update = "chapters.update_chapter"
    read = "GET /api/chapters/{chapter_id}"
    rename = lambda index: operation(update, {"chapter_id": chapters[index]}, body={"title": TITLES[index]})
    finish = "已核对实际保存结果及本次禁止修改的内容。"
    if scenario == "C02":
        move = "chapters.move_chapter"
        return [discover(update, move, read), [rename(1)], [operation(move, {"chapter_id": chapters[1]},
            body={"volume_id": fixture["volumes"][1], "expected_volume_id": fixture["volumes"][0]})],
            [operation(read, {"chapter_id": chapters[1]}, read=True)], open_result("chapter", chapters[1]), finish]
    if scenario == "C04":
        create, upload, content, search = "knowledge.create_library", "knowledge.import_document", "knowledge.document_content", "knowledge.search"
        def import_source(_):
            library_id = db.query_scalar("SELECT library_id FROM knowledge_libraries WHERE project_id=? AND name='航海资料库'", (project,))
            return [operation(upload, {"project_id": project}, body={"category": library_id}, attachment_id=fixture["attachment"]["attachment_id"])]
        def read_document(_):
            document_id = db.query_scalar("SELECT document_id FROM knowledge_documents WHERE project_id=?", (project,))
            fixture["document_id"] = document_id
            return [operation(search, {"project_id": project}, body={"query": "船舶吨位"}),
                operation(content, {"project_id": project, "document_id": document_id}, read=True)]
        return [discover(create, upload, content, search), [operation(create, {"project_id": project}, body={"name": "航海资料库"})],
            import_source, read_document, *([lambda _: open_result("knowledge", document_id=fixture["document_id"])] if include_navigation else []),
            f"资料已解析并保存。语义索引没有配置，已读取《{SOURCE_TITLE}》原文核对：运输船海燕号的核定载重吨位为三千吨。"]
    if scenario == "C05":
        create = "POST /api/projects/{project_id}/outline/coldstart/volume"
        def locate_outline(_):
            fixture["outline_asset_id"] = db.query_scalar("SELECT asset_id FROM outline_asset_projections WHERE project_id=?", (project,))
            return open_result("bible", asset_id=fixture["outline_asset_id"])
        return [[("read_settings", {})], discover(create), [operation(create, {"project_id": project})],
            [("read_outline", {})], *([locate_outline] if include_navigation else []), finish]
    if scenario == "C06":
        return [discover(read), [operation(read, {"chapter_id": chapters[0]}, read=True)], delegate(fixture, "plot_planner", "plan", "只规划第一章，不写正文，也不提取记忆。"),
            inspect("plan"), open_result("chapter", chapters[0]), "章节蓝图已核对，本次没有写正文。"]
    if scenario == "C07":
        blueprint = fixture["confirmed_blueprint"]
        completed = "已按批准的蓝图完成草稿，正式正文保持不变。"
        return [delegate(fixture, "prose_writer", "write", "复用已批准的第一章蓝图写作，保留原人审。",
            blueprint_job_id=blueprint["job_id"], blueprint_hash=blueprint["blueprint_hash"],
            generation_params={"candidate_count": 1, "revision_max_rounds": 0, "chapter_target_words": 3000, "chapter_word_tolerance": 0.3}),
            inspect("write"), open_result("chapter", chapters[0]), completed,
            # 浏览器查看人审内容期间主助手可能已到达待验收终点；人审完成唤醒后
            # 再查询原 job 并定位已保存草稿，不把这一轮缺失误判成模型调用失败。
            inspect("write"), open_result("chapter", chapters[0]), completed]
    if scenario == "C08":
        def revise(_):
            finding_ids = [row["finding_id"] for row in db.query_all("SELECT f.finding_id FROM findings f LEFT JOIN finding_supersessions s ON s.finding_id=f.finding_id WHERE f.chapter_id=? AND f.source_agent='reviewer_editor' AND f.category IN ('logic','character') AND s.finding_id IS NULL", (chapters[1],))]
            return delegate(fixture, "reviser", "revise", "只修审稿指出的人物动机问题，其他文字不动。", finding_ids=finding_ids)
        completed = "已依据当前审稿来源补充人物动机，其他文字保留。"
        return [delegate(fixture, "reviewer_editor", "review", "只检查第二章人物动机。"), inspect("review"),
            revise, inspect("revise"), open_result("chapter", chapters[1]), completed,
            inspect("revise"), open_result("chapter", chapters[1]), completed]
    if scenario == "C09":
        export = "POST /api/projects/{project_id}/export"
        return [discover(export), [operation(export, {"project_id": project})], "导出文件已生成，请通过执行记录中的下载入口获取。"]
    if scenario == "C11":
        evidence = "GET /api/projects/{project_id}/evidence"
        return [discover(evidence), [operation(evidence, {"project_id": project}, read=True, query={"kind": "asset", "object_id": fixture["canon_asset"], "source": "canon"}),
            operation(evidence, {"project_id": project}, read=True, query={"kind": "chapter", "object_id": chapters[0], "source": "canon"}),
            operation(evidence, {"project_id": project}, read=True, query={"kind": "chapter", "object_id": chapters[2], "source": "canon"})],
            open_result("chapter", chapters[2]),
            lambda messages: conflict_report(messages, fixture)]
    if scenario == "C12":
        return [plan_checks(fixture, 3), discover(update), [rename(index) for index in range(3)],
            open_result("chapter", chapters[0]), finish]
    if scenario == "C13":
        return [discover(update), [rename(index) for index in range(3)], [rename(3)],
            [rename(4)], open_result("chapter", chapters[4]), "第四章保持原状，其他四章标题已核对；追加要求保存在原任务。"]
    if scenario == "C14":
        return [discover(update), [rename(0)], discover(update, read), [operation(read, {"chapter_id": chapters[0]}, read=True)],
            [rename(0)], open_result("chapter", chapters[0]), "参数拒绝后已重读章节与契约，标题修改成功，正文未动。"]
    raise ValueError("此场景由基础浏览器验收负责。")


def conflict_report(messages, fixture):
    sources = []
    for message in messages:
        if message["role"] != "tool":
            continue
        data = json.loads(message["content"]).get("data") or {}
        page = data.get("data") or {}
        if page.get("content_hash"):
            sources.append(f"{page['object_id']}，版本 {page['version']}，hash {page['content_hash']}：{page['text']}")
    assert len(sources) == 3
    return "读取范围：第一章、第三卷第三章及林舟正式人物设定，均为 canon。候选设定没有作为正式事实。\n" + "\n".join(sources) + "\n冲突：左眼已失明，却单用左眼辨识旗号。本次只报告问题，未修改正文和设定。"
