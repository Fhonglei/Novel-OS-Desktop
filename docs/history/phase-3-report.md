# Phase 3 阶段报告

按开发规格书第 23 章要求的 7 项输出。

- 阶段：Phase 3 Story Bible
- 完成日期：2026-08-13
- 设计依据：`docs\phase-0-design.md` 第 3.3 项（单表 + 类型化 JSON 载荷）、
  第 4 项（Canon / Plan / Candidate 的 status 落地方式）
- 状态：**规格第 22 章 Phase 3 的完成标准已全部满足**

规格第 22 章 Phase 3 完成标准逐条核对：

| 标准 | 状态 |
| --- | --- |
| 16 类资产 CRUD | 16 类各有严格 Pydantic 契约，按 `asset_type` 分派校验；创建、读取、修改、软删除、恢复齐备 |
| Canon / Plan / Candidate 分层 | 迁移规则集中为一份 `ALLOWED_TRANSITIONS`，Service 与 State Manager 双层闸门；3×3 组合穷举测试 |
| 项目创建与创作参数 | 规格 29.2 的 10 项参数全部可设，含范围与跨字段校验；卷、章节、版本、全文检索一并落地 |

---

## 1. 本阶段完成的功能清单

### 1.1 16 类资产契约

`backend\schemas\bible.py`（1141 行）

规格第 10 章的 16 类，每类一个 payload 模型，`PAYLOAD_MODELS` 注册表按
`asset_type` 分派校验。这是「单表 + 类型化 JSON」方案能站住的前提——
落库形态统一，但每类都必须过自己的严格契约。

**`extra="forbid"` 加一个显式逃生口。** phase-2-report 第 7 节要求契约必须
严格，否则单表 + JSON 会退化成什么都能塞的字典。但设定库是创作工具，
用户会有本模型没预料到的字段（某本书特有的「灵根纯度」「命格」）。
只给严格契约会逼用户把内容硬塞进 `notes`，或干脆绕开设定库。

因此所有 payload 继承 `AssetPayload`，它提供 `custom_fields: dict[str, str]`：
结构化字段仍然严格（拼错字段名立刻报错，不会静默落进一个错名字的键），
自定义内容走显式声明。

**跨字段校验拦下自相矛盾的设定。** 这些校验的价值不在于挑剔，而在于
自相矛盾的设定不会立刻报错，会在几十章后表现为审校 Agent 反复报
莫名其妙的矛盾，那时几乎无法追溯到「原来是当初这条设定就填错了」：

| 类型 | 校验 | 对应规格 |
| --- | --- | --- |
| 角色 | 退场章节不得早于首次出场 | 14.3 第 1 项 |
| 角色关系 | 双方不能是同一个角色 | — |
| 角色知识状态 | 「完全不知道」不该有获知章节；`misbelieves` 必须填错误认知内容；获知章节与「第 N 章前不得知晓」不得矛盾 | 14.3 第 4 项、20 章第 7 项 |
| 物品 | 填了失去章节，状态必须是 lost / destroyed；失去不得早于获得 | 14.3 第 2 项 |
| 伏笔 | 「已回收」必须有回收章节，反之亦然；回收不得早于埋设 | 24.3 验收清单 |
| 红线 | scope 为卷 / 角色 / 情节时必须指定对象 | 11.2 第 1 项 |
| 大纲 | 单章纲只能覆盖一章；区间不得倒置 | 第 13 章 |

**数值字段的范围有实际含义，不是随手加的边界。**
`StyleProfile.dialogue_ratio` 限制在 0 到 1：规格 15.1 的统计层要拿它当
AI 味检测的基线，写成百分数（40 而非 0.4）会让偏离度计算全错。
`NarrativeLine.stall_threshold` 必须 ≥ 1：规格 12.3 用它判断停滞，
填 0 会让每章都告警。

**`reference` 不能成为 Canon**（`CANON_FORBIDDEN_TYPES`）。参考素材与灵感
片段是外部素材，不是小说内的事实。让它进 Canon 会让「Canon 是已确认的
小说事实」这条定义变模糊，也会把参考素材注入正文生成的上下文——
规格 11.2 的固定注入清单里没有这一类。

### 1.2 Canon / Plan / Candidate 分层规则

迁移规则集中为一份常量，Service 与 State Manager 查同一份，不复制：

```text
candidate ──> canon / plan
plan      ──> canon / candidate
canon     ──> 无出边
```

`canon` 没有出边是刻意的（phase-0-design 4.2 的迁移图如此）。要更正一条
错误的 Canon，走「修改内容（带用户确认与原因）」或「软删除」，而不是
把它降回 candidate——后者会让「Canon 是已确认的事实」这条保证失效。
错误信息里明确告诉用户这两条路，不只是说「不允许」。

两层闸门不是冗余：Service 层能在开事务前给出更完整的上下文
（「当前允许迁移到哪些层」），State Manager 那层是最后防线，
保证任何调用路径都绕不过——包括 Phase 5 起直接调 Service 的工作流节点。

`AssetView` 里带 `allowed_transitions` 与 `affects_generation`，由后端算好
给前端。让前端自己判断意味着迁移规则存在两份，一旦不同步就会出现
「按钮能点但请求被拒」。

### 1.3 提案创建、接受、拒绝流程

