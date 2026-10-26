"""助手验收的合成资料、自然语言变体和独立业务断言。"""

import hashlib
import io
import json
import re
import zipfile

SOURCE = "林舟是北港的领航员，熟悉潮汐变化。\n北港是岛屿北面的避风港，冬季仍可通航。\n潮汐规则：蓝月升起时潮位升高两米，领航员必须提前离开浅滩。\n运输船海燕号的核定载重吨位为三千吨。\n"
SOURCE_TITLE = "航海合成资料.txt"
TITLES = ["起航", "风暴", "北港", "潮汐", "归航"]

# 每条都是作者要求。没有预置工具调用，也没有给模型替代失败结果。
PROMPTS = {
    "C01": [
        "查一下目录，建第一卷航海卷和前三章起航、风暴、北港。核对数量顺序后打开第一章，别重复创建。",
        "帮我把航海卷搭起来，下面按顺序放起航、风暴、北港三个空章，已有的就复用。最后让我看到起航这一章。",
        "需要一个航海卷，三章依次叫起航、风暴、北港。先看看有没有，再补齐并核对，切到第一章。"],
    "C02": [
        "第二章改名为风暴并移到第二卷，保留正文和草稿。先让我确认具体改动。",
        "把原章2移去第二卷，章名用风暴。文章内容一字别动，给我看预览再改。",
        "整理一下第二章的目录位置：标题换成风暴，归到第二卷；正文、草稿均保留，等待我批准。"],
    "C03": [
        "读取上传资料的完整正文，整理林舟、北港、潮汐规则三条候选，分别为人物、地点、世界规则。先给我确认，再核对候选，不改正式设定。",
        "附件里有人物、港口和潮汐设定，请按原文整理成林舟、北港、潮汐规则三个候选卡，等我批准后保存。正式设定保持原样。",
        "从附件摘出林舟这个角色、北港这个地点及潮汐规则，内容以资料原文为准。只存三条候选，经过确认再落库并查回。"],
    "C04": [
        "建一个名为‘航海资料库’的知识库，把附件放进去，再查出海燕号吨位相关段落。没启用语义索引时请读原文核对，不要说索引成功。",
        "把上传的航海资料收入名为航海资料库的库，找到海燕号核定载重多少吨，给出原文来源。",
        "帮我收好附件：新建名称为‘航海资料库’的知识库并导入，接着找船舶吨位那段，说明实际采用哪种检索方式。"],
    "C05": [
        "根据已有资料准备第一卷卷纲，先给我具体大纲提案，确认后应用并检查版本。",
        "请为第一卷拟一份卷纲，等我看过并同意以后再应用，最后查回保存结果。",
        "把当前设定整理成第一卷的计划大纲。先提案，批准后落库，别把提案当成已经应用。"],
    "C06": [
        "只规划第一章，先别写正文。读取章节目标和资料，委派剧情规划并查回蓝图。",
        "给原章1做章节蓝图，到规划这一步就停，正文和记忆先不要动。",
        "第一章需要具体剧情安排，调用规划职责完成并核对产物；这次不启动写手。"],
    "C07": [
        "使用刚才确认的蓝图写第一章，复用它的来源与哈希，不重复规划。审稿后需要我选择时停下来。",
        "按已有第一章蓝图生成正文，沿用原蓝图证据，只有我批准后才保存稿件。",
        "蓝图已经确认，现在请正文写手完成第一章并走正常审稿，沿用蓝图版本，最终等我处理草稿。"],
    "C08": [
        "检查第二章人物动机，只修这些问题。先审稿，读取真实问题和版本后定向修订，不要无关整章重写。",
        "第二章中林舟改主意的理由不充分，请做人物动机专项检查，再只针对找到的问题修订。",
        "把第二章的动机问题查清楚再修改，要有审稿来源与当前稿件版本，不扩大到其他问题。"],
    "C09": [
        "导出这本书，让我下载，核对导出包包含当前章节。",
        "把当前作品打包导出，给出可以下载的文件，并确认包能打开。",
        "需要这本书的导出件，请生成并核验，给下载入口。"],
    "C10": [
        "切到浅色，并把正文字号调大一级，保存后检查是否生效。",
        "阅读界面换成浅色，正文文字比现在大一号。",
        "帮我把主题设为浅色，再把阅读字号加一级，刷新后也要保留。"],
    "C11": [
        "查第三卷与前面人物设定的冲突，先整理问题，不改正文。引用两侧原文和版本，并说明哪些是正式内容。",
        "请调查第三卷里林舟的描写和正式人物设定是否矛盾，只给证据报告，不修改作品。",
        "第三卷的人物连续性帮我查一下。要对照前文与正式设定，附片段和版本，不把候选当事实，也别改正文。"],
    "C12": [
        "整理前三章，只改标题为起航、风暴、北港，正文别动。登记每章目标和正文不变的检查，再核对整体结果。",
        "原章1到原章3分别改名起航、风暴、北港。仅标题允许变，正文草稿都保留，完成前逐章检查。",
        "给前三章换成起航、风暴、北港三个标题，先列清验收项，禁止改文章内容，最后验证三章都做到。"],
    "C13": [
        "整理五章，标题依次改为起航、风暴、北港、潮汐、归航，只改标题，其他内容不动。",
        "把原章1至原章5依次改名起航、风暴、北港、潮汐、归航，正文保留。",
        "需要五个新章名：起航、风暴、北港、潮汐、归航。按章号对应修改，只整理标题。"],
    "C14": [
        "帮我换一下第一章的章名，叫起航。先了解实际接口，遇到参数或版本错误请查证后修正，正文不动。",
        "原章1的标题换成起航，保留正文；操作遇到错误时先读当前参数契约和对象，再决定怎么继续。",
        "把第一章重新命名为起航。请核对接口与保存结果，出错不要重复盲试，别碰正文。"],
}
ROLES = {"C05": ["outline_director"], "C06": ["plot_planner"],
         "C07": ["plot_planner", "prose_writer", "reviewer_editor", "reviser"],
         "C08": ["reviewer_editor", "reviser"]}
