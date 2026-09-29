"""正文类字段：不剥首尾空白。

多数 DTO 设了 `str_strip_whitespace=True`，对标题、目标、名字这类短文本是对的
（粘贴时常带首尾空白）。但它同样作用于章节正文：中文小说每段开头的全角缩进
「　　」在首段就是字符串开头，会被剥掉；结尾换行也会被剥掉。而且剥在**请求**
模型上，存进数据库的已经是剥过的版本——每次自动保存都把首段缩进永久删掉一次。

差异片段与修订补丁更要原样：剥过的片段拼不回原文，剥过的补丁原文定位不到。

用法：正文类字段标注为 `ProseText`，字段级设置会覆盖模型级的
`str_strip_whitespace`（`tests/test_prose_whitespace.py` 钉住这一点）。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import StringConstraints

ProseText = Annotated[str, StringConstraints(strip_whitespace=False)]
