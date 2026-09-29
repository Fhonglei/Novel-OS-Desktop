"""Canon 注册层的确定性命名一致性检测（规格 24.3 第 9 项「命名统一，无同人异名」）。

## 这个服务覆盖规格的哪一半

规格 7.3 把「命名归一化」定义为一个**模型 Agent**（`naming_normalizer`，
能力槽位 `extraction_structured`，附录写作质量补充第 3 章把它列在确定性档
temperature 0.1），职责是「检测人名地名术语不一致」，产出「归一化建议」。
那个 Agent 要读**正文**，判断某处「沈老」指的是不是设定库里的「沈重楼」——
这需要模型的语义判断，本服务不做，也不冒充它。那个 Agent 目前并不存在
（见 docs/implementation-status.md 一·3）。

本服务只做另一半：**Canon 注册表内部的命名冲突**。这一半完全不需要模型，
因为判据就在结构化字段里：

- `CharacterPayload.aliases` 的字段注释写明「命名归一化 Agent（规格 7.3）
  用它检测同人异名」；
- `TermPayload.canonical_form` / `variants` 的注释写明「用它检测同一概念的
  不一致写法」；
- `BibleRepository.find_by_name` 的注释写明这个判断用于「避免同一个角色被建两次」。

也就是说，规格自己就把这些字段设计成了确定性判据。只要同一个实体在
Canon 里出现了两套名字，无论正文怎么写，设定库本身已经不一致了——
这种缺陷不该等模型来发现。

## 三类可确定性判定的缺陷

| 类型 | 判据 | 为什么是缺陷 |
| --- | --- | --- |
| `alias_shadows_primary_name` | A 的别名 == B 的正名（同类型，A≠B） | 同一个人被登记成两个资产，即同人异名 |
| `ambiguous_alias` | 同一个别名被两个以上资产声明 | 该别名在上下文里无法唯一定位实体 |
| `duplicate_primary_name` | 同类型两个资产正名完全相同 | 两条独立注册指向同一名字，必须合并 |

## 为什么不做正文层面的「近似写法」检查

曾评估过一条确定性的正文规则：正文里出现与某个正名只差一个字、又不在
别名表里的写法，就报「疑似写岔」。拿一部十六万字的真实网文（8 个高频人名）
实测，这条规则报出 236 种、760 处「变体」；抽看最高频的 20 种和
30 种只出现一两次的（最像笔误的那一档），没有一处是真笔误：
两字名的「只差一字」几乎全是普通词语的碰撞（「林夜」→「林哥」「林中」
「雨夜」「连夜」，「顾成」→「变成」「形成」「顾队」），三字名则几乎不产出
信号，仅有的一条也是误报。中文没有分词边界，称谓（「林哥」「赵叔」）
本身又是合法写法，这类规则无法在不引入语义判断的前提下压住误报。
所以正文这一半留给规格 7.3 的模型 Agent，本服务不碰。

## 边界

只读。构造参数是 `BibleRepository`，没有任何写入口——命名冲突的修复
涉及资产合并与改名，必须经 State Manager 并由用户确认（最高原则 11），
本服务不得顺手静默修复。
"""

from __future__ import annotations

from dataclasses import dataclass

from database.repositories import AssetRecord, BibleRepository
from schemas.bible import ASSET_TYPE_LABELS
from schemas.inspector import (
    NamingAssetRef,
    NamingConsistencyReport,
    NamingIssue,
    NamingTypeCount,
)
from schemas.writing import NamingFix, NamingReport

#: 参与检测的资产类型：有正式名称、会在正文里被称呼的命名实体。
#: 伏笔、叙事线、红线、大纲这些不是「被称呼的实体」，同名不构成同人异名。
NAMED_ENTITY_TYPES: tuple[str, ...] = ("character", "location", "faction", "item", "term")

#: 各类型里存放「别名 / 其他写法」的 payload 字段。
#: 没列出的类型只比对正名。
_VARIANT_FIELDS: dict[str, tuple[str, ...]] = {
    "character": ("aliases",),
    "term": ("variants",),
}

#: 给用户看的「别名」字段名。与设定录入表单上的字段名一致，
#: 用户照着建议去编辑时能找到同名的输入框。
_VARIANT_FIELD_LABELS: dict[str, str] = {
    "character": "别名",
    "term": "其他写法或规范写法",
}