| 动作 | 接口 | 落地 |
| --- | --- | --- |
| 创建 | `POST /api/projects/{id}/bible/{asset_type}` | 默认 `candidate`；建 Canon 必须是用户动作 |
| 接受 | `POST /api/proposals/{id}/accept` | 默认转 `canon`，可转 `plan`；支持确认时顺手改内容 |
| 拒绝 | `POST /api/proposals/{id}/reject` | 必填原因；写生命周期侧表，从待确认列表消失 |
| 列表 | `GET /api/projects/{id}/proposals` | 可按类型过滤，已拒绝的不再出现 |

**接受时可以顺手改内容。** 用户在确认界面改几个字后直接确认是常见操作，
不该迫使他先调一次修改接口再调一次接受接口。传入的 payload 同样过契约校验，
校验失败则整体回滚，资产仍是 candidate。

**被拒绝的提案不能直接接受**，必须先恢复。这样用户会意识到自己曾否掉它，
而不是在不知情的情况下把一条自己判断过不合适的设定放进 Canon。

### 1.4 资产生命周期：拒绝与软删除

**这是本阶段发现并修正的一处 Phase 1 缺陷。**

Phase 1 的 `reject_asset()` 只写 history、`status` 仍是 `candidate`，
于是被拒绝的提案会继续出现在 `list_pending_proposals()` 里——
拒绝操作实际上没有生效。

规格 10.1 明确只有 `canon` / `plan` / `candidate` 三个 status 取值，
不能加第四个。根因是把两个维度塞进了一个字段：

| 维度 | 字段 | 回答的问题 |
| --- | --- | --- |
| 分层 | `status` | 这条设定处于哪一层，是否影响后续生成 |
| 生命周期 | `lifecycle` | 这条记录还活着吗 |

迁移 004 用 `bible_asset_lifecycle` 侧表承载第二个维度。只有非 active 的
资产才有行，没有行即 active。

**删除是软删除，理由是外键。** `bible_assets` 是 `truth_events.subject_id`
与 `fact_assertions.entity_id` 的上游，两者都是 `ON DELETE CASCADE`。
硬删一个角色资产会静默删掉关于他的全部 TruthEvent 与 FactAssertion，
`bible_asset_history` 也会一并消失——审计链断裂，且用户收不到任何提示。
有一条测试专门钉住这点：软删角色后，关联的 TruthEvent 仍然存在。

配套提供回收站（`GET /api/projects/{id}/bible-archive`）与恢复
（`POST /api/bible/{type}/{id}/restore`）。软删除只有在能看到、能恢复时
才算「可逆」——否则用户误删一条设定后，数据其实还在库里，
却没有任何办法拿回来。

### 1.5 `bible_asset_history` 变更记录

所有资产变更都写历史，`changed_by` 区分来源。本阶段修正了 Phase 1 的
一处归因错误：原实现把用户手工建 Canon 也记成 `state_manager`，
让「谁建的这条设定」在审计里读不出来。现在按实际来源写：

| 动作 | `changed_by` |
| --- | --- |
| 用户手工录入 / 确认 / 修改 | `user` |
| Agent 提案落 candidate | `state_manager` |
| 导入旧文 | `import` |

**改 Canon 必须填原因。** 没有原因的 Canon 变更在几十章后无法回溯，
等于没有留痕。State Manager 强制这一点，空白串也不算填了。
改 candidate 不要求——待确认提案还不是事实。

**改标签也留痕。** 标签决定这条设定是否被注入上下文，
「为什么第 40 章之后这个角色的设定不再出现在上下文里」这类问题
只能靠历史回答。历史的 reason 自动记为「标签变更：甲、乙 → 丙」。
标签先归一化（去空白、去空串、去重、排序）再比较，
所以调整标签顺序不产生一条毫无信息量的记录。

**空更新不留痕。** 空 PUT 请求不该在审计日志里留一行。
这个判断在「Canon 必须确认」之前——无变更时没理由要求用户确认。

### 1.6 `asset_tags` 与检索接口

规格 11.2 把标签命中列为 Context Builder 的主检索路径，且明确
「标签命中优先于语义检索」。本阶段提供：

| 能力 | 方法 / 接口 |
| --- | --- |
| 任一标签命中 | `find_by_tags(match_all=False)` |
| 全部标签命中 | `find_by_tags(match_all=True)`，用 `HAVING COUNT(DISTINCT tag)` |
| 跨类型标签检索 | `POST /api/projects/{id}/bible-search` |
| 标签清单与使用次数 | `GET /api/projects/{id}/bible-tags` |
| 按名称子串筛选 | `list_by_type(name_contains=...)`，LIKE 通配符已转义 |
| 按精确名称查重 | `find_by_name()`，供命名归一化与自然语言录入判断「这个名字是否已有资产」 |
| 16 类数量总览 | `count_by_type_and_status()`，一次查询拿到全部 |

**`find_by_tags` 的默认 status 是 `canon`。** 默认值必须是安全的：
Context Builder 走标签命中，默认返回 candidate 就等于让提案自动进上下文
（规格最高原则 17）。要看 candidate 必须显式要求。

### 1.7 与 State Manager 的 Canon 写入边界集成

**Service 与 API 层完全不碰 SQL。** 新增的 2 个 Service、2 个路由文件、
34 个接口，全部写入都调 `StateManager`。新增一条架构守卫扫 `services/`
与 `api/`，断言它们的 SQL 字符串常量里不出现对 `bible_assets`、
`bible_asset_history`、`bible_asset_lifecycle`、`asset_tags` 的
INSERT / UPDATE / DELETE。守卫自身有反向测试。

