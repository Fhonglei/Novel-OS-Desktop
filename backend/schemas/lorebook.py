"""Lorebook 条目契约。

规格依据：
- 第 11.1 节：条目字段清单（entry_id、title、content、tags、weight、scope、
  always_on、max_tokens、enabled）。
- 第 11.2 节：标签命中的 Lorebook 按 weight 降序注入，优先于语义检索。
- 第 26.3 节：GET / POST /api/projects/{id}/lorebook、PUT /api/lorebook/{entry_id}。

## Lorebook 与 Story Bible 的区别

**Lorebook 是注入规则，不是设定本身。**

Story Bible 的 `bible_assets` 回答「这本书里有什么设定」，
Lorebook 回答「什么时候把哪段文字塞进 prompt」。

一条 Lorebook 可以由某个资产派生（`source_asset_id`），也可以是独立的
写作提示（「写战斗时多用短句」）——后者不是小说内的事实，
放进 Story Bible 会污染 Canon 的定义。

因此 Lorebook 没有 canon / plan / candidate 分层：它不是事实，
只有「启用」与「不启用」。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator

_DTO = ConfigDict(extra="forbid", protected_namespaces=(), str_strip_whitespace=True)


class LorebookScope(str, Enum):
    """注入范围（规格 11.1 的 `scope`：全局 / 卷 / 章节范围）。"""

    GLOBAL = "global"    # 全书都注入
    VOLUME = "volume"    # 只在指定卷内注入
    CHAPTER = "chapter"  # 只在指定章节注入


#: 权重取值范围。规格 11.1 只说 weight「决定注入优先级」，没给范围。
#:
#: 取 0 到 1000、默认 100：给用户两个方向都有调整余量，
#: 又不至于大到让相对关系失去意义。裁剪时组内按 -weight 排序，
#: 所以高权重条目在前、低权重先被丢。
WEIGHT_MIN = 0
WEIGHT_MAX = 1000
WEIGHT_DEFAULT = 100


class LorebookCreateRequest(BaseModel):
    """新建条目（规格 26.3 `POST /api/projects/{id}/lorebook`）。"""

    model_config = _DTO

    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    #: 触发标签。命中任一标签即注入（规格 11.2 第 3 项）。
    tags: list[str] = Field(default_factory=list)
    weight: int = Field(default=WEIGHT_DEFAULT, ge=WEIGHT_MIN, le=WEIGHT_MAX)
    scope: LorebookScope = LorebookScope.GLOBAL
    #: scope 为 volume / chapter 时指向对应的 volume_id / chapter_id。
    scope_ref_id: str | None = None
    #: 是否常驻注入（规格 11.2 第 4 项）。
    always_on: bool = False
    #: 单条注入上限（规格 11.1）。超出时尾部截断并记入 truncated_sources。
    max_tokens: int | None = Field(default=None, gt=0)
    enabled: bool = True
    #: 由哪个 Story Bible 资产派生。独立的写作提示留空。
    source_asset_id: str | None = None

    @model_validator(mode="after")
    def check_scope_ref_present(self) -> LorebookCreateRequest:
        if self.scope is not LorebookScope.GLOBAL and not self.scope_ref_id:
            raise ValueError(
                f"注入范围是「{self.scope.value}」时必须填写 scope_ref_id，"
                "否则无法判断这条设定该在哪一卷或哪一章生效。"
            )
        return self

    @model_validator(mode="after")
    def check_reachable(self) -> LorebookCreateRequest:
        """既没有标签又不常驻的条目永远不会被注入。

        这几乎总是用户漏填了标签。不拦下来的话，他会在几天后困惑
        「我明明加了设定，为什么生成时完全没体现」——而那时很难想到
        是标签为空导致的（规格 23.1：不允许静默失败）。
        """
        cleaned = [t for t in self.tags if t.strip()]
        if not cleaned and not self.always_on:
            raise ValueError(
                "这条设定既没有触发标签，也没有设为常驻注入，"
                "因此永远不会进入上下文。请至少填一个标签，"
                "或把 always_on 设为 true。"
            )
        return self


class LorebookUpdateRequest(BaseModel):
    """修改条目（规格 26.3 `PUT /api/lorebook/{entry_id}`）。

    全部字段可选，只传要改的。`tags=None` 表示不动标签，
    `tags=[]` 表示清空——两者必须能区分。
    """

    model_config = _DTO

    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, min_length=1)
    tags: list[str] | None = None
    weight: int | None = Field(default=None, ge=WEIGHT_MIN, le=WEIGHT_MAX)
    scope: LorebookScope | None = None
    scope_ref_id: str | None = None
    clear_scope_ref: bool = False
    always_on: bool | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    clear_max_tokens: bool = False
    enabled: bool | None = None

    @model_validator(mode="after")
    def check_scope_change_has_ref(self) -> LorebookUpdateRequest:
        """改成 volume / chapter 范围时必须同时给出 scope_ref_id。

        只改 scope 不给 ref 会留下一条「限定某卷但不知道是哪卷」的条目，
        它在任何章节都匹配不上，等于被静默禁用。
        """
        if (
            self.scope is not None
            and self.scope is not LorebookScope.GLOBAL
            and not self.scope_ref_id
        ):
            raise ValueError(
                f"把注入范围改成「{self.scope.value}」时必须同时提供 scope_ref_id。"
            )
        if self.clear_scope_ref and self.scope is not None and self.scope is not LorebookScope.GLOBAL:
            raise ValueError(
                "不能同时把范围设为限定某卷 / 某章又清空 scope_ref_id。"
            )
        return self


class LorebookEntryView(BaseModel):
    """条目的对外视图。"""

    model_config = _DTO

    entry_id: str
    project_id: str
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    weight: int
    scope: LorebookScope
    scope_ref_id: str | None
    always_on: bool
    max_tokens: int | None
    enabled: bool
    source_asset_id: str | None
    created_at: datetime
    updated_at: datetime
    #: 估算 token 数。让用户在填写时就知道这条会占多少预算，
    #: 而不是等到生成后从 truncated_sources 里发现它被裁了。
    estimated_tokens: int = 0

    @property
    def will_be_injected(self) -> bool:
        """这条是否有机会进入上下文。

        注意「有机会」不等于「一定会」：标签条目还要看本次请求的标签
        是否命中，而且超预算时仍可能被裁剪。
        """
        return self.enabled and (self.always_on or bool(self.tags))


class LorebookMatchExplanation(BaseModel):
    """某条目在一次组装中为什么命中或没命中。

    UI 的「上下文来源清单」需要回答「为什么这条设定没被注入」。
    只给最终结果不给原因，用户只能靠猜。
    """

    model_config = _DTO

    entry_id: str
    title: str
    matched: bool
    #: `tagged` 标签命中；`always_on` 常驻；`none` 未命中。
    match_kind: str
    #: 实际命中的标签。
    matched_tags: list[str] = Field(default_factory=list)
    #: 未命中的中文原因。
    reason: str | None = None