#: 问题类型 → 中文名。顺序即同一名字下的报告顺序。
KIND_LABELS: dict[str, str] = {
    "duplicate_primary_name": "重名",
    "alias_shadows_primary_name": "同人异名",
    "ambiguous_alias": "别名冲突",
}

#: 设定库界面目前只有「编辑」，没有合并与删除资产的按钮。
#: 建议里如实说出来，免得用户照着建议去找一个不存在的按钮。
_NO_MERGE_NOTE = "（设定库暂时没有合并或删除资产的按钮，可先改名标注这是重复登记。）"

SCOPE_NOTE = (
    "只比对设定库里已确认设定的正名、别名与其他写法，不检查正文里的写法；"
    "待确认的设定不参与。结果是按字段逐项比对得出的，不是模型判断。"
)


def _normalize(name: str) -> str:
    """比对用的规范形式。

    只做「去首尾空白 + casefold」：中文名不受 casefold 影响，
    混排的拉丁文专名（如 Rune / rune）能被认出是同一个写法。
    不做同义词、不做拼音、不做编辑距离——那些需要语义判断，属模型 Agent 的活。
    """
    return name.strip().casefold()


def _type_label(asset_type: str) -> str:
    # ASSET_TYPE_LABELS 的键是 str 枚举，按字符串取值同样命中。
    return ASSET_TYPE_LABELS.get(asset_type, asset_type)  # type: ignore[call-overload]


@dataclass(frozen=True)
class _Named:
    """一个命名实体的比对视图。不是对外契约，只在本模块内流转。"""

    asset_id: str
    asset_type: str
    name: str
    status: str
    variants: tuple[str, ...]

    def ref(self) -> NamingAssetRef:
        return NamingAssetRef(
            asset_id=self.asset_id,
            asset_type=self.asset_type,
            asset_type_label=_type_label(self.asset_type),
            name=self.name,
            status=self.status,
        )


def _variants_of(record: AssetRecord) -> tuple[str, ...]:
    """取该资产声明的别名 / 其他写法，去空、去重、排序。

    `term` 的 `canonical_form` 若与正名不同，也算这个资产声明的一种写法：
    规范写法与资产名不一致本身就是命名未归一。
    """
    seen: list[str] = []
    for field in _VARIANT_FIELDS.get(record.asset_type, ()):
        raw = record.payload.get(field) or []
        if not isinstance(raw, list):
            continue
        for item in raw:
            if isinstance(item, str) and item.strip():
                seen.append(item.strip())
    if record.asset_type == "term":
        canonical = record.payload.get("canonical_form")
        if isinstance(canonical, str) and canonical.strip():
            if _normalize(canonical) != _normalize(record.name):
                seen.append(canonical.strip())
    return tuple(sorted(set(seen)))


@dataclass
class _Draft:
    """合并前的一条问题。同一处冲突可能从多个资产各发现一次，合并时汇总资产。"""

    kind: str
    asset_type: str
    original: str
    normalized: str
    reason: str
    suggestion: str
    assets: list[_Named]