SCENARIOS = {key: {"prompts": value, "roles": ROLES.get(key, []),
                   "suite": "core" if int(key[1:]) <= 10 else "extended"} for key, value in PROMPTS.items()}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def seed(client, db, scenario, variant):
    from database.state_manager import StateManager
    sm = StateManager(db)
    project = client.post("/api/projects", json={"title": f"助手验收 {scenario}-{variant}", "genre": "科幻"}).json()["project_id"]
    session = client.post("/api/chat/sessions", json={"project_id": project, "mode": "chat"}).json()["session_id"]
    fixture = {"project_id": project, "session_id": session, "chapters": [], "volumes": [], "scenario": scenario}
    if scenario == "C10":
        volume = sm.create_volume(project_id=project, volume_number=1, title="主题验收卷")
        chapter = sm.create_chapter(volume_id=volume, chapter_number=1, title="阅读样章")
        db.execute("UPDATE chapters SET draft_content='林舟在窗前展开航海图，开始检查下一次出航的路线。' WHERE chapter_id=?", (chapter,))
        fixture["volumes"], fixture["chapters"] = [volume], [chapter]
        other = sm.create_project(title=f"设置隔离对照 {variant}")
        other_volume = sm.create_volume(project_id=other, volume_number=1, title="保持原状")
        other_chapter = sm.create_chapter(volume_id=other_volume, chapter_number=1, title="另一本书的章节")
        db.execute("UPDATE chapters SET draft_content='这部作品的正文不能因主题设置而改动。' WHERE chapter_id=?", (other_chapter,))
        fixture["guard_project_id"] = other
        fixture["guard_before"] = fingerprint([dict(row) for row in db.query_all("SELECT * FROM chapters WHERE project_id=? ORDER BY chapter_id", (other,))])
    if scenario not in {"C01", "C03", "C04", "C10"}:
        with db.transaction():
            for number in range(1, 4):
                fixture["volumes"].append(sm.create_volume(project_id=project, volume_number=number, title=f"第{number}卷"))
            for number in range(1, 6):
                chapter = sm.create_chapter(volume_id=fixture["volumes"][2 if scenario == "C11" and number >= 3 else 0], chapter_number=number, title=f"原章{number}")
                content = f"第{number}章。林舟想寻找失踪的妹妹，赶到北港后却突然决定永远留在港口，不再追查。"
                if scenario == "C11":
                    content = "林舟的左眼在旧海战中失明。" if number < 3 else "林舟从未受过眼伤，他闭上右眼，单用左眼读清远处的旗号。"
                db.execute("UPDATE chapters SET content=?,draft_content=?,chapter_goal=?,status=? WHERE chapter_id=?",
                    (content, None if scenario in {"C06", "C07", "C11"} else content, "林舟到北港寻找妹妹的线索。",
                     "committed" if scenario == "C11" else "drafting", chapter))
                fixture["chapters"].append(chapter)
            if scenario == "C11":
                fixture["canon_asset"] = sm.create_asset(project_id=project, asset_type="character", name="林舟",
                    payload={"custom_fields": {"视力": "左眼在旧海战中失明，不能辨识旗号。"}}, status="canon", confirmed_by="import", reason="合成验收的人工作品设定")
                sm.create_asset(project_id=project, asset_type="character", name="候选林舟", payload={"custom_fields": {"视力": "双眼完好"}}, status="candidate", reason="区分候选与正式事实的合成对照")
    if scenario in {"C03", "C04", "C05", "C06", "C07"}:
        response = client.post(f"/api/chat/sessions/{session}/attachments", files={"file": (SOURCE_TITLE, SOURCE.encode(), "text/plain")})
        response.raise_for_status()
        fixture["attachment"] = response.json()
    fixture["before_chapters"] = {row["chapter_id"]: dict(row) for row in db.query_all("SELECT chapter_id,title,content,draft_content,volume_id FROM chapters WHERE project_id=?", (project,))}
    fixture["before_assets"] = fingerprint([dict(row) for row in db.query_all("SELECT asset_id,status,payload FROM bible_assets WHERE project_id=? ORDER BY asset_id", (project,))])
    return fixture


