"""模型文本输出里的 JSON：剥掉 Markdown 代码块外壳。

与 `agents/checkers.py` 等五个 Agent 里各自那份逻辑同义（首行 ``` 开头就去掉首行，
末行也是 ``` 就一并去掉）。只剥外壳，不做「从一段话里找出第一个花括号」那种
尽力解析：外壳是确定的格式约定，猜正文里哪段是 JSON 会把说明文字里的示例当成结果。

单独成模块是因为 CrewAI 那两条路（`workflows/editorial_adapter.py`、
`workflows/adapters.py` 的规划 Crew）原先没有这一步：Crew 成员不走
`response_format`，模型把结果包进 ```json 代码块时，`json.loads` 在第 1 个字符
就失败，整章随之失败。2026-09-29 真实整章实测，三位审校里两位包了代码块。
"""

from __future__ import annotations


def strip_json_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    body = lines[1:-1] if len(lines) >= 2 and lines[-1].strip().startswith("```") else lines[1:]
    return "\n".join(body).strip()