class NamingConsistencyService:
    """只读的 Canon 命名一致性检测。构造参数只有只读仓库，没有写入口。"""

    def __init__(self, bible_repo: BibleRepository) -> None:
        self._bible = bible_repo

    def _collect(
        self, project_id: str, *, statuses: tuple[str, ...]
    ) -> tuple[list[_Named], int]:
        """按类型收集命名实体，同时数出被排除的候选数。

        顺序确定：先类型顺序，再资产名。
        """
        collected: list[_Named] = []
        candidates = 0
        for asset_type in NAMED_ENTITY_TYPES:
            for record in self._bible.list_by_type(project_id, asset_type):
                if record.status not in statuses:
                    if record.status == "candidate":
                        candidates += 1
                    continue
                collected.append(_Named(
                    asset_id=record.asset_id,
                    asset_type=record.asset_type,
                    name=record.name.strip(),
                    status=record.status,
                    variants=_variants_of(record),
                ))
        ordered = sorted(collected, key=lambda item: (item.asset_type, item.name, item.asset_id))
        return ordered, candidates

    @staticmethod
    def _find(entities: list[_Named]) -> list[_Draft]:
        """三类判据。产出顺序固定为 1→2→3，`check_project` 的去重依赖这个顺序。"""
        drafts: list[_Draft] = []

        # 正名索引：规范化正名 → 声明它的实体。同名会有多个。
        by_name: dict[tuple[str, str], list[_Named]] = {}
        for entity in entities:
            by_name.setdefault((entity.asset_type, _normalize(entity.name)), []).append(entity)

        # --- 1 同类型正名完全相同：两条独立注册指向同一名字 ---
        for (asset_type, _key), group in sorted(by_name.items()):
            if len(group) < 2:
                continue
            label = _type_label(asset_type)
            names = sorted({item.name for item in group})
            drafts.append(_Draft(
                kind="duplicate_primary_name",
                asset_type=asset_type,
                original=group[0].name,
                normalized=names[0],
                reason=(
                    f"{label}里有 {len(group)} 个资产共用同一正名"
                    f"「{group[0].name}」，无法区分。需合并为一个资产或给其中一个改名。"
                ),
                suggestion=(
                    f"逐条打开核对：如果是同一个{label}，把各条的设定汇总到其中一条"
                    f"{_NO_MERGE_NOTE}如果是不同的{label}，给其中一条改名，"
                    "或加上能区分的称号。"
                ),
                assets=list(group),
            ))

        # --- 2 别名遮蔽了另一个资产的正名：典型的同人异名 ---
        # A 声明别名 x，而 x 正好是同类型另一个资产 B 的正名 ——
        # 说明 A 与 B 其实是同一个实体，却被登记成两条。
        # 统一方向取 A 的正名：A 是把别名登记完整的那一份，信息更全。
        for entity in entities:
            label = _type_label(entity.asset_type)
            field_label = _VARIANT_FIELD_LABELS.get(entity.asset_type, "别名")
            for variant in entity.variants:
                shadowed = by_name.get((entity.asset_type, _normalize(variant)), [])
                for other in shadowed:
                    if other.asset_id == entity.asset_id:
                        continue
                    drafts.append(_Draft(
                        kind="alias_shadows_primary_name",
                        asset_type=entity.asset_type,
                        original=other.name,
                        normalized=entity.name,
                        reason=(
                            f"「{other.name}」既是{label}「{entity.name}」登记的"
                            f"{field_label}，又被单独登记为另一个{label}的正名，"
                            f"构成同人异名。应合并到「{entity.name}」。"
                        ),
                        suggestion=(
                            f"如果两条说的是同一个{label}：把「{other.name}」那条里的设定"
                            f"补进「{entity.name}」{_NO_MERGE_NOTE}"
                            f"如果确实是两个不同的{label}：编辑「{entity.name}」，"
                            f"从{field_label}里去掉「{variant}」。"
                        ),
                        assets=[entity, other],
                    ))

        # --- 3 同一别名被多个资产声明：该别名无法唯一定位实体 ---
        alias_owners: dict[tuple[str, str], list[_Named]] = {}
        for entity in entities:
            for variant in entity.variants:
                alias_owners.setdefault(
                    (entity.asset_type, _normalize(variant)), []
                ).append(entity)
        for (asset_type, _key), owners in sorted(alias_owners.items()):
            if len(owners) < 2:
                continue
            # 已被第 2 类覆盖的（别名同时是某个资产正名）不重复报。
            if by_name.get((asset_type, _key)):
                continue
            label = _type_label(asset_type)
            field_label = _VARIANT_FIELD_LABELS.get(asset_type, "别名")
            owner_names = sorted({item.name for item in owners})
            alias_text = next(
                variant
                for variant in owners[0].variants
                if _normalize(variant) == _key
            )
            drafts.append(_Draft(
                kind="ambiguous_alias",
                asset_type=asset_type,
                original=alias_text,
                normalized=owner_names[0],
                reason=(
                    f"别名「{alias_text}」被 {len(owners)} 个{label}同时声明"
                    f"（{'、'.join(owner_names)}），在上下文里无法唯一定位。"
                    "需由用户决定它归属哪一个。"
                ),
                suggestion=(
                    f"只留给真正用这个称呼的那一个：编辑其余几条，从{field_label}里"
                    f"去掉「{alias_text}」。如果它本来就是多人共用的称呼（如「师父」），"
                    "可以保留，但它没法用来指认具体是谁。"
                ),
                assets=list(owners),
            ))
        return drafts

    def inspect_project(
        self, project_id: str, *, statuses: tuple[str, ...] = ("canon", "plan")
    ) -> NamingConsistencyReport:
        """面向界面的完整结果：每条问题带涉及的资产与操作建议。

        与 `check_project` 用同一份判据，区别只在输出形状：这里保留资产 id
        （前端要能点进去），并区分「库里没有可比对的名字」与「比对过没问题」。
        """
        entities, candidates = self._collect(project_id, statuses=statuses)

        # 同一 (类型, 判据, 写法对) 从多个资产各发现一次时合并成一条，资产取并集。
        merged: dict[tuple[str, str, str, str], _Draft] = {}
        for draft in self._find(entities):
            key = (draft.asset_type, draft.kind, draft.original, draft.normalized)
            existing = merged.get(key)
            if existing is None:
                merged[key] = draft
                continue
            known = {item.asset_id for item in existing.assets}
            existing.assets.extend(item for item in draft.assets if item.asset_id not in known)

        kind_order = list(KIND_LABELS)
        type_order = list(NAMED_ENTITY_TYPES)
        issues = [
            NamingIssue(
                kind=draft.kind,
                kind_label=KIND_LABELS[draft.kind],
                original=draft.original,
                normalized=draft.normalized,
                reason=draft.reason,
                suggestion=draft.suggestion,
                assets=[item.ref() for item in draft.assets],
            )
            for draft in sorted(
                merged.values(),
                key=lambda d: (
                    type_order.index(d.asset_type), d.original, d.normalized,
                    kind_order.index(d.kind),
                ),
            )
        ]

        counts: dict[str, int] = {}
        for entity in entities:
            counts[entity.asset_type] = counts.get(entity.asset_type, 0) + 1
        by_type = [
            NamingTypeCount(
                asset_type=asset_type,
                asset_type_label=_type_label(asset_type),
                count=counts.get(asset_type, 0),
            )
            for asset_type in NAMED_ENTITY_TYPES
        ]

        total = len(entities)
        if total == 0:
            # 空库最容易被读成「通过」，所以这里要明说「这不等于没问题」。
            message = (
                "设定库里还没有已确认的角色、地点、势力、物品或术语，没有可比对的名字，"
                "所以这不代表命名没有问题。"
            )
            if candidates:
                message += f"另有 {candidates} 条待确认的设定，确认后才会参与检查。"
        elif not issues:
            message = f"检查了 {total} 个已确认的命名实体，未发现重名、同人异名或别名冲突。"
        else:
            message = (
                f"检查了 {total} 个已确认的命名实体，发现 {len(issues)} 处命名冲突。"
                "建议到设定库里逐条处理。"
            )

        return NamingConsistencyReport(
            project_id=project_id,
            checked_asset_count=total,
            checked_by_type=by_type,
            skipped_candidate_count=candidates,
            issues=issues,
            scope_note=SCOPE_NOTE,
            message=message,
        )

    def check_project(
        self, project_id: str, *, statuses: tuple[str, ...] = ("canon", "plan")
    ) -> NamingReport:
        """检测整个项目的 Canon 命名冲突，输出 `NamingReport` 契约形状。

        Args:
            project_id: 项目。
            statuses: 参与检测的资产层级。默认 canon + plan——这两层会影响
                后续生成（规格 10.1）；candidate 还没被用户确认，同名不算缺陷。

        Returns:
            `NamingReport`。`fixes` 为空表示命名统一。每条 `NamingFix` 的
            `original` 是应被替换的写法，`normalized` 是应统一到的写法，
            `reason` 说明判据与涉及的资产类型。
        """
        entities, _candidates = self._collect(project_id, statuses=statuses)

        # 去重并固定顺序：同一 (original, normalized) 只报一次，
        # 让报告在同一份数据上逐字节稳定。
        unique: dict[tuple[str, str], NamingFix] = {}
        for draft in self._find(entities):
            unique.setdefault((draft.original, draft.normalized), NamingFix(
                original=draft.original, normalized=draft.normalized, reason=draft.reason,
            ))
        ordered = [unique[key] for key in sorted(unique)]

        # 不写「修好才能继续生成」：没有任何闸门读这份报告，那样写是虚构的约束。
        summary = (
            "Canon 命名检查通过：未发现同人异名、别名遮蔽或重名资产。"
            if not ordered
            else f"发现 {len(ordered)} 处命名不一致，建议在设定库中合并或改名。"
        )
        return NamingReport(fixes=ordered, summary=summary)


__all__ = ["KIND_LABELS", "NAMED_ENTITY_TYPES", "SCOPE_NOTE", "NamingConsistencyService"]
