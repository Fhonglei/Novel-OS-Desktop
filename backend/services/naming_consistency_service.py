"""Canon 注册层的确定性命名一致性检测（规格 24.3 第 9 项「命名统一，无同人异名」）。

## 这个服务覆盖规格的哪一半

规格 7.3 把「命名归一化」定义为一个**模型 Agent**（`naming_normalizer`，
能力槽位 `extraction_structured`，附录写作质量补充第 3 章把它列在确定性档
temperature 0.1），职责是「检测人名地名术语不一致」，产出「归一化建议」。
那个 Agent 要读**正文**，判断某处「沈老」指的是不是设定库里的「沈重楼」——
这需要模型的语义判断，本服务不做，也不冒充它。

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

## 边界

只读。构造参数是 `BibleRepository`，没有任何写入口——命名冲突的修复
涉及资产合并与改名，必须经 State Manager 并由用户确认（最高原则 11），
本服务不得顺手静默修复。
"""

from __future__ import annotations

from dataclasses import dataclass

from database.repositories import AssetRecord, BibleRepository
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


def _normalize(name: str) -> str:
    """比对用的规范形式。

    只做「去首尾空白 + casefold」：中文名不受 casefold 影响，
    混排的拉丁文专名（如 Rune / rune）能被认出是同一个写法。
    不做同义词、不做拼音、不做编辑距离——那些需要语义判断，属模型 Agent 的活。
    """
    return name.strip().casefold()


@dataclass(frozen=True)
class _Named:
    """一个命名实体的比对视图。不是对外契约，只在本模块内流转。"""

    asset_id: str
    asset_type: str
    name: str
    variants: tuple[str, ...]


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


class NamingConsistencyService:
    """只读的 Canon 命名一致性检测。构造参数只有只读仓库，没有写入口。"""

    def __init__(self, bible_repo: BibleRepository) -> None:
        self._bible = bible_repo

    def _collect(self, project_id: str, *, statuses: tuple[str, ...]) -> list[_Named]:
        """按类型收集命名实体。顺序确定：先类型顺序，再资产名。"""
        collected: list[_Named] = []
        for asset_type in NAMED_ENTITY_TYPES:
            for record in self._bible.list_by_type(project_id, asset_type):
                if record.status not in statuses:
                    continue
                collected.append(_Named(
                    asset_id=record.asset_id,
                    asset_type=record.asset_type,
                    name=record.name.strip(),
                    variants=_variants_of(record),
                ))
        return sorted(collected, key=lambda item: (item.asset_type, item.name, item.asset_id))

    def check_project(
        self, project_id: str, *, statuses: tuple[str, ...] = ("canon", "plan")
    ) -> NamingReport:
        """检测整个项目的 Canon 命名冲突。

        Args:
            project_id: 项目。
            statuses: 参与检测的资产层级。默认 canon + plan——这两层会影响
                后续生成（规格 10.1）；candidate 还没被用户确认，同名不算缺陷。

        Returns:
            `NamingReport`。`fixes` 为空表示命名统一。每条 `NamingFix` 的
            `original` 是应被替换的写法，`normalized` 是应统一到的写法，
            `reason` 说明判据与涉及的资产类型。
        """
        entities = self._collect(project_id, statuses=statuses)
        fixes: list[NamingFix] = []

        # 正名索引：规范化正名 → 声明它的实体。同名会有多个。
        by_name: dict[tuple[str, str], list[_Named]] = {}
        for entity in entities:
            by_name.setdefault((entity.asset_type, _normalize(entity.name)), []).append(entity)

        # --- 1 同类型正名完全相同：两条独立注册指向同一名字 ---
        for (asset_type, _key), group in sorted(by_name.items()):
            if len(group) < 2:
                continue
            names = sorted({item.name for item in group})
            fixes.append(NamingFix(
                original=group[0].name,
                normalized=names[0],
                reason=(
                    f"{asset_type} 类型下有 {len(group)} 个资产共用同一正名"
                    f"「{group[0].name}」，无法区分。需合并为一个资产或给其中一个改名。"
                ),
            ))

        # --- 2 别名遮蔽了另一个资产的正名：典型的同人异名 ---
        # A 声明别名 x，而 x 正好是同类型另一个资产 B 的正名 ——
        # 说明 A 与 B 其实是同一个实体，却被登记成两条。
        # 统一方向取 A 的正名：A 是把别名登记完整的那一份，信息更全。
        for entity in entities:
            for variant in entity.variants:
                shadowed = by_name.get((entity.asset_type, _normalize(variant)), [])
                for other in shadowed:
                    if other.asset_id == entity.asset_id:
                        continue
                    fixes.append(NamingFix(
                        original=other.name,
                        normalized=entity.name,
                        reason=(
                            f"「{other.name}」既是 {entity.asset_type} 资产"
                            f"「{entity.name}」登记的别名，又被单独登记为一个"
                            f"{entity.asset_type} 资产的正名，构成同人异名。"
                            f"应合并到「{entity.name}」。"
                        ),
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
            owner_names = sorted({item.name for item in owners})
            alias_text = next(
                variant
                for variant in owners[0].variants
                if _normalize(variant) == _key
            )
            fixes.append(NamingFix(
                original=alias_text,
                normalized=owner_names[0],
                reason=(
                    f"别名「{alias_text}」被 {len(owners)} 个 {asset_type} 资产同时声明"
                    f"（{'、'.join(owner_names)}），在上下文里无法唯一定位。"
                    "需由用户决定它归属哪一个。"
                ),
            ))

        # 去重并固定顺序：同一 (original, normalized) 只报一次，
        # 让报告在同一份数据上逐字节稳定。
        unique: dict[tuple[str, str], NamingFix] = {}
        for fix in fixes:
            unique.setdefault((fix.original, fix.normalized), fix)
        ordered = [unique[key] for key in sorted(unique)]

        summary = (
            "Canon 命名检查通过：未发现同人异名、别名遮蔽或重名资产。"
            if not ordered
            else f"发现 {len(ordered)} 处命名不一致，需在设定库中合并或改名后再继续生成。"
        )
        return NamingReport(fixes=ordered, summary=summary)


__all__ = ["NAMED_ENTITY_TYPES", "NamingConsistencyService"]
