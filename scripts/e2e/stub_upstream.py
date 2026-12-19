"""本地 OpenAI 兼容桩上游，用于端到端实测。

## 为什么用真 HTTP 服务而不是 MockTransport

`httpx.MockTransport` 只能注进连接测试端点（models_router 的 `_http_transport`），
生产调用路径 `build_provider()` 走的是真 socket。要实测「章节生成这条链能不能
跑通」，就得让它真发请求——litellm 的请求构造、Base URL 拼接、重试层、
超时归类，这些恰恰是最容易出问题的地方，而它们全在 MockTransport 之外。

## 桩返回什么

按 `response_format`/schema 里的字段名判断是哪个 Agent 在问，返回**结构上
合法**的最小 JSON；没有 schema 的请求返回一段中文正文。桩不产出好文笔——
它验的是管线，不是模型。文笔那部分只能靠真实上游。
"""

from __future__ import annotations

import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: 每次请求都记一笔，跑完用来断言「谁被调了、发了什么」。
CALLS: list[dict[str, Any]] = []
_LOCK = threading.Lock()

#: 设成一个目录，就把每次请求的**完整 messages** 落到那里。
#:
#: 默认只记字符数：prompt 动辄一万八千字，全量落盘会让 CALLS 变得没法读，
#: 而绝大多数跑法只关心「谁被调了、带了多大的 prompt」。
#:
#: 但有一类问题只有全文才答得出——「上下文组装到底把什么喂给了模型」。
#: 章节生成的正文质量首先取决于这个：设定、近纲、前文摘要、禁改约束
#: 有没有真进 prompt。所以留一个开关，而不是每次都写或每次都不写。
DUMP_DIR_ENV = "NOVEL_OS_E2E_DUMP_DIR"


def _walk_required(schema: dict[str, Any], prompt: str = "") -> dict[str, Any]:
    """按 JSON Schema 造一个最小合法对象。

    只处理本项目实际用到的构造：object / array / string / number / integer /
    boolean / enum / anyOf-带-null。碰到 $ref 就顺着 $defs 找。

    `prompt` 用来挑枚举值：真实模型会按任务要求选，桩只能猜。恒取第一个
    候选会让「任务要 near_term、桩给 volume」这种矛盾输出被业务校验拒掉，
    那是桩的毛病而不是被测代码的毛病。所以让 prompt 里出现过的枚举值优先。
    """
    return _build(schema, schema.get("$defs", {}), depth=0, prompt=prompt)


def _satisfy_string_constraints(node: dict[str, Any]) -> str | None:
    """字段带 pattern / format 时造一个真能过校验的值。

    本项目的 schema 里这两类约束都很常见：`base_draft_hash` 是
    `^[0-9a-f]{64}$`，若干枚举式字段写成 `^(plant|payoff)$` 而不是 enum，
    还有 `created_at: datetime`。占位中文串一个都过不了。
    """
    fmt = node.get("format")
    if fmt in ("date-time", "datetime"):
        return "2026-01-01T00:00:00+00:00"
    if fmt == "date":
        return "2026-01-01"
    if fmt == "uuid":
        return "00000000-0000-4000-8000-000000000000"

    pattern = node.get("pattern")
    if not isinstance(pattern, str):
        return None

    # `^(a|b|c)$` 这种写法等价于 enum，取第一支。
    alternation = re.fullmatch(r"\^\(([^()]+)\)\$", pattern)
    if alternation:
        return alternation.group(1).split("|")[0]

    # `^[0-9a-f]{64}$` 这种：按字符类的第一个可用字符重复到指定长度。
    charclass = re.fullmatch(r"\^\[([^\]]+)\]\{(\d+)\}\$", pattern)
    if charclass:
        body, count = charclass.group(1), int(charclass.group(2))
        sample = "0" if "0-9" in body else body[0]
        return sample * count

    return None


def _pick_enum(values: list[Any], prompt: str) -> Any:
    """从枚举候选里挑一个：prompt 里提到过的优先，同时命中取最长的。

    取最长是为了让 `near_term` 赢过 `volume`——两者都可能出现在 prompt 里，
    但更具体的那个才是任务真正要求的层级。
    """
    mentioned = [v for v in values if isinstance(v, str) and v in prompt]
    if mentioned:
        return max(mentioned, key=len)
    return values[0]