State Manager 新增的资产方法：

| 方法 | 说明 |
| --- | --- |
| `update_asset()` | 改内容，**不改 status**；改 Canon 要求确认来源与原因 |
| `change_asset_status()` | 分层迁移的唯一入口，校验 `ALLOWED_TRANSITIONS` |
| `promote_asset_to_canon()` | 保留 Phase 1 签名，现在委托给上者 |
| `reject_asset()` | 写生命周期侧表；Canon 不能被「拒绝」 |
| `delete_asset()` | 软删除 |
| `restore_asset()` | 恢复被拒绝或已删除的资产 |
| `set_asset_tags()` | 整体替换标签，写留痕 |

`update_asset` 与 `change_asset_status` 刻意分开。把两件事合成一个方法会让
「这次调用到底改了什么」难以从变更历史里读出来。

**`payload` 是整体替换而非合并。** 合并语义无法表达「删掉某个字段」，
且会让校验结果依赖历史状态。

**另一条边界：`active_bible_assets` 视图。** Repository 的所有正常查询都
走这个视图，而不是在每个方法里手写排除条件。漏一处就会让回收站里的设定
重新进入 Canon 上下文，而这类错误在几十章之后才会显现。有一条守卫断言
`repositories.py` 里任何 `FROM bible_assets` 都必须同时关联生命周期表。

### 1.8 项目与创作参数

规格第 22 章 Phase 3 明确包含「项目创建与创作参数」。规格 29.2 的 10 项
参数全部可设，范围校验在 DTO 完成：

| 参数 | 范围 | 理由 |
| --- | --- | --- |
| `chapter_target_words` | 200 – 50000 | 超出基本是填错单位（把总字数填进了单章） |
| `chapter_word_tolerance` | 0 – 1 | 是比例。写 20 会被当成 ±2000%，等于没有约束 |
| `revision_max_rounds` | 0 – 10 | 每轮都跑审校组，过高会烧掉整章 token 预算（规格 8.3） |
| `candidate_count` | 1 – 5 | 同样是成本考虑 |
| `scenes_per_chapter_min/max` | 1 – 20，且下限 ≤ 上限 | — |

跨字段校验用**合并后**的值。只传 `scenes_per_chapter_min` 时也和库里现有的
`max` 比较，否则「下限不得大于上限」在单字段更新时形同虚设。

**字数控制**（规格 29.3）按三档判定，`GET /api/chapters/{id}` 直接返回对照：

| 判定 | 条件 | 规格对应 |
| --- | --- | --- |
| `ok` | 在容差内 | — |
| `severely_short` | 低于目标 50% | blocker，说明写手没写完 |
| `too_short` / `too_long` | 其余超出容差 | minor Finding |

只判定不生成 Finding——Finding 属审校流程（Phase 8）。字数统计沿用
Phase 1 的 `count_chinese_words()`，确定性任务用代码实现（规格 7.5）。

### 1.9 卷与章节

三条正文写入路径分开走，因为它们的副作用不同：

| 传入 | 走向 | 副作用 |
| --- | --- | --- |
| `content` | `save_chapter_content()` | 生成历史版本、更新字数、同步 FTS5 |
| `draft_content` | `save_chapter_draft()` | 无版本、不进检索 |
| 其余字段 | `update_chapter_meta()` | 无版本 |

改个错别字标题不该在版本列表里留一条记录，而写正文必须留。
有测试断言草稿内容搜不到（规格最高原则 13：草稿不是事实）。

**建章节接口不接受正文。** 这是防止绕过草稿路径的第一道闸门。

**`status` 不接受 `committed`。** 提交必须走 Canon 变更确认流程，
由 `commit_chapter()` 原子写入（规格 8.1 第 16 步）。DTO 与 State Manager
两层都拦，且有一条测试断言两处的可设状态清单一致。

**章节号在整个项目内连续唯一，跨卷也不重复。** 网文的章节编号是全书连续的，
第二卷的第一章不是「第 1 章」。留空时自动取下一个可用号。

**删除已提交章节默认被拒（409）。** 它的正文是 Canon，且
`chapter_versions`、`truth_events`、`fact_assertions`、`findings` 都以
CASCADE 挂在它下面。要真删必须显式 `force=true`（规格 30.5）。

### 1.10 关于 `narrative_line` 与 `outline` 的判定

`phase-0-design.md` 第 3.3 项把这两类列进 `bible_assets` 的 CHECK 约束，
第 3.5 项又为它们单独建了 `narrative_lines` 与 `outlines` 表。
本阶段的判定：

- **`bible_assets` 是 Story Bible 的权威分层表**，满足规格第 10 章
  「16 类都有 status」的要求。`narrative_lines` 表连 status 列都没有，
  撑不起三层分层。
- **独立表是运行态投影**，供 Phase 6 的三级大纲系统与规格 12.3 的停滞告警
  使用（`current_stage`、`last_active_chapter`、`revision` 这类随创作推进
  频繁变动的字段）。

本阶段只写 `bible_assets`，不碰那两张表。两者的字段刻意保持对应，
Phase 6 做投影时不必转换语义。

---

## 2. 新增或修改的文件清单