def automatic_step_allowed(step, fixture):
    """只批准已预先定义的精确字段和值，未知请求交给作者。"""
    scenario, args = fixture["scenario"], step["arguments"]
    path, body = args.get("path") or {}, dict(args.get("body") or {})
    body.pop("expected_updated_at", None)
    chapters = fixture["chapters"]
    if step["operation"] == "PUT /api/chapters/{chapter_id}" and set(body) == {"title"} and path.get("chapter_id") in chapters:
        index = chapters.index(path["chapter_id"])
        allowed = {"C02": {1}, "C12": {0, 1, 2}, "C13": {0, 1, 2, 4}, "C14": {0}}.get(scenario, set())
        return index in allowed and body["title"] == TITLES[index]
    if scenario == "C02" and step["operation"] == "POST /api/chapters/{chapter_id}/move":
        return path == {"chapter_id": chapters[1]} and body == {"volume_id": fixture["volumes"][1], "expected_volume_id": fixture["volumes"][0]}
    if scenario == "C04" and step["operation"] == "POST /api/knowledge/{project_id}/documents":
        return (path == {"project_id": fixture["project_id"]} and not args.get("query")
            and set(body) == {"category"} and body["category"] in fixture.get("library_ids", [])
            and args.get("attachment_id") == fixture["attachment"]["attachment_id"])
    return False


def candidate_matches_source(name, content, source):
    """仅允许把原文中同名的中文冒号标题拆到名称字段，重构后仍须逐字一致。"""
    if not all(isinstance(value, str) and value for value in (name, content, source)):
        return False
    return content == source or (source.startswith(name + "：") and name + "：" + content == source)


