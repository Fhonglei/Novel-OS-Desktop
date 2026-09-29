"""哪些 Agent 只有种子行、没有实现（规格 7.1–7.4、27 章）。

## 为什么需要这份清单

规格列了 31 个 Agent，`agents` 表按规格全部种入（迁移 003、019）。其中 11 个
没有 Agent 类、没有 prompt、编排图也不调用——作者已决定暂不实现（见
`docs/implementation-status.md`「二、内部结构 · 1」）。

种子行不能删（删了规格第 27 章的一一对应就断了，而且改已应用的迁移会撞
checksum），所以「在表里」不等于「能跑」。不把这件事告诉 UI，Agent 中心与
编辑部面板就会把这 11 个显示成「未绑定 / 从未运行」，「已绑定 / 总数」的分母
也被它们撑大——用户会以为有 11 个 Agent 没配好，去修一个不存在的问题。

## 为什么是常量清单，而不是运行时去看 `prompts/<agent_id>/` 在不在

判据的**事实来源**确实是 prompt 目录：每个在用的 Agent（含 Planning Crew 里的
`plot_planner`、`narrative_line_keeper`）都有一个，这 11 个都没有。但不在运行时
读目录，原因有二：

- prompt 根目录可被 `NOVEL_OS_PROMPTS_DIR` 改到别处，测试也会把
  `prompts_router._PROMPTS_DIR` 换成临时目录。运行时读目录会让「某个 Agent
  实没实现」跟着那次运行指向的目录变——一个空的临时目录能把 31 个全标成未实现。
- 实现与否是代码事实，随提交变化，不随部署变化。写成常量，再用测试把它钉在
  源码树的 prompt 目录上，两者一旦分叉测试就红：
  `tests/test_agent_catalog.py` 断言清单内的都没有 prompt 目录、清单外的都有。

将来实现了其中某一个（加了 prompt 目录），忘了从这里删，那条测试会失败并指到这里。
"""

from __future__ import annotations

#: 只存在于种子表的 agent_id。顺序与迁移 003 的插入顺序一致，便于对照。
UNIMPLEMENTED_AGENT_IDS: frozenset[str] = frozenset(
    {
        "chief_editor",
        "skeleton_writer",
        "dialogue_writer",
        "action_writer",
        "psychology_writer",
        "ambience_writer",
        "scene_integrator",
        "style_enforcer",
        "naming_normalizer",
        "roundtable_host",
        "agent_router",
    }
)

#: 给未实现 Agent 的统一说明。UI 上各处用同一句，避免同一件事说出几种版本。
UNIMPLEMENTED_NOTE = "规划中，尚未实现：编排图不会调用它，给它绑定模型不会生效。"


def is_implemented(agent_id: str) -> bool:
    """该 Agent 有没有实现。未知 id 当作已实现——判据只负责标出已知的那 11 个。"""
    return agent_id not in UNIMPLEMENTED_AGENT_IDS