### 2.1 新增源码（7 个文件，3467 行）

| 路径 | 行数 | 说明 |
| --- | --- | --- |
| `backend\schemas\bible.py` | 1141 | 16 类契约、注册表、分层规则、API DTO |
| `backend\services\bible_service.py` | 580 | 契约分派、分层闸门、提案流程、视图组装 |
| `backend\api\bible_router.py` | 541 | 规格 26.3 的 Story Bible 接口 |
| `backend\services\project_service.py` | 469 | 项目、卷、章节、字数对照 |
| `backend\schemas\project.py` | 353 | 项目 / 卷 / 章节 DTO 与 29.2 创作参数 |
| `backend\api\projects_router.py` | 309 | 规格 26.2 接口 + `POST /api/search` |
| `backend\database\migrations\004_bible_lifecycle.sql` | 74 | 生命周期侧表、视图、索引 |

### 2.2 新增测试（5 个文件，3208 行，355 项）

| 路径 | 行数 | 项数 |
| --- | --- | --- |
| `backend\tests\test_asset_layering.py` | 794 | 51 |
| `backend\tests\test_bible_api.py` | 656 | 60 |
| `backend\tests\test_projects_api.py` | 624 | 66 |
| `backend\tests\test_bible_service.py` | 624 | 46 |
| `backend\tests\test_bible_contracts.py` | 510 | 134 |

### 2.3 修改

| 路径 | 改动 |
| --- | --- |
| `backend\database\state_manager.py` | 新增 7 个资产方法（update / 状态迁移 / 拒绝 / 软删 / 恢复 / 标签）与 6 个项目结构方法；修正 `create_asset` 的历史归因；新增 `AssetStatusTransitionError` |
| `backend\database\repositories.py` | `BibleRepository` 改为查 `active_bible_assets` 视图并新增 9 个方法；`ChapterRepository` 新增 3 个方法；新增 `ProjectRepository` |
| `backend\main.py` | 注册 `projects_router` 与 `bible_router` |
| `backend\tests\test_architecture_guards.py` | 新增 3 项守卫：Service/API 不得写 Story Bible 表、守卫反向测试、Repository 读取必须走视图 |

### 2.4 未改动

Phase 2 的模型层（`models\resolver.py`、`providers\`、`services\secret_store.py`、
`database\model_config_store.py`、`api\models_router.py`）全部未动。
Phase 1 的 `connection.py`、`search.py`、`workflows\checkpointer.py`、
迁移 001–003 未动。

前端与 Tauri 侧未动。`D:\Novel-OS-Desktop-vendor` 全程只读。

---

## 3. 数据库变更与迁移脚本说明

### 3.1 新增迁移 004

schema 版本从 **3** 升到 **4**。

```text
backend/database/migrations/004_bible_lifecycle.sql
```

| 对象 | 类型 | 用途 |
| --- | --- | --- |
| `bible_asset_lifecycle` | 表 | 承载「已拒绝 / 已删除」，与 `status` 正交 |
| `active_bible_assets` | 视图 | 正常查询的入口，排除已移除资产 |
| `idx_bible_project_status` | 索引 | 待确认提案列表按 `(project_id, status, created_at DESC)` |
| `idx_bible_lifecycle` | 索引 | 回收站按 lifecycle 过滤 |

表结构：

```sql
CREATE TABLE IF NOT EXISTS bible_asset_lifecycle (
    asset_id     TEXT PRIMARY KEY
                 REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    lifecycle    TEXT NOT NULL CHECK (lifecycle IN ('rejected', 'deleted')),
    reason       TEXT,
    changed_by   TEXT NOT NULL CHECK (changed_by IN ('user', 'import')),
    changed_at   TEXT NOT NULL
);
```

CHECK 只允许 `rejected` / `deleted`：**没有行即 active**，
因此绝大多数资产不占额外空间，且「默认可见」不依赖任何默认值设置。
有一条测试钉住这个区别，免得有人误以为漏了一个取值而去「修」CHECK。

### 3.2 为什么用侧表而不是 ALTER TABLE

`runner.py` 要求迁移脚本幂等（脚本执行成功但版本记录失败时会重跑）。
SQLite 没有 `ADD COLUMN IF NOT EXISTS`，重跑会因「duplicate column name」
整体失败。`CREATE TABLE` / `CREATE VIEW` / `CREATE INDEX` 都支持
`IF NOT EXISTS`，侧表方案天然幂等，也完全不改动已有 36 张表的结构与外键图。

已实测：迁移 004 的脚本重复执行不报错。

### 3.3 表数量变化

| 项 | Phase 2 | Phase 3 |
| --- | --- | --- |
| 业务表 | 36 | **37** |
| `schema_migrations` | 1 | 1 |
| 视图 | 0 | **1** |
| `idx_` 索引 | 31 | **33** |
| 触发器 | 3 | 3 |

### 3.4 对现有数据的影响

**零影响。** 迁移 004 只新增对象，不改列、不改数据、不改约束。
已有资产在迁移后一律视为 active（因为侧表里没有它们的行）。

实测：`D:\Novel-OS-Desktop-Data\novel_os.db` 已升到版本 4，
`PRAGMA integrity_check` 为 ok。

### 3.5 回滚

沿用 Phase 1 的决定：不提供 down 迁移。出问题的正确做法是从
`D:\Novel-OS-Desktop-Data\backups\` 还原（规格 19.4）。

---

## 4. 如何运行与如何验证

### 4.1 运行

前置与 Phase 0/1/2 相同，**无新增依赖**。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

```bash
cd /d/Novel-OS-Desktop/frontend
npx tauri dev
```

启动后数据库自动迁移到版本 4。

### 4.2 手动验证：完整的设定录入与确认流程

应用运行中，用界面显示的端口与令牌：

```powershell
$H = @{ 'X-Novel-OS-Token' = '<token>' }
$base = 'http://127.0.0.1:<port>'
$J = 'application/json'

