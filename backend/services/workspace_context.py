"""压缩模型输入的副本；原工具结果与协议完整对话继续保留在 SQLite。"""

import json


def compact_messages(messages, *, records, contract, max_chars=80000):
    if len(json.dumps(messages, ensure_ascii=False)) <= max_chars:
        return messages
    actions = {row["logical_action_id"] for row in records}
    by_call = {}
    round_number = 0
    for message in messages:
        if message["role"] == "assistant":
            round_number += 1
            for i, call in enumerate(message.get("tool_calls", [])):
                action_id = f"round-{round_number}:tool-{i}"
                if action_id in actions:
                    by_call[call["id"]] = action_id
    output = []
    for message in messages:
        item = dict(message)
        if item["role"] == "tool" and len(item.get("content", "")) > 4000:
            item["content"] = json.dumps({"truncated": True, "preview": item["content"][:3000],
                "action_id": by_call.get(item["tool_call_id"]),
                "message": "这是截断预览，不代表已经阅读全文。使用 read_task_record 按 action_id 和 offset 回读完整结果。"}, ensure_ascii=False)
        output.append(item)
    # 按完整 assistant/tool 组移除较早交换，不能留下缺少结果的工具调用。
    removed = False
    while len(json.dumps(output, ensure_ascii=False)) > max_chars:
        starts = [i for i, item in enumerate(output) if item["role"] == "assistant"]
        if len(starts) <= 3:
            raise ValueError("原始要求和最近完整工具轮次已超过上下文预算，请缩小调查范围后追加要求；原记录已保留。")
        first, end = starts[0], starts[1]
        # 作者追加的要求保留，不随工具历史压缩丢失。
        output[first:end] = [item for item in output[first:end] if item["role"] == "user"]
        removed = True
    if removed:
        # 开始时的全作品哈希只供服务器终验，不能挤占模型上下文。
        summary = {"task_contract": {key: value for key, value in contract.items() if key != "initial_chapters"}, "recent_actions": [
            {key: row[key] for key in ("logical_action_id", "operation_key", "state")} for row in records[-35:]],
            "message": "较早轮次已压缩。执行记录才是完成事实；不要重新创建已成功对象。调用 read_task_record 列举和回读原记录。"}
        output.insert(1, {"role": "user", "content": json.dumps(summary, ensure_ascii=False)})
    if len(json.dumps(output, ensure_ascii=False)) > max_chars:
        raise ValueError("任务要求和最近证据超过上下文预算，请缩小范围；完整记录仍可回读。")
    return output
