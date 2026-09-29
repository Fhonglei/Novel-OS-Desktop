# 文档索引

`docs/` 只放**仍然有效**的文档。阶段报告、交接、审计、实现记录这类「某一时刻的快照」
一律在 [`history/`](history/README.md)，按时间排好，并标出了哪些结论已经过期。

唯一权威来源是 [`Novel-OS-Desktop-开发规格书.md`](Novel-OS-Desktop-开发规格书.md)。
本目录其他任何文档与它冲突时，以规格书为准。

## 先读这几份

新加入的开发者或接手的 AI，按这个顺序读：

1. **仓库根的 [`CLAUDE.md`](../CLAUDE.md)**：环境（一切在 D 盘、`dev-env.ps1` 必须点号引入）、
   命令、架构红线、模型配置与密钥的约定。不读它，第一条命令就可能跑错。
2. **仓库根的 [`README.md`](../README.md)**：项目是什么、怎么跑起来、核心约束。
3. **[`Novel-OS-Desktop-开发规格书.md`](Novel-OS-Desktop-开发规格书.md)**：先读第 0、1 章
   （定位与最高原则）和第 19.5 节（浏览器模式，当前主形态），其余章节在改动相关模块时再读。
   代码注释里的「规格 X.Y 节」「最高原则 N」都指这份。
4. 需要知道**某个决定为什么是现在这样**时，再去 [`history/README.md`](history/README.md)
   按主题找对应的历史记录。别从历史记录开始读：里面的进度、待办和测试数字大多已经过期。

## 长期文档（按主题）

### 规格与需求

| 文档 | 是什么 | 什么时候读 |
|---|---|---|
| [`Novel-OS-Desktop-开发规格书.md`](Novel-OS-Desktop-开发规格书.md) | 唯一主规格：最高原则、架构、数据分层、Agent 编制、工作流、接口、验收清单、D 盘路径规则 | 改任何涉及架构约定的地方之前；代码注释引了章节号时 |
| [`implementation-status.md`](implementation-status.md) | 规格承诺了但实现里没有或只有半截的清单，逐条带证据（精写模式、圆桌、命名归一化、Agent Router、只在种子表里的 11 个 Agent、AI 味模型层等），末尾列出需要作者决定的冲突 | **读规格前先看这份**，知道哪些还没做；别凭规格章节断定某功能已存在 |
| [`spec-addendum-writing-quality.md`](spec-addendum-writing-quality.md) | 2026-08-15 的规格增补：写作质量与去 AI 味设计（A–E 五组优化项、并入规格书的映射表），状态「待并入」 | 改规划、审校、修订循环或提示词质量相关的逻辑时 |

> **待用户裁决的冲突**：增补文档第 0 章把目标写成「商业发布」，而规格书开篇与第 25.1 节写的是
> 「本项目仅作者自用，不对外发行」。两者目标不一致，增补也尚未并入规格书。这件事等用户决定，
> 在此之前不要以增补为依据推翻规格书的取舍，也不要替用户选边。另外，代码里已经有部分实现
> 引用了增补文档的条目（例如 `backend/schemas/inspector.py`、`backend/schemas/writing.py`、
> 修订循环的 `quality_met` 终止条件），而规格书第 8.3 节还没有这一条，读代码时要知道这层差异。

### 架构与设计依据

| 文档 | 是什么 | 什么时候读 |
|---|---|---|
| [`phase-0-design.md`](phase-0-design.md) | Phase 0 的 14 项设计：目录结构、37 张表的 SQLite 设计、Canon/Plan/Candidate 分层、能力槽位与模型解析、ContextPacket 草案、LangGraph 节点表、自定义 Checkpointer、三个 Crew、遥测关闭、sidecar 启停与令牌 | 读到代码注释里写「设计依据：docs/phase-0-design.md 第 N 项」时（迁移 001/002/004、`schemas/`、`workflows/nodes.py`、`models/resolver.py`、架构守卫测试都这么引用） |

> 这份写于 2026-08-13，是设计时的快照，不是现状说明。实现时的偏差另有记录：ContextPacket 的
> 10 处扩充见 [`history/phase-4-report.md`](history/phase-4-report.md) 附录 A；`model_config`
> 不能作字段名见 [`history/phase-2-report.md`](history/phase-2-report.md) 第 6.4 节；
> 表结构此后又加了迁移 005–026。第 1 节目录树只反映 Phase 0 当时的仓库。
> 它留在 `docs/` 而不是 `history/`，是因为代码仍把它当设计依据逐项引用。

### 界面

| 文档 | 是什么 | 什么时候读 |
|---|---|---|
| [`mockup-migration.md`](mockup-migration.md) | 设计稿迁移的做法与决定：`mockup.css` 原样搬运 + `.mk` 作用域 + 令牌别名、`MkScope` 为什么必须是 `display:contents`、结构不同的同名类不许加 `mk`、逐屏「按后端真实能力偏离设计稿」的偏差清单、迁移时不能破的硬约束 | 改任何界面之前；想「照着设计稿补齐」某个数字或字段之前 |

> 文中「已完成 / 待办」的进度和基线数字（前端 969 例、后端 3068 例）是 2026-08-26 的快照，已过期；
> 做法、偏差清单和硬约束仍然有效。2026-09-10 那一轮的导航与布局改版已按用户要求撤销
> （见 [`history/ui-function-completion-20260912.md`](history/ui-function-completion-20260912.md)），
> 所以当前界面仍是这份文档描述的迁移结果。

## 历史记录

29 份阶段报告、交接、审计与实现记录，按时间排列、逐份写了核心结论与是否过期：
**[`history/README.md`](history/README.md)**。

## 维护规则

- **新的阶段报告、交接、评审、实现记录直接写进 `history/`**，并在 `history/README.md` 按时间补一行。
  `docs/` 根目录只收长期有效的文档。
- **交接里的测试数字一律视为当时的快照。** 引用前先重跑；
  2026-09-29（`4373928`）时后端 `pytest --collect-only` 收集到 4419 项，历史记录里的数字都比它小。
- 规格书第 30 章（第 1899 行）仍写「同步保存到 `docs\phase-0-report.md`」，那是 Phase 0 当时的操作指令；
  该文件现在位于 [`history/phase-0-report.md`](history/phase-0-report.md)。规格书不因搬家而修改。