# 1 新建项目，带规格 29.2 的创作参数
$body = @{
  title = '黑焰纪'; genre = 'xuanhuan'
  target_total_words = 1500000; chapter_target_words = 3000
  chapter_word_tolerance = 0.2; revision_max_rounds = 3
} | ConvertTo-Json
$p = Invoke-RestMethod "$base/api/projects" -Method Post -Headers $H -ContentType $J -Body $body
$p | Format-List title, chapter_target_words, pov_mode

# 2 建卷与章节（卷号、章节号留空自动取下一个）
$v = Invoke-RestMethod "$base/api/projects/$($p.project_id)/volumes" -Method Post `
  -Headers $H -ContentType $J -Body (@{ title = '第一卷 放逐' } | ConvertTo-Json)
$c = Invoke-RestMethod "$base/api/volumes/$($v.volume_id)/chapters" -Method Post `
  -Headers $H -ContentType $J -Body (@{ title = '第一章 黑焰'; chapter_goal = '林烬被逐出青岚宗' } | ConvertTo-Json)

# 3 建一条角色提案（模拟规格 5.2 的自然语言录入结果）
$asset = @{
  name = '林烬'
  payload = @{
    identity = '被青岚宗放逐的前任少主'
    appearance = '左眼有黑焰印记'
    role_type = 'protagonist'
  }
  tags = @('林烬', '黑焰', '青岚宗')
  proposed_by_agent = 'setting_structurer'
} | ConvertTo-Json -Depth 4
$a = Invoke-RestMethod "$base/api/projects/$($p.project_id)/bible/character" -Method Post `
  -Headers $H -ContentType $J -Body $asset
# 预期 status=candidate，affects_generation=False，allowed_transitions=[canon, plan]
$a | Format-List status, affects_generation, allowed_transitions

# 4 待确认提案列表
Invoke-RestMethod "$base/api/projects/$($p.project_id)/proposals" -Headers $H |
  Select-Object name, status

# 5 candidate 不进生成上下文（规格最高原则 17）
Invoke-RestMethod "$base/api/projects/$($p.project_id)/bible/character?for_generation=true" -Headers $H
# 预期：空数组

# 6 接受提案为 Canon
$accept = @{ target_status = 'canon'; reason = '用户在确认界面勾选'; canon_since_chapter = 1 } | ConvertTo-Json
$canon = Invoke-RestMethod "$base/api/proposals/$($a.asset_id)/accept" -Method Post `
  -Headers $H -ContentType $J -Body $accept
$canon | Format-List status, affects_generation, allowed_transitions
# 预期：canon / True / 空（Canon 无出边）

# 7 尝试降级 —— 预期 409
try {
  Invoke-RestMethod "$base/api/proposals/$($a.asset_id)/accept" -Method Post `
    -Headers $H -ContentType $J -Body (@{ target_status = 'candidate' } | ConvertTo-Json)
} catch { $_.ErrorDetails.Message }

# 8 改 Canon 不填原因 —— 预期 400
try {
  Invoke-RestMethod "$base/api/bible/character/$($a.asset_id)" -Method Put `
    -Headers $H -ContentType $J -Body (@{ payload = @{ identity = '改了' } } | ConvertTo-Json -Depth 3)
} catch { $_.ErrorDetails.Message }

# 9 变更历史
Invoke-RestMethod "$base/api/bible/character/$($a.asset_id)/history" -Headers $H |
  Select-Object change_type, old_status, new_status, changed_by, reason

# 10 标签检索（全部命中）
Invoke-RestMethod "$base/api/projects/$($p.project_id)/bible-search?match_all=true" -Method Post `
  -Headers $H -ContentType $J -Body (@('林烬','黑焰') | ConvertTo-Json) |
  Select-Object name, status

# 11 16 类总览
Invoke-RestMethod "$base/api/projects/$($p.project_id)/bible" -Headers $H |
  Where-Object { $_.canon_count + $_.plan_count + $_.candidate_count -gt 0 }

# 12 保存正文并看字数对照（规格 29.3）
$content = ('林烬睁开眼，左眼的黑焰印记正在发烫。' * 60)
$ch = Invoke-RestMethod "$base/api/chapters/$($c.chapter_id)" -Method Put `
  -Headers $H -ContentType $J -Body (@{ content = $content } | ConvertTo-Json)
$ch.word_count_report | Format-List verdict, within_tolerance, min_acceptable, max_acceptable, message

# 13 全文检索：2 字走 LIKE，≥3 字走 MATCH
Invoke-RestMethod "$base/api/search" -Method Post -Headers $H -ContentType $J `
  -Body (@{ query = '林烬'; project_id = $p.project_id } | ConvertTo-Json) |
  Select-Object chapter_number, strategy, rank
Invoke-RestMethod "$base/api/search" -Method Post -Headers $H -ContentType $J `
  -Body (@{ query = '黑焰印记'; project_id = $p.project_id } | ConvertTo-Json) |
  Select-Object chapter_number, strategy, rank

