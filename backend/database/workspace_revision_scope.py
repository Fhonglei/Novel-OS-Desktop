"""识别明确的章节暂停范围；不推断模糊指令，也不让模型自行放宽保护。"""

import re


def chapter_references(value):
    found = set()
    if isinstance(value, dict):
        if isinstance(value.get("chapter_id"), str):
            found.add(value["chapter_id"])
        if isinstance(value.get("chapter_ids"), list):
            found.update(item for item in value["chapter_ids"] if isinstance(item, str))
        for child in value.values():
            found.update(chapter_references(child))
    elif isinstance(value, list):
        for child in value:
            found.update(chapter_references(child))
    return found


def _resolve_number(db, project_id, word):
    digits = {value: index for index, value in enumerate("零一二三四五六七八九")}
    if word.isdecimal():
        number = int(word)
    elif re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", word):
        left, right = word.split("十", 1)
        number = (digits.get(left, 1) * 10) + digits.get(right, 0)
    else:
        number = digits.get(word)
    if number is None or number <= 0:
        return None
    rows = db.query_all("SELECT chapter_id FROM chapters WHERE project_id=? AND chapter_number=?", (project_id, number))
    return {rows[0]["chapter_id"]} if len(rows) == 1 else None


def protected_chapters_for_revision(db, project_id, content):
    # 仅这一无歧义句式可保留范围外授权；更复杂的要求仍需重新核对旧计划。
    match = re.fullmatch(r"\s*第([0-9]+|[一二三四五六七八九十]+)章(?:先别动|先不要改|不要修改|暂时别动)[，,；;\s]*(?:其他|其余)继续[，,；;。\s]*(?:已经改好的保留[。\s]*)?", content)
    return _resolve_number(db, project_id, match.group(1)) if match else None


def released_chapters_for_revision(db, project_id, content):
    match = re.fullmatch(r"\s*第([0-9]+|[一二三四五六七八九十]+)章(?:可以继续修改|可以继续改标题|恢复修改)[。\s]*", content)
    return _resolve_number(db, project_id, match.group(1)) if match else None