def _build(
    node: dict[str, Any], defs: dict[str, Any], depth: int, prompt: str = ""
) -> Any:
    if depth > 12:
        return None
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        return _build(defs.get(name, {}), defs, depth + 1, prompt)
    if "enum" in node and node["enum"]:
        return _pick_enum(list(node["enum"]), prompt)
    if "const" in node:
        return node["const"]

    kind = node.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), kind[0])

    if kind is None:
        for key in ("anyOf", "oneOf", "allOf"):
            if key in node:
                # 优先选非 null 的那一支：可空字段给 null 会让「必填但可空」
                # 的字段看起来是缺的。
                for branch in node[key]:
                    if branch.get("type") != "null":
                        return _build(branch, defs, depth + 1, prompt)
        return None

    if kind == "object":
        result: dict[str, Any] = {}
        props = node.get("properties", {})
        required = node.get("required", list(props))
        for name in required:
            if name in props:
                result[name] = _build(props[name], defs, depth + 1, prompt)
        # 跨字段校验器要求的可选字段。它们不在 required 里（Pydantic 只把
        # 无默认值的字段列进去），但 model_validator 会按 level 反过来要求，
        # 例如近纲必须带覆盖范围。桩不知道业务规则，就把这类范围字段一并填上。
        for name in ("covers_from", "covers_to", "volume_number"):
            if name in props and name not in result:
                result[name] = _build(props[name], defs, depth + 1, prompt)
        return result
    if kind == "array":
        items = node.get("items", {})
        minimum = int(node.get("minItems", 1) or 1)
        one = _build(items, defs, depth + 1, prompt)
        return [one for _ in range(max(1, minimum))]
    if kind == "string":
        # pattern 与 format 都是硬约束，中文占位串一律不满足。
        satisfied = _satisfy_string_constraints(node)
        if satisfied is not None:
            return satisfied
        # 长度下限要满足：不少 Agent 的字段有 min_length，给空串会被校验拒。
        least = int(node.get("minLength", 0) or 0)
        text = "桩内容：这是本地桩上游生成的占位文本，用于验证管线连通。"
        while len(text) < least:
            text += "继续补足长度以满足字段下限。"
        return text
    if kind == "integer":
        return int(node.get("minimum", 1) or 1)
    if kind == "number":
        low = float(node.get("minimum", 0) or 0)
        high = node.get("maximum")
        return low if high is None else min(low + 0.5, float(high))
    if kind == "boolean":
        return False
    return None


def _summary_from_prompt(prompt: str) -> dict[str, Any]:
    """从真实摘要输入取完整原文证据，不能用占位句冒充已核验记忆。"""
    begin = "<summary_source_text>\n"
    end = "\n</summary_source_text>"
    _, found, after = prompt.partition(begin)
    source, closed, _ = after.rpartition(end)
    if not found or not closed or not source.strip():
        raise ValueError("摘要桩没有找到 summarizer 模板的原始正文边界，拒绝伪造证据。")
    paragraphs = [match for match in re.finditer(r"[^\r\n]+", source) if match.group().strip()]
    selected = paragraphs[-1]
    start, finish = selected.span()
    if finish - start > 2000:
        # 整章没有换行时按完整句子选结尾，生产验证器会附带相邻句。
        boundaries = [start]
        boundaries.extend(start + match.end() for match in re.finditer(r'[。！？!?]+[”’」』"\']*', selected.group()))
        if source[boundaries[-1]:finish].strip():
            boundaries.append(finish)
        start, finish = boundaries[-2:]
    quote = source[start:finish]
    if not quote.strip() or len(quote) > 2000:
        raise ValueError("摘要桩无法在长度上限内选择完整原文片段。")
    return {
        "summary": "本地桩摘录的章节结尾：" + quote[:1800],
        "key_points": [], "covered_chars": len(source),
        "evidence": [{"quote": quote, "span_start": start, "span_end": finish}],
    }