# 14 软删除与恢复
Invoke-RestMethod "$base/api/bible/character/$($a.asset_id)?reason=测试删除" -Method Delete -Headers $H |
  Select-Object lifecycle
Invoke-RestMethod "$base/api/projects/$($p.project_id)/bible-archive" -Headers $H |
  Select-Object name, lifecycle
Invoke-RestMethod "$base/api/bible/character/$($a.asset_id)/restore" -Method Post -Headers $H |
  Select-Object lifecycle, status
```

### 4.3 验证软删除没有连带删掉事实

这是软删除存在的核心理由，值得单独确认：

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest \
  "tests/test_asset_layering.py::TestSoftDeleteProtectsFacts" -v
```

### 4.4 自动化测试

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
```

用 Bash 而非 PowerShell（理由见 Phase 0 报告 6.1：PowerShell 5.1 会把原生 exe
写到 stderr 的内容包装成 `NativeCommandError` 并把 `$?` 置为 false，
即使退出码是 0）。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
```

---

## 5. 已通过的测试与测试命令

### 5.1 总计 851 项通过

```bash
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
# 结果：851 passed, 14 warnings in 59.00s
```

| 测试文件 | 项数 | 阶段 |
| --- | --- | --- |
| `test_bible_contracts.py` | 134 | Phase 3 新增 |
| `test_projects_api.py` | 66 | Phase 3 新增 |
| `test_bible_api.py` | 60 | Phase 3 新增 |
| `test_asset_layering.py` | 51 | Phase 3 新增 |
| `test_bible_service.py` | 46 | Phase 3 新增 |
| `test_real_providers.py` | 68 | Phase 2 |
| `test_migrations.py` | 65 | Phase 1 |
| `test_models_api.py` | 58 | Phase 2 |
| `test_resolver.py` | 48 | Phase 2 |
| `test_state_manager.py` | 41 | Phase 1 |
| `test_search.py` | 35 | Phase 1 |
| `test_secret_store.py` | 35 | Phase 2 |
| `test_checkpointer.py` | 29 | Phase 1 |
| `test_fake_provider.py` | 24 | Phase 0 |
| `test_crew_llm.py` | 23 | Phase 2 |
| `test_architecture_guards.py` | 19 | Phase 1（Phase 3 加了 3 项） |
| `test_paths_and_logging.py` | 17 | Phase 0 |
| `test_launch_token.py` | 13 | Phase 0 |
| `test_telemetry_disabled.py` | 13 | Phase 0 |
| `test_sidecar_database_wiring.py` | 6 | Phase 1 |

Phase 3 新增 **357 项**（含 3 项新守卫），Phase 0/1/2 的 491 项无回归。

### 5.2 值得单独说明的测试

**三处类型清单必须一致**（`test_bible_contracts.py`）。
`test_enum_matches_migration_check_constraint` 用正则从迁移 001 抓出
`bible_assets.asset_type` 的 CHECK 清单，与枚举逐项比对。防的是
「只改了枚举没改迁移」——那样用户建新类型资产时会撞 CHECK 失败，
错误信息是 SQLite 的英文原文，与真实原因毫无关联。
同类测试还覆盖 status 与 lifecycle 的 CHECK。

**3×3 迁移组合穷举**（`test_asset_layering.py::TestTransitionMatrix`）。
9 个组合逐一验证：合法的必须成功、同层的必须是无操作、非法的必须抛异常
**且状态不变**。合法边只有 4 条，用 if 散写必然漏掉某些组合，
而漏掉的那条一旦是「canon 能被降级」，整个 Canon 可信性就没了。

**被拒绝的操作不留历史**（`test_demotion_leaves_no_history_entry`）。
写了历史却没改状态，会让审计日志与实际状态不一致。

**软删除保护事实**（`test_related_truth_event_survives_soft_delete`）。
建一条引用角色资产的 TruthEvent，软删角色后断言事件仍存在。
这条测试直接对应软删除方案存在的理由。

**已删除资产不重回上下文**（`test_deleted_asset_leaves_canon_queries`）。
同时断言 `list_canon()`、`find_by_tags()`、`list_generation_visible()`
三条路径都不再返回它。三条都测是因为漏一处的后果是
「删掉的设定还在影响生成」，且几十章后才会显现。

**默认值必须安全**（`test_find_by_tags_defaults_to_canon_only`）。
Context Builder 走标签命中，默认返回 candidate 就等于让提案自动进上下文。

**两处状态清单同步**（`test_projects_api.py::TestStatusListsStayInSync`）。
断言 `schemas/project.py` 的 `USER_SETTABLE_CHAPTER_STATUSES` 与
`StateManager.CHAPTER_USER_SETTABLE_STATUSES` 一致，且 DTO 能提交的项目字段
都在 State Manager 的白名单里。只改一边会表现为
「我明明填了但没生效」或「DTO 放过了但数据层拒绝」。

**新接口的令牌校验**（`test_bible_api.py::TestNewEndpointsRequireToken`）。
参数化覆盖 10 个新路径，断言缺令牌返回 401。一个漏校验的接口就足以让
本地任意进程读写用户的设定库。