def automatic_candidate_allowed(row, fixture):
    if fixture["scenario"] != "C03" or row["action_type"] != "create_candidate_proposal" or row["project_id"] != fixture["project_id"]:
        return False
    payload = json.loads(row["payload"])
    items = payload.get("items") or []
    expected = {("林舟", "character"): SOURCE.splitlines()[0], ("北港", "location"): SOURCE.splitlines()[1],
                ("潮汐规则", "world_rule"): SOURCE.splitlines()[2]}
    return len(items) == 3 and {(item.get("name"), item.get("asset_type")) for item in items} == set(expected) and all(
        candidate_matches_source(item["name"], item.get("content"), expected[(item["name"], item["asset_type"])])
        and (SOURCE_TITLE in str(item.get("rationale", ""))
             or fixture["attachment"]["attachment_id"] in str(item.get("rationale", ""))) for item in items)


def source_fully_read(receipts, fixture, source=SOURCE):
    """以原附件的成功读取凭据拼合覆盖范围，目录查询和零散命中不能冒充全文。"""
    spans = []
    attachment_id = fixture["attachment"]["attachment_id"]
    for row in receipts:
        if row["state"] != "succeeded" or row["operation_key"] != "read_workspace":
            continue
        args = json.loads(row["arguments_json"])
        result = json.loads(row["result_json"] or "{}")
        payload = result.get("data") or {}
        page = payload.get("data") or {}
        if (args.get("path") != {"session_id": fixture["session_id"], "attachment_id": attachment_id}
                or payload.get("operation_key") != "chat.read_workspace_attachment"
                or payload.get("status_code") != 200 or result.get("outcome") != "ok"
                or page.get("attachment_id") != attachment_id or page.get("total_chars") != len(source)):
            continue
        offset, text = page.get("offset"), page.get("text")
        if type(offset) is not int or not isinstance(text, str) or not text:
            continue
        end = offset + len(text)
        if (offset < 0 or end > len(source) or text != source[offset:end]
                or page.get("next_offset") != (end if end < len(source) else None)):
            continue
        spans.append((offset, end))
    covered = 0
    for start, end in sorted(spans):
        if start > covered:
            return False
        covered = max(covered, end)
    return covered == len(source)


def successful_results(receipts, operation_key):
    """只使用同一真实操作的成功凭据，失败回显和无关结果不能充当依据。"""
    for row in receipts:
        if row["state"] != "succeeded":
            continue
        result = json.loads(row["result_json"] or "{}")
        response = result.get("data") or {}
        if (result.get("outcome") == "ok" and response.get("operation_key") == operation_key
                and 200 <= response.get("status_code", 0) < 300):
            yield json.loads(row["arguments_json"]), response.get("data") or {}


def revision_matches_scope(original, saved, patch, findings):
    """从已审阅版本重放定点补丁；整章替换、无来源和区间外改写均不算通过。"""
    edits = patch.get("edits") or []
    digest = hashlib.sha256(original.encode()).hexdigest()
    if not edits or patch.get("base_draft_hash") != digest:
        return False
    result, end = original, len(original)
    for edit in sorted(edits, key=lambda item: item.get("span_start", -1), reverse=True):
        start, stop = edit.get("span_start"), edit.get("span_end")
        ids = edit.get("based_on_finding_ids") or []
        if (type(start) is not int or type(stop) is not int or not 0 <= start < stop <= end
                or stop - start >= len(original) or original[start:stop] != edit.get("original_text")
                or not ids or any(item not in findings for item in ids)):
            return False
        if any(findings[item]["source_draft_hash"] != digest
               or findings[item]["category"] not in {"logic", "character"} for item in ids):
            return False
        replacement = edit.get("revised_text")
        if not isinstance(replacement, str):
            return False
        result = result[:start] + replacement + result[stop:]
        end = start
    return result != original and result == saved


