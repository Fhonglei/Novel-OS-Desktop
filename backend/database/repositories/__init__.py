"""只读数据访问。

规格依据：最高原则 11（State Manager 是唯一 Canon 写入口）、
第 7.5 节（Agent 只能读取 Context Builder 提供的 ContextPacket，不得自行查库）。

## 这个模块为什么只有读方法

写方法全在 state_manager.py。业务代码、API 层、Context Builder 导入本模块，
拿不到任何写能力——这是让「只有 State Manager 能写 Canon」从约定变成
代码结构的手段。

注意：Agent 实现（`backend/agents/`）连本模块也不该导入。
Agent 只读 ContextPacket，由 Context Builder 在节点外组装好。
架构守卫测试会检查这一点。

## 为什么是一个包

原先是单文件 `repositories.py`，涨到约 2700 行，各仓储类彼此独立却挤在一起。
现按领域拆成子模块，本文件只做重新导出：调用方照旧
`from database.repositories import X`，不需要知道类住在哪个子模块。

架构守卫原先按文件名 `database/repositories.py` 扫描与放行；拆分后改为
扫描本包全部子模块，而 candidate 事实写入的白名单只精确放行 `facts.py`
（FactRepository 所在），不放行整个包。新增子模块时它会自动进入扫描范围。
"""

from __future__ import annotations

from database.repositories.agent_registry import AgentRepository
from database.repositories.bible import AssetRecord, BibleRepository
from database.repositories.chapter_context import ChapterContextRepository
from database.repositories.chapters import ChapterRepository
from database.repositories.chat import ChatRepository
from database.repositories.context_packets import ContextPacketRepository
from database.repositories.facts import FactRepository
from database.repositories.inspector import InspectorRepository
from database.repositories.jobs import JobRepository, PostcommitRepository
from database.repositories.lorebook import LorebookRepository
from database.repositories.projects import ProjectRepository
from database.repositories.story_health import StoryHealthRepository
from database.repositories.usage import UsageRepository

__all__ = [
    "AgentRepository",
    "AssetRecord",
    "BibleRepository",
    "ChapterContextRepository",
    "ChapterRepository",
    "ChatRepository",
    "ContextPacketRepository",
    "FactRepository",
    "InspectorRepository",
    "JobRepository",
    "LorebookRepository",
    "PostcommitRepository",
    "ProjectRepository",
    "StoryHealthRepository",
    "UsageRepository",
]