def _schema_in_prompt(prompt: str) -> dict[str, Any] | None:
    """从 prompt 里抠出一段 JSON Schema。

    CrewAI 的 Task 没有 `response_format`，结构要求写在 `expected_output`
    里；编辑部 Crew 直接把 `Finding.model_json_schema()` 序列化进去。
    这里找带 `"properties"` 的那个 JSON 对象。
    """
    if '"properties"' not in prompt:
        return None
    for start in (m.start() for m in re.finditer(r"\{", prompt)):
        depth = 0
        for index in range(start, len(prompt)):
            char = prompt[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(prompt[start:index + 1])
                    except ValueError:
                        break
                    if isinstance(parsed, dict) and "properties" in parsed:
                        return parsed
                    break
    return None


#: prompt 里点名要的字段 → 桩给什么值。只放「用中文说明结构」的那几处。
_NAMED_SHAPES: tuple[tuple[tuple[str, ...], dict[str, Any]], ...] = (
    (
        ("scene_list", "key_beats", "chapter_goal"),
        {
            "scene_list": [
                {
                    "scene_id": "s1",
                    "summary": "渡口交接：沈砚等人，对方索要铜印。",
                    "pov": "沈砚",
                    "location": "雾河渡口",
                },
                {
                    "scene_id": "s2",
                    "summary": "交出铜印后得知前任持有者已死。",
                    "pov": "沈砚",
                    "location": "雾河渡口",
                },
            ],
            "key_beats": [
                "沈砚在雾里等待，交接迟迟不来。",
                "对方现身，索要七年前埋下的铜印。",
                "沈砚交出铜印，同时问出前任持有者的下场。",
                "得知对方已死，沈砚意识到自己成了下一个。",
            ],
            "chapter_goal": "让沈砚交出铜印，并在章末揭出「持有者会死」这条威胁。",
            # 六个字段全部必填非空（`ReaderPull`），且两个枚举取值封闭：
            # question_resolution 只有 resolved/partial/escalated，
            # hook_type 只有 suspense/crisis/twist/promise/emotion。
            "reader_pull": {
                "opening_hook": "开篇用「雾里等一个不会先开口的人」立刻造出对峙感。",
                "central_question": "沈砚交出铜印之后，会不会成为下一个死者？",
                "question_resolution": "escalated",
                "ending_hook": "「死了。」那人说，「所以才轮到你。」",
                "hook_type": "crisis",
                "expectation_curve": "先让读者以为这是一次交接，收尾时翻成一次死亡通知。",
            },
        },
    ),
)


def _excerpt_from_prompt(prompt: str) -> str:
    """从 prompt 里截一段「正文里真实存在」的文本，给修订补丁当锚点。

    桩生成的正文是 `_PROSE` 的重复，所以它的第一句一定在待修订正文里。
    prompt 里没有的话（别的 Agent 复用了同名字段）就退回截 prompt 本身的
    一段——总之必须是原文，不能是概述：Agent 会在正文里查找这段文本，
    找不到就拒绝补丁。
    """
    first = _PROSE.split("。", 1)[0] + "。"
    if first in prompt:
        return first
    stripped = prompt.strip()
    return stripped[:24] or "桩锚点"


def _named_fields_in_prompt(prompt: str) -> dict[str, Any] | None:
    """prompt 用中文点名了字段时，按名字给一份对应的对象。"""
    for keys, shape in _NAMED_SHAPES:
        if all(key in prompt for key in keys):
            return json.loads(json.dumps(shape))  # 深拷贝，别让调用方改到常量
    return None


_PROSE = (
    "夜里三点，河面上的雾还没散。沈砚把船桨横在膝上，听着水声一寸一寸地退。"
    "他知道对岸有人在等，也知道那个人不会先开口——过去七年都是这样。\n\n"
    "「你带来了吗。」声音从芦苇后头浮出来，很轻，像怕惊动什么。\n\n"
    "沈砚没答。他把手伸进怀里，摸到那枚铜印的边角，凉得像刚从井里捞出来。"
    "七年前他把它埋进祠堂的砖缝里，以为这辈子不会再碰。现在它重新回到掌心，"
    "重量和记忆里一模一样。\n\n"
    "「先说清楚，」他终于开口，「拿走它的人，后来怎么了。」\n\n"
    "对岸沉默了很久。雾里有一点火光亮起来，又很快掐灭。"
    "「死了。」那人说，「所以才轮到你。」"
)


#: 正文写手 v2 模板 OUTPUT 段的第一句（截断续写指令里也有）。桩不 import 后端，
#: 所以照抄一份；模板改了这句，桩会把写手请求答成别的东西，e2e 随即失败。
PLAIN_PROSE_MARKER = "只输出正文本身"

#: 与 schemas.writing.HookType 同序。桩不 import 后端：它要能独立起。
_HOOK_TYPES = ("suspense", "crisis", "twist", "promise", "emotion")


def _outline_patch_from_prompt(prompt: str) -> dict[str, Any]:
    """按真实大纲任务构造提案，避免把示例 ID 当成当前项目。"""
    task = None
    for match in re.finditer(r'\{\s*"project_id"\s*:', prompt):
        try:
            candidate, _ = json.JSONDecoder().raw_decode(prompt[match.start():])
        except ValueError:
            continue
        if isinstance(candidate, dict) and {
            "project_id", "patch_id", "required_level", "objective", "target_status",
        }.issubset(candidate):
            task = candidate
            break
    if task is None:
        raise ValueError("本地桩未找到真实的 OutlineDirectorTask，不能伪造大纲归属与范围。")

    draft = {
        "level": task["required_level"],
        "name": "本地桩后续章节规划",
        "content": "依据已提交正文继续追查渡口线索，后续安排待作者确认。",
        "covers_from": task.get("covers_from"),
        "covers_to": task.get("covers_to"),
        "volume_number": task.get("volume_number"),
        "beats": ["沿已有线索推进调查，并核对相关人物的行动。"],
        "narrative_lines": task.get("narrative_lines") or [],
    }
    item: dict[str, Any] = {
        "operation": "create", "draft": draft, "target_status": task["target_status"],
    }
    # 滚动任务已有可更新近纲时，沿用快照中的 ID 与 revision。
    for existing in task.get("existing_outlines") or []:
        if (
            task["required_level"] == "near_term"
            and existing.get("level") == "near_term"
            and existing.get("status") == "plan"
            and existing.get("covers_from") is not None
            and existing.get("covers_to") is not None
            and existing["covers_from"] <= task["covers_to"]
            and existing["covers_to"] >= task["covers_from"]
        ):
            item.update(
                operation="update", asset_id=existing["asset_id"],
                expected_revision=existing["revision"],
            )
            break
    return {
        "project_id": task["project_id"], "patch_id": task["patch_id"],
        "items": [item], "reason": "本地桩核验大纲归属、章节范围与待确认提案通路。",
        "requires_user_confirm": True,
    }


def _obey_hook_history(payload: Any, prompt: str) -> Any:
    """像一个听话的模型：prompt 说「必须换一种 hook_type」时就换一种。

    规划 Crew 的任务描述里有前几章的钩子历史（`workflows.adapters._render_hook_history`），
    蓝图网关 B1.e 按同一份历史拒绝连续同类。桩原先恒给同一种，多章长跑到第 3 章
    必被拒——那验的是桩不听话，不是管线。换成「提示里点名的最近那种」之外的第一种。
    """
    if "必须换一种 hook_type" not in prompt or not isinstance(payload, dict):
        return payload
    blueprint = payload.get("chapter_blueprint", payload)
    reader_pull = blueprint.get("reader_pull") if isinstance(blueprint, dict) else None
    if not isinstance(reader_pull, dict):
        return payload
    marker = prompt.split("前几章的章末钩子类型（从近到远）：", 1)[-1]
    recent = next((h for h in _HOOK_TYPES if f"（{h}）" in marker[:80]), None)
    reader_pull["hook_type"] = next(h for h in _HOOK_TYPES if h != recent)
    return payload


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # 别把日志刷进 stderr
        return

    def do_GET(self) -> None:  # noqa: N802 —— BaseHTTPRequestHandler 的约定
        """`/v1/models`：模型发现与部分连接测试会打这里。"""
        if self.path.rstrip("/").endswith("/models"):
            self._json({"data": [{"id": "stub-writer", "owned_by": "stub"}]})
        else:
            self._json({"ok": True})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length", "0") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}

        with _LOCK:
            CALLS.append({
                "path": self.path,
                "model": body.get("model"),
                "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens"),
                "temperature": body.get("temperature"),
                "has_schema": "response_format" in body,
                "schema_title": (((body.get("response_format") or {}).get("json_schema") or {}).get("schema") or {}).get("title"),
                #: 这次请求带了几个工具。驱动脚本靠它断言「工具真的进了请求体」
                #: —— `drop_params=True` 会静默丢参数，而丢掉 tools 的表现是
                #: 「AI 光说不做」且没有任何报错。
                "tool_count": len(body.get("tools") or []),
                #: 正文写手 v2 的纯文本请求（不带 Schema，`schema_title` 为空）。
                "plain_prose": "response_format" not in body and any(
                    PLAIN_PROSE_MARKER in str(m.get("content", "")) for m in body.get("messages", [])
                ),
                "prompt_chars": sum(
                    len(str(m.get("content", ""))) for m in body.get("messages", [])
                ),
            })
            index = len(CALLS)
        self._dump(index, body)

        if self.path.rstrip("/").endswith("/embeddings"):
            inputs = body.get("input")
            count = len(inputs) if isinstance(inputs, list) else 1
            self._json({
                "object": "list",
                "data": [
                    {"object": "embedding", "index": i, "embedding": [0.01] * 8}
                    for i in range(count)
                ],
                "model": body.get("model", "stub-embed"),
                "usage": {"prompt_tokens": 8, "total_tokens": 8},
            })
            return

        # 带 `tools` 的请求走工具循环那条路，它要的不是结构化 JSON 而是
        # 一次工具调用（或一段最终答复）。
        if body.get("tools"):
            self._json(self._tool_round(body))
            return

        content = self._answer(body)
        self._json({
            "id": "chatcmpl-stub",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model", "stub-writer"),
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 800, "total_tokens": 2000},
        })

    def _tool_round(self, body: dict[str, Any]) -> dict[str, Any]:
        """工具循环的一轮回包。

        ## 桩按什么决定这一轮做什么

        看 `messages` 里已经有几条 `role="tool"` 的结果 —— 那就是「已经调过
        几轮」。据此走一条固定剧本：

            第 0 轮（还没有任何工具结果）→ read_settings
            第 1 轮（已有 1 条结果）    → ask_user，带两个选项
            第 2 轮                    → propose_settings，两条设定
            第 3 轮及以后               → 一段最终答复

        ## 为什么用固定剧本而不是「读懂 prompt 再决定」

        桩读不懂中文指令（README 的「它不能告诉你什么」那节记着同样的局限）。
        而这条链要验的是**管线**：工具定义有没有真的进请求体、工具调用有没有
        被适配器解析出来、结果有没有回到下一轮、暂停有没有让循环停下来。
        这些都与「模型选得对不对」无关。

        剧本刻意覆盖三类工具各一次：只读、提问、写入。少任何一类，对应的
        分支就没走过 —— 而写入那一类正是闸门所在。
        """
        messages = body.get("messages") or []
        tool_rounds = sum(
            1 for m in messages if str(m.get("role", "")) == "tool"
        )
        available = {
            str((t.get("function") or {}).get("name"))
            for t in body.get("tools") or []
        }

        # 用户已经答过题材了吗？
        #
        # ## 为什么要看这个，而不是只数 tool 结果
        #
        # 循环每轮 `run()` 都从「只有当前这句用户话」的线程开始 —— 上一轮的
        # 历史在**系统提示的 `recent_turns`** 里，不在 messages 里。这是刻意的
        # 设计：上一轮的工具结果可能已经过期（用户在两轮之间改了设定），
        # 每轮重新取比复用旧结果安全。
        #
        # 于是只数 tool 结果的话，第二次提问会从剧本第 0 步重新开始，
        # 桩会把题材问第二遍。真实模型不会 —— 它读 `recent_turns` 就知道
        # 问过了。
        #
        # ## 为什么只看 role="user" 的消息
        #
        # 第一版扫的是整个请求体，结果**恒为真** —— prompt 的 EXAMPLES 段里
        # 就写着「东方玄幻」和「宗门」（那是给模型看的示例），而系统提示包含
        # 整份 prompt。于是桩第一轮就跳到提交设定，`ask_user` 那条链一次都
        # 没走过。
        #
        # 这类假阳性在桩里格外危险：它让被验的链**看起来通了**，
        # 而实际上是桩自己走错了路。
        user_said = " ".join(
            str(m.get("content") or "")
            for m in messages
            if str(m.get("role", "")) == "user"
        )
        already_answered = "东方玄幻" in user_said and "宗门" in user_said

        script: list[tuple[str, dict[str, Any]]] = [
            ("read_settings", {}),
            ("ask_user", {
                "question": "题材定哪个？",
                "options": [
                    {
                        "label": "东方玄幻",
                        "fills": "我想写东方玄幻，宗门与灵气那一套，主角一路突破境界。",
                        "description": "宗门、灵气、大道争锋",
                    },
                    {
                        "label": "都市悬疑",
                        "fills": "我想写都市悬疑，现代背景，案件推理加暗线阴谋。",
                        "description": "现代都市，案件与阴谋",
                    },
                ],
            }),
            ("propose_settings", {
                "items": [
                    {
                        "asset_type": "character",
                        "name": "桩造的主角",
                        "content": "这条设定由端到端桩生成，长度足以通过契约校验。",
                        "rationale": "桩按固定剧本产出，用于验证闸门是否生效。",
                    },
                    {
                        "asset_type": "world_rule",
                        "name": "桩造的世界规则",
                        "content": "这条世界规则同样由桩生成，仅用于管线验证。",
                        "rationale": "桩按固定剧本产出。",
                    },
                ],
            }),
        ]

        # 用户已经答过题材，就跳过 ask_user 那一步。
        #
        # 只跳这一步，不整段跳到最后：第二轮仍要先 `read_settings`
        # ——那正是 prompt 第 2 条要求的（提设定之前必须先看现有设定），
        # 而这一步能验证「提设定之前真的查过」这条链。
        if already_answered:
            script = [item for item in script if item[0] != "ask_user"]

        if tool_rounds < len(script):
            name, args = script[tool_rounds]
            if name in available:
                return {
                    "id": "chatcmpl-stub-tools",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body.get("model", "stub-writer"),
                    "choices": [{
                        "index": 0,
                        # content 为 null：真实上游决定调工具时就是这个形状，
                        # 而它曾经会被本项目的适配器判成 EMPTY_RESPONSE。
                        # 桩必须复现这一点，否则那个缺陷在 e2e 里也照不出来。
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": f"call_stub_{tool_rounds}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args, ensure_ascii=False),
                                },
                            }],
                        },
                        "finish_reason": "tool_calls",
                    }],
                    "usage": {
                        "prompt_tokens": 900, "completion_tokens": 120,
                        "total_tokens": 1020,
                    },
                }

        return {
            "id": "chatcmpl-stub-final",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model", "stub-writer"),
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "桩已按剧本走完工具循环，这是最终答复。",
                },
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": 1100, "completion_tokens": 60, "total_tokens": 1160,
            },
        }

    def _answer(self, body: dict[str, Any]) -> str:
        """按请求里能找到的结构线索作答，找不到就给一段正文。

        三种线索，按可靠程度排序：

        1. `response_format.json_schema.schema`——`BaseAgent` 走的结构化输出。
        2. prompt 正文里嵌的 JSON Schema——CrewAI 的 Crew 没有 response_format，
           它把结构要求写进 `expected_output`（编辑部 Crew 直接塞了
           `Finding.model_json_schema()`）。
        3. prompt 里点名了字段——Planning Crew 只用中文说「至少包含
           scene_list、key_beats、chapter_goal」。真实模型照做，桩得认出来。

        第 3 种只能按字段名硬编。这是桩的局限而不是被测代码的：真实模型
        读得懂那句中文。
        """
        fmt = body.get("response_format") or {}
        schema = (fmt.get("json_schema") or {}).get("schema")
        prompt = " ".join(str(m.get("content", "")) for m in body.get("messages", []))
        if isinstance(schema, dict) and schema.get("title") == "ChapterPlanBundle":
            blueprint = json.loads(json.dumps(_NAMED_SHAPES[0][1]))
            # 编辑过的蓝图仍归作者所有；补齐计划时不能被桩默认场景覆盖。
            for match in re.finditer(r'"confirmed_blueprint"\s*:\s*', prompt):
                try:
                    confirmed, _ = json.JSONDecoder().raw_decode(prompt[match.end():])
                except ValueError:
                    continue
                if isinstance(confirmed, dict) and confirmed:
                    blueprint = confirmed
                    break
            payload = {
                "chapter_blueprint": blueprint,
                "pacing_plan": {"tension_curve": [0.4, 0.8]},
                "foreshadow_plan": {"plant": [], "payoff": [], "items": []},
                "character_constraints": [{
                    "kind": "knowledge", "rule": "沈砚只能依据已经获知的信息行动。", "severity": "major",
                }],
                "worldbuilding_constraints": [],
            }
            return json.dumps(_obey_hook_history(payload, prompt), ensure_ascii=False)
        if isinstance(schema, dict) and schema.get("title") == "ComprehensiveReviewReport":
            # 明确给出两份空清单，验证综合输出协议；桩不对文笔质量作判断。
            return json.dumps({
                "perspective": "comprehensive", "findings": [], "truth_events": [],
                "summary": "本地桩验证综合审稿输出结构。",
            }, ensure_ascii=False)
        wants_array = False
        if isinstance(schema, dict) and schema.get("title") == "OutlinePatch":
            return json.dumps(_outline_patch_from_prompt(prompt), ensure_ascii=False)
        if not schema and PLAIN_PROSE_MARKER in prompt:
            # 正文写手 v2：不带 Schema，只要正文本身。必须排在字段名匹配之前——
            # 写手 prompt 里嵌着蓝图，`scene_list` 等字段名都在，往下走会答成一份蓝图。
            return self._plausible({"content": ""}, body)["content"]
        if not (isinstance(schema, dict) and schema):
            schema = _schema_in_prompt(prompt)
            # prompt 里给的 Schema 描述的是「一个元素」，外层要的可能是数组
            # （编辑部 Crew 就是这样：一次审校产出多条意见）。按 prompt 的
            # 措辞判断，别自己假定。
            wants_array = bool(schema) and ("JSON 数组" in prompt or "JSON array" in prompt)
        if isinstance(schema, dict) and schema:
            if schema.get("title") == "ChapterSummary" or {
                "summary", "key_points", "covered_chars", "evidence"
            } <= set(schema.get("properties", {})):
                return json.dumps(_summary_from_prompt(prompt), ensure_ascii=False)
            payload = _walk_required(schema, prompt)
            payload = _obey_hook_history(self._plausible(payload, body), prompt)
            if wants_array:
                payload = [payload]
            return json.dumps(payload, ensure_ascii=False)

        named = _named_fields_in_prompt(prompt)
        if named is not None:
            return json.dumps(_obey_hook_history(self._plausible(named, body), prompt), ensure_ascii=False)
        return _PROSE

    @staticmethod
    def _plausible(payload: Any, body: dict[str, Any]) -> Any:
        """把几个「结构合法但内容荒谬」的字段替成像样的值。

        正文字段尤其重要：`content` 若是占位串，字数闸门会判它太短，
        管线会在字数校验那里失败——那不是我们要测的东西。
        """
        if not isinstance(payload, dict):
            return payload
        prompt = " ".join(str(m.get("content", "")) for m in body.get("messages", []))
        target = 3000
        match = re.search(r"(\d{3,5})\s*字", prompt)
        if match:
            target = int(match.group(1))
        long_text = (_PROSE + "\n\n") * (target // len(_PROSE) + 2)

        for key in ("content", "prose", "text", "chapter_text", "body", "draft"):
            if key in payload and isinstance(payload[key], str):
                payload[key] = long_text[: target + 200]

        # 意图判断：按用户那句话认意图，并取出话里点明的章号。
        #
        # ## 为什么意图不能交给 _pick_enum
        #
        # 16 个意图值全印在 prompt 的意图清单里（`_generate_intent_catalog`），
        # 而 `_pick_enum` 在同时命中时取最长的——实测恒选
        # `create_candidate_proposal`（25 字符，比 `start_chapter_creation`
        # 长 3）。也就是说：不管用户说什么，桩都答「存为候选提案」，
        # 创作那条分支永远走不到。
        #
        # 这属于文件头列的第 3 类桩侧局限：真实模型读得懂中文指令，桩只能硬编。
        #
        # ## chapter_number 为什么也要桩来给
        #
        # 它是可选字段（anyOf int/null，默认 null），`_walk_required` 只造必填
        # 项，所以桩天然给 null。而 null 会走服务层「回落到当前打开的章」那条
        # 分支——于是验的变成「没给章号也能走通」，不是「给了能不能送到向导」。
        #
        # ## 桩给了 ≠ 真模型会给
        #
        # 桩用正则取数，真模型靠读 prompt 第 9 条。桩通过只说明**管线**接得住
        # 这个数字。所以驱动脚本里那几条 assert 的措辞必须是「管线」，
        # 不能写成「模型会」。后者只有真上游能回答。
        # 判据是 `intent` 在不在，**不能**再加一条 `chapter_number in payload`：
        # 它是可选字段，而 `_walk_required` 只造 required 里的项（见那个函数），
        # 所以它永远不在 payload 里，那样写整段都不会执行。
        if "intent" in payload:
            said = re.search(r"第\s*(\d{1,4})\s*章", prompt)
            wants_creation = bool(said) and any(
                word in prompt for word in ("生成第", "写第", "开始写", "创作第")
            )
            if wants_creation and said is not None:
                payload["intent"] = "start_chapter_creation"
                payload["chapter_number"] = int(said.group(1))
            else:
                # 别的意图一律不带章号：契约里有一条对称校验器，非创作意图携带
                # 章号会被 ValidationError 拒——那正是它要防的事（「第 3 章讲了
                # 什么」里的 3 不该拿去启动第 3 章的生成）。
                payload["chapter_number"] = None

        # 修订补丁：`original_text` 必须是待修订正文里真实存在的一段，
        # 区间长度必须等于它的字数（`RevisionPatch.validate_span`）。
        # 桩从 prompt 里截一段正文当锚点——它拿不到别的正文来源。
        if "original_text" in payload and "start_offset" in payload:
            excerpt = _excerpt_from_prompt(prompt)
            payload["original_text"] = excerpt
            payload["start_offset"] = 0
            payload["end_offset"] = len(excerpt)
            if isinstance(payload.get("replacement_text"), str):
                payload["replacement_text"] = excerpt + "（桩修订：补一句收束。）"
        return payload

    @staticmethod
    def _dump(index: int, body: dict[str, Any]) -> None:
        """把完整请求体落盘，供人工检查上下文组装。

        文件名带序号与模型名，配合 `CALLS` 的同序下标对照着看。
        写失败一律吞掉：这是诊断旁路，不该让被测管线因为落盘出错而失败。
        """
        target = os.environ.get(DUMP_DIR_ENV)
        if not target:
            return
        try:
            directory = Path(target)
            directory.mkdir(parents=True, exist_ok=True)
            name = f"{index:02d}-{body.get('model') or 'unknown'}.json"
            (directory / name).write_text(
                json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001 - 诊断旁路，任何原因都不该影响主链
            pass

    def _json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(port: int = 0) -> ThreadingHTTPServer:
    """起桩并返回 server；实际端口读 `server.server_address[1]`。

    默认 `port=0` 让内核挑空闲端口。写死端口的话，本机开着 dev server 时
    会撞 `WinError 10048`，而调用方看到的表现是「桩没起来」或更糟的
    「后端连不上上游」——一个诊断工具最不该有的就是会谎报病因的失败模式。
    """
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    srv = serve()
    print(f"桩上游在 http://127.0.0.1:{srv.server_address[1]}")
    threading.Event().wait()