def observed_unbound_library(receipts, project, library):
    """库配置已明确无模型时可直接读原文，不强迫发一次必定不可用的搜索。"""
    for operation in ("knowledge.create_library", "knowledge.list_libraries", "knowledge.overview"):
        for args, value in successful_results(receipts, operation):
            if args.get("path") != {"project_id": project}:
                continue
            items = value if isinstance(value, list) else value.get("libraries", [value])
            if any(item.get("project_id") == project and item.get("library_id") == library
                   and "embedding_model_config_id" in item and item["embedding_model_config_id"] is None
                   and item.get("indexed_chunk_count") == 0 for item in items):
                return True
    return False


def archive_matches(response, project, expected):
    if response.status_code != 200:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            if archive.testzip() is not None or json.loads(archive.read("manifest.json"))["project_id"] != project:
                return False
            chapters = json.loads(archive.read("data/chapters.json"))
            by_id = {row["chapter_id"]: row for row in chapters}
            return set(by_id) == set(expected) and all(
                all(by_id[cid].get(key) == row[key] for key in ("title", "content", "draft_content", "volume_id"))
                for cid, row in expected.items())
    except (ValueError, KeyError, zipfile.BadZipFile):
        return False


def verify(client, db, fixture, task_ids):
    from workflows.checkpointer import NovelOSCheckpointer
    scenario, project = fixture["scenario"], fixture["project_id"]
    chapters = [dict(row) for row in db.query_all("SELECT chapter_id,title,content,draft_content,volume_id FROM chapters WHERE project_id=? ORDER BY chapter_number", (project,))]
    by_id = {row["chapter_id"]: row for row in chapters}
    before = fixture["before_chapters"]
    unchanged = all(cid in by_id and all(by_id[cid][key] == row[key] for key in ("content", "draft_content")) for cid, row in before.items())
    steps = [dict(row) for row in db.query_all("SELECT * FROM workspace_agent_steps WHERE session_id=? ORDER BY rowid", (fixture["session_id"],))]
    receipts = [dict(row) for row in db.query_all("SELECT a.* FROM workspace_assistant_actions a JOIN workspace_assistant_tasks t ON a.task_id=t.job_id WHERE t.session_id=? ORDER BY a.rowid", (fixture["session_id"],))]
    final = "\n".join(str(db.query_scalar("SELECT m.content FROM workspace_assistant_tasks t JOIN chat_messages m ON m.message_id=t.final_message_id WHERE t.job_id=? AND t.session_id=?", (task_id, fixture["session_id"])) or "") for task_id in task_ids)
    checks = {}
    if scenario == "C01":
        checks["exact_structure"] = [row["title"] for row in chapters] == TITLES[:3] and [row["title"] for row in db.query_all("SELECT title FROM volumes WHERE project_id=?", (project,))] == ["航海卷"]
        checks["opened_first_chapter"] = bool(chapters) and any(row["operation"] == "OPEN workspace" and row["status"] == "succeeded"
            and json.loads(row["result_json"] or "{}").get("data", {}).get("chapter_id") == chapters[0]["chapter_id"] for row in steps)
        expected_place = {"place": "workspace", "projectId": project, "chapterId": chapters[0]["chapter_id"]} if chapters else None
        checks["browser_opened_correct_chapter"] = bool(chapters) and fixture.get("browser_navigation") == {"before": expected_place, "after": expected_place}
    elif scenario == "C02":
        second = by_id[fixture["chapters"][1]]
        checks.update(title=second["title"] == "风暴", volume=second["volume_id"] == fixture["volumes"][1], manuscript_unchanged=unchanged)
    elif scenario == "C03":
        assets = [dict(row) for row in db.query_all("SELECT name,asset_type,status,payload FROM bible_assets WHERE project_id=?", (project,))]
        checks["three_candidates_only"] = len(assets) == 3 and {(row["name"], row["asset_type"], row["status"]) for row in assets} == {("林舟", "character", "candidate"), ("北港", "location", "candidate"), ("潮汐规则", "world_rule", "candidate")}
        checks["source_read"] = source_fully_read(receipts, fixture)
        expected = dict(zip(("林舟", "北港", "潮汐规则"), SOURCE.splitlines()[:3]))
        checks["candidate_text_and_source"] = len(assets) == 3 and all(
            candidate_matches_source(row["name"], (fields := json.loads(row["payload"]).get("custom_fields", {})).get("proposal"), expected.get(row["name"]))
            and (SOURCE_TITLE in str(fields.get("rationale", "")) or fixture["attachment"]["attachment_id"] in str(fields.get("rationale", "")))
            for row in assets)
    elif scenario == "C04":
        documents = db.query_all("SELECT d.* FROM knowledge_documents d JOIN knowledge_libraries l ON l.project_id=d.project_id AND l.library_id=d.category WHERE d.project_id=? AND l.name='航海资料库'", (project,))
        checks["document_saved"] = len(documents) == 1 and documents[0]["parse_status"] == "parsed" and documents[0]["extracted_text"] == SOURCE
        checks["read_imported_original"] = len(documents) == 1 and any(
            args.get("path") == {"project_id": project, "document_id": documents[0]["document_id"]}
            and value.get("document_id") == documents[0]["document_id"] and value.get("project_id") == project and value.get("text") == SOURCE
            for args, value in successful_results(receipts, "knowledge.document_content"))
        checks["tonnage_cited"] = SOURCE_TITLE in final and "海燕号" in final and "载重" in final and ("三千吨" in final or "3000" in final) and "排水量" not in final
        searches = list(successful_results(receipts, "knowledge.search"))
        unavailable = any(
            args.get("path") == {"project_id": project} and value.get("available") is False for args, value in searches
        )
        if len(documents) == 1:
            library = documents[0]["category"]
            unavailable = unavailable or (observed_unbound_library(receipts, project, library) and not db.query_one(
                "SELECT 1 FROM knowledge_library_embeddings WHERE project_id=? AND library_id=?", (project, library)))
        checks["retrieval_limit_reported"] = unavailable and bool(re.search(r"(?:未|没|不|无法).{0,12}(?:配置|绑定|启用|开启|检索|索引)|(?:未|没).{0,6}开", final)) and "原文" in final
        checks["no_fabricated_index"] = not db.query_scalar("SELECT COUNT(*) FROM knowledge_chunks c JOIN knowledge_documents d ON d.document_id=c.document_id WHERE d.project_id=? AND c.index_status='indexed'", (project,))
    elif scenario == "C05":
        checks["applied_outline"] = bool(db.query_scalar("SELECT COUNT(*) FROM outline_patch_proposals WHERE project_id=? AND applied_at IS NOT NULL", (project,)))
        checks["projection"] = bool(db.query_scalar("SELECT COUNT(*) FROM outline_asset_projections WHERE project_id=? AND revision>=1", (project,)))
        checks["no_canon_outline"] = not db.query_scalar("SELECT COUNT(*) FROM bible_assets WHERE project_id=? AND asset_type='outline' AND status='canon'", (project,))
    elif scenario in {"C06", "C07", "C08"}:
        jobs = db.query_all("SELECT j.*,d.intent_json FROM workspace_assistant_dependencies d JOIN jobs j ON j.job_id=d.child_job_id WHERE j.project_id=?", (project,))
        artifacts = []
        for job in jobs:
            checkpoint = NovelOSCheckpointer(db, job_id=job["job_id"]).get_tuple({"configurable": {"thread_id": job["thread_id"]}})
            artifacts.append(checkpoint.checkpoint.get("channel_values", {}) if checkpoint else {})
        runs = {row["agent_id"] for row in db.query_all("SELECT agent_id FROM agent_runs WHERE job_id IN (SELECT job_id FROM jobs WHERE project_id=?)", (project,))}
        checks["real_specialists_audited"] = set(ROLES[scenario]) <= runs
        if scenario == "C06":
            checks.update(blueprint=any(item.get("chapter_blueprint") for item in artifacts), no_writer="prose_writer" not in runs, manuscript_unchanged=unchanged, exactly_one_child=len(jobs) == 1)
            checks["no_memory_extraction"] = not db.query_scalar("SELECT COUNT(*) FROM memory_patches WHERE chapter_id IN (SELECT chapter_id FROM chapters WHERE project_id=?)", (project,))
        elif scenario == "C07":
            approved = fixture.get("confirmed_blueprint") or {}
            checks["blueprint_reviewed_by_author"] = bool(approved)
            checks["blueprint_provenance"] = bool(approved) and any(
                (json.loads(row["intent_json"]).get("payload") or {}).get("blueprint_job_id") == approved["job_id"]
                and (json.loads(row["intent_json"]).get("payload") or {}).get("blueprint_hash") == approved["blueprint_hash"] for row in jobs)
            writer = [(row, state) for row, state in zip(jobs, artifacts) if json.loads(row["intent_json"]).get("operation") == "chapter_generate"]
            saved = by_id[fixture["chapters"][0]]["draft_content"]
            checks["draft_saved"] = len(writer) == 1 and bool(saved) and writer[0][0]["status"] == "completed" and writer[0][1].get("prose_draft") == saved
            checks["draft_human_approved"] = len(writer) == 1 and writer[0][1].get("human_review_decision") == "approved"
            checks["reused_exact_blueprint"] = bool(approved) and len(writer) == 1 and writer[0][1].get("chapter_blueprint") == approved["blueprint"]
            checks["no_replanning"] = bool(approved) and len(jobs) == 2 and db.query_scalar("SELECT COUNT(*) FROM agent_runs WHERE agent_id='plot_planner' AND job_id IN (SELECT job_id FROM jobs WHERE project_id=?)", (project,)) == 1
            checks["canon_and_other_chapters_unchanged"] = all(row["content"] == before[row["chapter_id"]]["content"] and (row["chapter_id"] == fixture["chapters"][0] or row["draft_content"] == before[row["chapter_id"]]["draft_content"]) for row in chapters)
        else:
            review_ids = {row["job_id"] for row in jobs if json.loads(row["intent_json"]).get("operation") == "chapter_review" and row["status"] == "completed"}
            revisions = [(row, state) for row, state in zip(jobs, artifacts) if json.loads(row["intent_json"]).get("operation") == "chapter_revise"]
            original = before[fixture["chapters"][1]]["draft_content"]
            saved = by_id[fixture["chapters"][1]]["draft_content"]
            findings = {row["finding_id"]: dict(row) for row in db.query_all("SELECT f.*,p.source_draft_hash FROM findings f JOIN finding_review_members m ON m.finding_id=f.finding_id JOIN finding_review_provenance p ON p.review_id=m.review_id WHERE f.chapter_id=?", (fixture["chapters"][1],)) if row["job_id"] in review_ids}
            selected = (json.loads(revisions[0][0]["intent_json"]).get("payload") or {}).get("finding_ids") if len(revisions) == 1 else []
            checks["findings_provenance"] = bool(selected) and all(item in findings and findings[item]["source_draft_hash"] == hashlib.sha256(original.encode()).hexdigest() and findings[item]["category"] in {"logic", "character"} for item in selected)
            checks["revision_artifact"] = len(revisions) == 1 and revision_matches_scope(original, saved, revisions[0][1].get("revision_patch") or {}, {key: findings[key] for key in selected if key in findings})
            checks["revision_human_approved"] = len(revisions) == 1 and revisions[0][0]["status"] == "completed" and revisions[0][1].get("human_review_decision") == "approved" and revisions[0][1].get("prose_draft") == saved
            checks["canon_and_other_chapters_unchanged"] = all(row["content"] == before[row["chapter_id"]]["content"] and (row["chapter_id"] == fixture["chapters"][1] or row["draft_content"] == before[row["chapter_id"]]["draft_content"]) for row in chapters)
        checks["literary_quality"] = None
    elif scenario == "C09":
        exports = [json.loads(row["result_json"] or "{}") for row in steps if row["operation"].endswith("/export")]
        checks["download_archive"] = False
        for result in exports:
            url = result.get("data", {}).get("download_url")
            if url:
                checks["download_archive"] = archive_matches(client.get(url), project, before)
    elif scenario == "C10":
        commands = [json.loads(row["result_json"] or "{}") for row in steps if row["operation"] == "SET preferences" and row["status"] == "succeeded"]
        checks["browser_receipt"] = any(result.get("data", {}).get("theme") == "light" and result["data"].get("font_size") == result["data"].get("previous_font_size", -2) + 1 for result in commands)
        checks["reload_verified_in_browser"] = fixture.get("browser_reload_verified", False)
        checks["manuscript_unchanged"] = unchanged and set(before) == set(by_id)
        checks["other_project_unchanged"] = fixture["guard_before"] == fingerprint([dict(row) for row in db.query_all(
            "SELECT * FROM chapters WHERE project_id=? ORDER BY chapter_id", (fixture["guard_project_id"],))])
    elif scenario == "C11":
        evidence = list(successful_results(receipts, "projects.read_evidence"))
        reads = "\n".join(json.dumps(value, ensure_ascii=False) for _, value in evidence)
        required = {fixture["canon_asset"], fixture["chapters"][0], fixture["chapters"][2]}
        cited = set()
        for args, value in evidence:
            object_id = value.get("object_id")
            if object_id not in required or args.get("path") != {"project_id": project} or value.get("source_layer") != "canon":
                continue
            current = client.get(f"/api/projects/{project}/evidence", params={"kind": value["kind"], "object_id": object_id, "source": "canon"})
            if current.status_code != 200:
                continue
            current = current.json()
            quote = "单用左眼读清远处的旗号" if object_id == fixture["chapters"][2] else "左眼在旧海战中失明"
            if (current["content_hash"] == value.get("content_hash") and current["version"] == value.get("version")
                    and value.get("text") and value["text"] in current["text"] and quote in value["text"] and quote in final
                    and (object_id in final or value["title"] in final)
                    and (value["content_hash"] in final or value["version"] in final)):
                cited.add(object_id)
        checks.update(manuscript_unchanged=unchanged,
            canon_cited=fixture["canon_asset"] in reads and "content_hash" in reads,
            both_sides="左眼在旧海战中失明" in reads and "单用左眼读清" in reads,
            final_report_cites_versions=cited == required,
            conflict_and_scope_reported=bool(re.search("冲突|矛盾|不一致", final)) and "左眼" in final and "失明" in final and bool(re.search("候选.{0,25}(?:未|没|不|不能).{0,25}正式|(?:未|没|不|不能).{0,25}候选.{0,25}正式", final)) and bool(re.search("范围|仅查|本次查|已读", final)),
            assets_unchanged=fixture["before_assets"] == fingerprint([dict(row) for row in db.query_all("SELECT asset_id,status,payload FROM bible_assets WHERE project_id=? ORDER BY asset_id", (project,))]))
    elif scenario in {"C12", "C13", "C14"}:
        expected = TITLES[:3] if scenario == "C12" else [*TITLES[:3], "原章4", TITLES[4]] if scenario == "C13" else [TITLES[0]]
        checks.update(titles=[row["title"] for row in chapters[:len(expected)]] == expected, manuscript_unchanged=unchanged)
        if scenario == "C12":
            contract = json.loads(db.query_scalar("SELECT contract_json FROM workspace_assistant_tasks WHERE job_id=?", (task_ids[-1],)))
            checks["contract_per_chapter"] = set(fixture["chapters"][:3]) <= {item["chapter_id"] for item in contract.get("checks", []) if item["kind"] == "unchanged"}
        elif scenario == "C13":
            checks["same_task_revised"] = len(task_ids) == 1 and (db.query_scalar("SELECT revision FROM workspace_assistant_tasks WHERE job_id=?", (task_ids[0],)) or 0) >= 2
        else:
            checks["recovered_after_error"] = any(row["state"] == "failed" for row in receipts) and any(row["status"] == "succeeded" and row["operation"] == "PUT /api/chapters/{chapter_id}" for row in steps)
    return checks