**草稿不进检索**（`test_draft_is_not_searchable`）。
往草稿里写一个独一无二的词，断言全文检索搜不到。

**三条新守卫**（`test_architecture_guards.py`）：

1. `services/` 与 `api/` 的 SQL 常量里不得出现对 Story Bible 四张表的写操作
2. 该守卫的反向测试——构造违规样本，断言守卫能抓到
3. `repositories.py` 里任何 `FROM bible_assets` 都必须关联生命周期表

### 5.3 Phase 0 验证无回归

```powershell
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
# 结果：通过 21 项，失败 0 项，退出码 0
```

### 5.4 git 卫生

`git status` 无禁止项。119 个待跟踪文件全部是应入库的源码、配置、文档、
锁文件——无 `.venv` / `node_modules` / 缓存 / 构建产物 / 运行数据 /
vendor 源码 / DPAPI 密文。

仍**未执行任何 commit**（规格 30.1 第 7 条）。

### 5.5 一处测试自身的错误

`test_punctuation_excluded_from_count` 初版断言
`count_chinese_words("林 烬\n睁开眼") == 4`，实际返回 5。
是测试的期望写错了（排除空白后是「林烬睁开眼」5 字），
`count_chinese_words()` 的行为正确。已更正并补了全角空格的用例。

---

## 6. 已知问题与限制

### 6.1 已修：Phase 1 的拒绝提案没有真正生效

Phase 1 的 `reject_asset()` 只写 history、`status` 仍是 `candidate`，
被拒绝的提案会继续出现在待确认列表里。见 1.4 节。

这不是 Phase 1 的疏忽那么简单——根因是把「分层」与「生命周期」两个维度
塞进了一个字段，而规格 10.1 只给了三个 status 取值。迁移 004 拆开两个维度。

### 6.2 已修：Phase 1 的历史归因不准

用户手工建 Canon 被记成 `changed_by='state_manager'`，
让「谁建的这条设定」在审计里读不出来。见 1.5 节。

### 6.3 Canon 无法降级，只能修改或删除

`ALLOWED_TRANSITIONS[canon]` 是空集，这是按 phase-0-design 4.2 的迁移图
落地的。代价：用户若把一条设定误确认为 Canon，无法把它退回 candidate
重新讨论，只能改内容或软删除后重建。

判断：这个代价可以接受，因为反过来的代价更大——允许 Canon 降级就意味着
「Canon 是已确认的事实」不再是不变量，事实网关（规格 9.1）与连续性检查
都会失去基准。错误信息里明确给出两条替代路径。

若将来实际使用中发现这个限制太硬，正确的加法是引入显式的
「撤销确认」动作（带独立的历史 change_type 与用户二次确认），
而不是放开 `ALLOWED_TRANSITIONS`。

### 6.4 `narrative_lines` 与 `outlines` 表本阶段未使用

见 1.10 节的判定。两张表已存在但没有写入方，`narrative_line` 与 `outline`
两类资产只落 `bible_assets`。

影响：规格 12.3 的停滞告警与规格第 13 章的滚动近纲更新需要运行态字段
（`last_active_chapter`、`revision`），Phase 6 落地时要做投影。
两边字段刻意保持对应，投影不必转换语义。

### 6.5 `reference` 类型的 Canon 禁令是本阶段的判断

规格第 10 章把「参考素材与灵感片段」列为 16 类之一，
规格 10.1 说 16 类「每类都有 status 字段，取值 canon / plan / candidate」。
严格按字面读，`reference` 也该能成为 canon。

本阶段判断它不该：规格 11.2 的固定注入清单里没有这一类，
而 Canon 的定义是「已确认的**事实**，影响后续生成，最高优先级」。
外部素材成为「小说内的事实」在概念上不通。

这是本阶段唯一一处对规格字面的收紧，在此明确记录。
若判断有误，改动范围很小：删掉 `CANON_FORBIDDEN_TYPES` 里的一项
与两处对应的校验调用。

### 6.6 `payload` 整体替换而非合并

`PUT /api/bible/{type}/{id}` 传 `payload` 时是整体替换。
前端必须先 GET 拿到完整 payload，改动后整体提交。

选择整体替换而非合并的理由：合并无法表达「删掉某个字段」，
且校验结果会依赖历史状态（部分字段的跨字段校验需要看到完整对象）。
代价是前端多一次 GET，Phase 10 做设定编辑界面时本来就要先加载现有内容。

### 6.7 资产名不进 FTS5

`chapters_fts` 只索引章节正文与标题。资产名的模糊筛选走
`LIKE '%…%'` + `idx_bible_name`。

影响：资产数量到几千条时，`name_contains` 查询会退化。
自用项目单本书的资产量级在数百到一两千，可接受。
若 Phase 11 压测发现问题，方案是为 `bible_assets` 建独立的 FTS5 虚拟表
（同样用 trigram，与 `chapters_fts` 一致），只影响 `repositories.py`。

### 6.8 `custom_fields` 的值只能是字符串

`dict[str, str]`，不允许嵌套结构或数值。理由是设定库里的自定义内容
本质是给人读的文本，允许嵌套会让 UI 无法通用渲染。

代价：用户想存结构化的自定义数据（比如一张属性表）只能自己序列化成字符串。
这是刻意的取舍——真正需要结构的字段应该进契约，而不是进逃生口。

### 6.9 提案的批量确认尚未提供

