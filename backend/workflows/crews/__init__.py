"""CrewAI Crew 工厂（规格 9.7）。

CrewAI 只在三个 LangGraph 节点内部使用：
- Planning Crew（章节规划节点）→ ChapterBlueprint
- Editorial Review Crew（审校节点）→ Findings 列表
- Roundtable Crew（对话模式圆桌）→ RoundtableConclusion

W23 落地 Planning Crew，其余两个留给后续轮次。

## 本目录受架构守卫约束

`tests/test_architecture_guards.py` 的 RESTRICTED_DIRS 包含
`workflows/crews`。因此本目录下的代码：
- 不得导入 sqlite3 / database / models.resolver /
  services.secret_store / providers.registry
- 不得出现 StateManager / Database / ChapterRepository / BibleRepository /
  FactRepository / ModelResolver / SecretStore / build_provider 这些名字

这不是形式主义：Crew 的 Agent 只读 ContextPacket（规格 9.7 第 3 条），
数据访问与模型解析都在 workflows 层完成后注入进来。
"""

from workflows.crews.editorial_review_crew import (
    EDITORIAL_REVIEW_MAX_ROUNDS,
    EDITORIAL_REVIEW_MEMBERS,
    EditorialMemberSpec,
    build_editorial_review_crew,
)
from workflows.crews.roundtable_crew import (
    ROUNDTABLE_MAX_ROUNDS,
    RoundtableConclusion,
    RoundtableMemberSpec,
    build_roundtable_crew,
)
from workflows.crews.planning_crew import (
    PLANNING_CREW_MAX_ROUNDS,
    PLANNING_CREW_MEMBERS,
    CrewMemberSpec,
    build_planning_crew,
)

__all__ = [
    "build_planning_crew",
    "CrewMemberSpec",
    "PLANNING_CREW_MEMBERS",
    "build_editorial_review_crew",
    "EditorialMemberSpec",
    "EDITORIAL_REVIEW_MEMBERS",
    "EDITORIAL_REVIEW_MAX_ROUNDS",
    "build_roundtable_crew",
    "RoundtableMemberSpec",
    "RoundtableConclusion",
    "ROUNDTABLE_MAX_ROUNDS",
]
