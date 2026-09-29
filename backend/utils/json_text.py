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


def fence_body(lines: list[str]) -> list[str]:
    """首行是 ``` 时，取它与**第一个**收尾 ``` 之间的行；没有收尾就取到末尾。

    此前各处的写法是「末行也是 ``` 才去掉末行」。模型在代码块之后再附一段说明
    （「以上是本次近纲更新，主要调整了……」）时，末行是说明文字，于是收尾的 ```
    与说明都留在正文里，`json.loads` 在 JSON 结束的下一行第 1 列报 Extra data。
    真实模型长跑第 5 章，大纲导演三次重试全是这个错，整章失败。

    代码块之后的文字在外壳外面，本来就不是结果，丢掉它不是「尽力解析」。
    """
    for index in range(1, len(lines)):
        if lines[index].strip().startswith("```"):
            return lines[1:index]
    return lines[1:]


def strip_json_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    return "\n".join(fence_body(stripped.splitlines())).strip()