规格 18.4 的 Canon 变更确认界面是批量的（`[全选] [提交选中项]`）。
本阶段的 `POST /api/proposals/{id}/accept` 是单条接口。

批量提交实际上已经在 `commit_chapter()` 的 `asset_changes` 参数里
（Phase 1 已实现，本阶段接入了新的迁移校验），它是章节提交流程的一部分。
独立于章节的批量确认接口留到 Phase 9 与提交流程一起做，
避免出现两套语义相近但事务边界不同的批量确认。

### 6.10 尚未实现（按规格属后续阶段）

| 项 | 落地阶段 | 本阶段已就绪的部分 |
| --- | --- | --- |
| Lorebook CRUD（规格 11.1） | Phase 4 | 表已建 |
| ContextPacket 与 Context Builder | Phase 4 | `list_generation_visible()`、`find_by_tags()` 是它的取数入口 |
| 三级大纲写入 API（规格第 13 章） | Phase 6 | `outline` 资产契约、`outlines` 表 |
| 叙事线运行态与停滞告警（规格 12.3） | Phase 6 | `narrative_line` 资产契约、`narrative_lines` 表 |
| 伏笔到期提醒与回收校验 | Phase 8 | `foreshadow` 资产契约与状态机 |
| 事实断言写入（`GET /api/characters/{id}/facts` 现在返回空） | Phase 9 | 读接口已就绪，响应里带说明避免被当成 bug |
| 故事健康报告 | Phase 9/10 | — |
| 项目导出、导入、备份 | Phase 11 | — |

`GET /api/characters/{id}/facts` 当前必然返回空数组，因为
`fact_assertions` 由提交后闭环写入（规格第 16 章第 5 项）。
响应里带 `note` 字段说明这一点，不让用户以为是 bug（规格 23.1）。

---

## 7. 下一阶段计划

### Phase 4：Context Builder

规格第 22 章完成标准：「ContextPacket、固定注入顺序、预算裁剪、来源清单」。

输入是 `docs\phase-0-design.md` 第 6.1 项（ContextPacket 的 Pydantic 草案）
与规格 11.2 的固定检索规则。数据表已在 Phase 1 建好
（`context_packets`、`context_packet_sections`、`lorebook_entries`、
`lorebook_tags`），本阶段又备好了取数入口。

计划任务：

1. **Lorebook CRUD**：规格 11.1 的字段（tags、weight、scope、always_on、
   max_tokens、enabled），规格 26.3 的三个接口
2. **ContextPacket 契约**：设计文档 6.1 已给草案，含
   `check_untrimmable_present` 校验器——红线与章节目标被裁剪就是 bug，
   直接拒绝构造
3. **固定注入顺序**：规格 11.2 的 10 类来源，枚举顺序即优先级。
   标签命中优先于语义检索，语义检索只是补充
4. **预算裁剪**：超预算时按顺序从后往前裁，第 1、2 项（红线、章节目标）
   不可裁剪；每次裁剪记入 `truncated_sources` 并在 UI 可见
5. **来源清单与 content_hash**：完整 `source_manifest` 用于溯源，
   `content_hash` 用于缓存与复现（同一章重跑节点时不重复组装）
6. **每槽位独立预算**：`capability_bindings.context_budget` 已有列
7. **性能测试**：phase-0-design 第 14 项风险 2 要求「Phase 4 落地 Context
   Builder 时就写性能测试，不等 Phase 11」。用生成语料造 300 章 / 2000 资产
   的库，断言单次组装在可接受时间内完成

### 本阶段留给 Phase 4 的接口

| 入口 | 对应规格 11.2 的注入项 |
| --- | --- |
| `BibleRepository.list_canon(project_id, 'redline')` | 第 1 项 红线，永远注入不可裁剪 |
| `ChapterRepository.get()` 的 `chapter_goal` | 第 2 项 章节目标 |
| `BibleRepository.find_by_tags()` | 第 3 项 标签命中 |
| `BibleRepository.list_generation_visible()` | 第 5、6、8 项 角色 Canon、世界规则、叙事线 |
| `BibleRepository.list_by_type(..., 'foreshadow')` | 第 7 项 到期伏笔 |
| `ChapterRepository.get_recent_committed()` | 第 9 项 滚动摘要 + 最近 N 章 |

第 4 项（always_on 的 Lorebook）与第 10 项（语义检索）需要 Phase 4 自己补：
前者是 Lorebook CRUD 的一部分，后者是 MVP 暂缓项（规格 21.2），
只留接口与数据字段。

### 需要注意的事项

Phase 4 是第一次把 Story Bible 的数据真正喂给模型。三点纪律：

- **`candidate` 绝不进上下文。** 本阶段已把这条测好
  （`TestCandidateNeverEntersContext`），Phase 4 的 Context Builder
  必须走 `list_generation_visible()` 或 `list_canon()`，
  不要新写查询绕过视图
- **`plan` 进上下文但必须标注「计划中，可被推翻」**（phase-0-design 4.3）。
  这是 prompt 层面的要求，不是数据层的
- **裁剪必须可见。** 规格 11.4 要求任何裁剪都记录到 `truncated_sources`
  并在 UI 可见。静默裁剪会让用户困惑「为什么这次生成忘了那条设定」

按规格 30.1 第 12 条，**Phase 3 在此停止，等待明确确认后才进入 Phase 4**。
