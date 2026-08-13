# Phase 0 设计记录

本文件是开发规格书第 30.2 节要求的 14 项设计。规格书工作区副本位于
`docs\Novel-OS-Desktop-开发规格书.md`，是项目内唯一依据。

- 编写日期：2026-08-13
- 对应阶段：Phase 0 项目脚手架与技术验证
- 实现状态：本文件描述的第 1、2、10、11、12、13 项已在 Phase 0 落地并通过验证；
  第 3 到 9 项是 Phase 1 到 Phase 8 的落地依据，本阶段只定契约不写实现。

规格第 30.1 节第 8 条要求「发现可自行确定的小问题时，采用本规格与既有技术栈最一致的
保守默认值，并在设计记录中写清假设」。全文凡属此类选择，都标注为**假设**并给出理由。

---

## 1. 完整项目目录结构

以下是 Phase 0 结束时的实际结构。标注 `[P0]` 的已存在，`[后续]` 的是预留位置，
由对应 Phase 创建。

```text
D:\Novel-OS-Desktop\                       PROJECT_ROOT
├── docs\                                  [P0] 规格书、阶段设计、阶段报告
│   ├── Novel-OS-Desktop-开发规格书.md     [P0] 工作区副本，项目内依据
│   ├── phase-0-design.md                  [P0] 本文件
│   └── phase-0-report.md                  [P0] 阶段报告
├── scripts\
│   ├── dev-env.ps1                        [P0] 开发环境入口，设置 D 盘环境变量
│   └── verify-phase0.ps1                  [P0] Phase 0 端到端验证
├── backend\                               Python sidecar
│   ├── main.py                            [P0] 入口，顶部关遥测，随机端口+令牌
│   ├── requirements.txt                   [P0] 精确锁版本
│   ├── pytest.ini                         [P0] 测试配置
│   ├── .venv\                             [P0] 虚拟环境，不入 git
│   ├── api\
│   │   └── health.py                      [P0] GET /health
│   ├── utils\
│   │   ├── auth.py                        [P0] 启动令牌中间件
│   │   ├── paths.py                       [P0] 运行数据路径解析
│   │   └── logging_setup.py               [P0] 日志与脱敏
│   ├── providers\
│   │   ├── base.py                        [P0] Provider 抽象 + Base URL 规范化
│   │   └── fake.py                        [P0] Fake Provider
│   ├── database\                           [P1] schema、迁移、State Manager
│   ├── schemas\                            [P1] Pydantic 契约
│   ├── models\                             [P2] 模型配置与能力槽位解析
│   ├── agents\                             [P5+] 30 个 Agent 实现
│   ├── workflows\                          [P7] LangGraph 状态图与 Checkpointer
│   ├── memory\                             [P9] Story Memory Engine
│   ├── services\                           [P3+] 业务服务层
│   ├── prompts\                            [P5+] 每个 agent_id 一个目录
│   │   └── shared\                         通用 prompt 片段
│   ├── config\genre_profiles\              [P8] 题材权重配置
│   └── tests\                             [P0] 67 项测试
│       ├── conftest.py                    [P0] 最早期关遥测
│       ├── support\fake_llm.py            [P0] CrewAI 用假 LLM
│       ├── test_telemetry_disabled.py     [P0]
│       ├── test_launch_token.py           [P0]
│       ├── test_fake_provider.py          [P0]
│       └── test_paths_and_logging.py      [P0]
├── frontend\                              Tauri + React + TS
│   ├── package.json                       [P0] 精确锁版本
│   ├── package-lock.json                  [P0] 入 git
│   ├── tsconfig.json / tsconfig.node.json [P0] strict 模式
│   ├── vite.config.ts                     [P0]
│   ├── index.html                         [P0]
│   ├── node_modules\                      [P0] 不入 git
│   ├── dist\                              [P0] 构建产物，不入 git
│   ├── src\
│   │   ├── main.tsx                       [P0] 挂载点
│   │   ├── app\App.tsx                    [P0] Phase 0 验证界面
│   │   ├── services\sidecarClient.ts      [P0] 唯一后端调用出口，附带令牌
│   │   ├── stores\sidecarStore.ts         [P0] Zustand 连接状态
│   │   ├── types\sidecar.ts               [P0] 类型定义
│   │   ├── styles\global.css              [P0] 深色主题基础样式
│   │   ├── components\                     [P10] 通用组件
│   │   ├── layouts\                        [P10] 三栏工作台
│   │   ├── pages\                          [P10] 页面
│   │   └── features\                       [P5+] 按功能分组
│   └── src-tauri\
│       ├── Cargo.toml / Cargo.lock        [P0] 入 git
│       ├── build.rs                       [P0]
│       ├── tauri.conf.json                [P0] 窗口与 CSP
│       ├── capabilities\default.json      [P0] 最小权限集
│       ├── icons\                         [P0] 仅 Windows 所需
│       └── src\
│           ├── main.rs                    [P0] 入口
│           ├── lib.rs                     [P0] 应用装配与退出清理
│           └── sidecar.rs                 [P0] sidecar 生命周期
├── .tooling\                              [P0] 不入 git
│   ├── cargo\  rustup\                    Rust 工具链
│   └── downloads\                         rustup-init.exe
├── .cache\pip\  .cache\npm\               [P0] 不入 git
├── .build\cargo-target\                   [P0] Rust 产物，不入 git
├── .build\sidecar\                        [P11] PyInstaller work/dist
├── .tmp\                                  [P0] 不入 git
└── .gitignore                             [P0]

D:\Novel-OS-Desktop-Data\                  RUNTIME_ROOT，全部不入 git
├── novel_os.db                            [P1] SQLite 唯一事实源
├── indexes\                               [后续] Chroma 等可重建派生索引
├── logs\sidecar.log                       [P0] 滚动日志，8 MiB × 5
├── backups\                               [P11] 自动备份与还原点
├── exports\                               [P11] 用户导出
└── secrets\                               [P2] DPAPI 加密后的密钥文件

D:\Novel-OS-Desktop-vendor\                VENDOR_ROOT，只读，不入 git
├── ORIGIN.md  THIRD_PARTY_NOTICES.md
├── langgraph\                             commit 644815f9…  1.2.11
└── crewAI\                                commit 27083f41…  1.15.15
```

**假设**：规格第 2 章的前端目录清单未提及 `src-tauri`，但 Tauri 2.x 要求它与
`package.json` 同级。放在 `frontend\src-tauri\`，前端相关的一切集中在 `frontend\` 下。

**假设**：规格 25.2 写「frontend\node_modules\；若脚手架放在根目录则用根目录
node_modules」。这里选 `frontend\node_modules`，因为 Tauri CLI 需要与 `package.json`
同级解析依赖。

---

## 2. 技术选型确认

对照规格第 25 章。**实测值**列是 2026-08-13 在本机与 PyPI / npm 上核对的结果。

| 层 | 规格要求 | 实测值 | 判定 |
| --- | --- | --- | --- |
| 桌面外壳 | Tauri 2.x | tauri 2 crate / CLI 2.11.4 | 一致 |
| 前端框架 | React 18 或 19 | React 19.2.8 | 一致 |
| 构建 | Vite | Vite 8.2.1 | 一致，见调整 1 |
| 前端状态 | Zustand 最新稳定版 | 5.0.15 | 一致 |
| 前端路由 | React Router 6.x 或状态切换 | 未引入 | 见调整 2 |
| 编辑器 | CodeMirror 6 或 Tiptap | 未引入 | 见调整 3 |
| 后端框架 | FastAPI 最新稳定版 | 0.141.1 | 一致 |
| Python | CPython 3.13.13 | 3.13.13，规格给定路径 | 一致 |
| 数据校验 | Pydantic 2.11.9–2.12.x | 2.12.5 | 一致，见调整 4 |
| 数据库 | SQLite，WAL + FTS5 | Python 内置 sqlite3 | Phase 1 落地 |
| 编排 | LangGraph 1.2.11 | 1.2.11 | 一致 |
| 多角色 | CrewAI 1.15.15 | 1.15.15 | 一致 |
| 打包 | PyInstaller 最新稳定版 | 6.22.0 | 一致 |
| Node | v24.16.0 | v24.16.0 | 一致 |
| Git | 2.53.0 | 2.55.0.windows.4 | 见调整 5 |
| Rust | 需先装，本机无 cargo | 1.97.1，装在 D 盘 | 已装 |
| MSVC | Tauri 需要 | VS Community 2026，MSVC 14.51.36231，SDK 10.0.26100.0 | 已有 |
| WebView2 | Tauri 需要 | 151.0.4129.78 | 已有 |

### 实际调整及理由

**调整 1：TypeScript 选 5.9.3，不用最新的 7.0.2。**
npm 上 TypeScript 已发布 7.0.2（Go 重写的原生编译器）。规格第 25 章只写
「React + TypeScript」未指定版本。选 5.9.3 的理由：TS 7 刚发布，Vite / Tauri /
`@types/react` 生态的类型行为尚未充分验证，Phase 0 的任务是把地基打稳，
不引入这层不确定性。Vite 相应选 8.2.1，因为 `@vitejs/plugin-react@6` 的
peerDependencies 明确要求 `vite ^8.0.0`，两者是配套组合。

**调整 2：不引入 React Router。**
规格第 25 章写「或直接用状态切换，不强制」。本项目是单窗口桌面应用，
第 18.1 节的三栏工作台是固定布局，中栏在「章节编辑器 / AI Studio」间切换。
用 Zustand 存当前视图状态即可，不需要 URL 路由。少一个依赖。

**调整 3：编辑器延后到 Phase 10 选型。**
CodeMirror 6 与 Tiptap 的差异要在实际需求（选区工具条、diff 高亮、
大文本性能）明确后才能判断。Phase 0 引入会变成盲选。

**调整 4：Pydantic 停在 2.12.5，不用 PyPI 最新的 2.13.4。**
CrewAI 1.15.15 声明 `pydantic>=2.11.9,<2.13`（vendor `ORIGIN.md` 已记录）。
2.12.5 是允许范围内的最高版本。

**调整 5：Git 2.55.0 高于规格记录的 2.53.0。**
本机已装版本，只用于版本控制，无兼容性影响。不降级。

**调整 6：移除 `@tauri-apps/plugin-shell`。**
初版 `package.json` 里加了它，实际不需要——sidecar 由 Rust 侧用标准库
`std::process::Command` 直接启动。少一个依赖、少一层权限面。
`capabilities\default.json` 只开 `core:default`。

**调整 7：所有 `.ps1` 必须存为 UTF-8 with BOM。**
本机是 Windows PowerShell 5.1，对无 BOM 的 `.ps1` 按系统 ANSI 代码页（GBK）
解码。规格要求「面向用户的所有文案用中文」，脚本里的中文注释在 GBK 解码下
字节错位，会吞掉后续代码的换行，报出一串与真实原因无关的 `Unexpected token`。
`dev-env.ps1` 第一版就踩了这个坑。

### 依赖体积实测（规格 9.9 要求的数字）

| 项 | 实测 |
| --- | --- |
| `backend\.venv` 总体积 | **754.2 MB** |
| venv 内包数量 | 166 个 |
| Rust 工具链 `.tooling\` | 762.1 MB |
| 前端 `node_modules` | 27 个包，0 漏洞 |

754.2 MB 的 venv 主要来自 CrewAI 依赖树（chromadb、lancedb、tokenizers、
pdfplumber、openpyxl、opentelemetry 全套）。PyInstaller 打包后的实际体积
要到 Phase 11 才能测准，但按此基数，规格 9.9 预估的「数百 MB」成立。
规格 25.1 已明确自用项目对打包体积不敏感，因此不触发 9.9 的三步收窄流程；
若 Phase 11 实测不可接受，按 9.9 顺序处理，第 3 条（自研轻量圆桌循环）是预留退路。

---

## 3. SQLite 完整表结构设计

Phase 1 的落地依据。原则：

- SQLite 是唯一事实源（规格最高原则 14）。向量库只是可删除、可重建的派生索引。
- 全库开 `PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`、
  `PRAGMA synchronous=NORMAL`（自用单机，NORMAL 足够且写入更快）。
- 时间统一存 ISO 8601 UTC 字符串（`TEXT`），不用 Unix 时间戳，便于直接读库排错。
- 主键统一用 `TEXT`（UUID）而非自增整数：导出导入、跨库合并时不会撞号。
- 布尔用 `INTEGER NOT NULL DEFAULT 0` 加 `CHECK (col IN (0,1))`。
- 结构化载荷（Agent 输出、Blueprint 等）存 `TEXT` 的 JSON，
  由 Pydantic 在应用层校验。SQLite 的 JSON1 函数只用于查询，不作为校验手段。

### 3.1 模型配置（规格 3.5）

```sql
CREATE TABLE model_providers (
    provider_id       TEXT PRIMARY KEY,
    display_name      TEXT NOT NULL,
    provider_type     TEXT NOT NULL
                      CHECK (provider_type IN ('anthropic','deepseek','openai',
                                               'openai_compatible','local','custom')),
    -- 规格 25.1.1：只存协议加主机，末尾无 / 也无 /v1。写入前规范化，保存后回读校验。
    base_url          TEXT NOT NULL,
    -- 密钥绝不存库。这里只存 secrets\ 目录下 DPAPI 密文文件的引用键，
    -- 以及尾 4 位用于 UI 显示（规格 19.1、19.3）。
    api_key_ref       TEXT,
    api_key_last4     TEXT,
    enabled           INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE model_configs (
    model_config_id       TEXT PRIMARY KEY,
    provider_id           TEXT NOT NULL
                          REFERENCES model_providers(provider_id) ON DELETE CASCADE,
    -- 模型名由用户填写。代码中不得出现任何真实模型名（规格最高原则 15）。
    model_name            TEXT NOT NULL,
    display_name          TEXT,
    context_window        INTEGER NOT NULL,
    max_output_tokens     INTEGER,
    supports_structured   INTEGER NOT NULL DEFAULT 0 CHECK (supports_structured IN (0,1)),
    supports_streaming    INTEGER NOT NULL DEFAULT 0 CHECK (supports_streaming IN (0,1)),
    supports_embedding    INTEGER NOT NULL DEFAULT 0 CHECK (supports_embedding IN (0,1)),
    -- embedding 维度变化必须触发向量索引重建（规格 3.4）。
    embedding_dimensions  INTEGER,
    price_input_per_1m    REAL,
    price_output_per_1m   REAL,
    enabled               INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    UNIQUE (provider_id, model_name)
);

-- 能力槽位绑定。slot 是规格 3.1 的 9 个固定值，用 CHECK 约束住，
-- 新增槽位必须同时改这里和第 3.1 节表格。
CREATE TABLE capability_bindings (
    capability_slot   TEXT PRIMARY KEY
                      CHECK (capability_slot IN (
                          'conversation_reasoning','setting_structuring','creative_longform',
                          'planning_reasoning','review_reasoning','extraction_structured',
                          'continuity_check','ai_style_detection','embedding')),
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE SET NULL,
    context_budget    INTEGER,   -- 规格 11.4：每槽位可单独配上下文预算上限
    updated_at        TEXT NOT NULL
);

-- Agent 注册表。30 个 agent_id 见规格第 27 章，由迁移脚本预置。
CREATE TABLE agents (
    agent_id                 TEXT PRIMARY KEY,
    agent_name               TEXT NOT NULL,
    agent_group              TEXT NOT NULL
                             CHECK (agent_group IN ('planning','writing','review','memory')),
    capability_slot          TEXT NOT NULL
                             REFERENCES capability_bindings(capability_slot),
    requires_structured_output INTEGER NOT NULL DEFAULT 1
                             CHECK (requires_structured_output IN (0,1)),
    requires_streaming       INTEGER NOT NULL DEFAULT 0 CHECK (requires_streaming IN (0,1)),
    allow_user_override      INTEGER NOT NULL DEFAULT 1 CHECK (allow_user_override IN (0,1)),
    max_input_tokens         INTEGER,
    max_output_tokens        INTEGER,
    max_cost                 REAL,
    max_retries              INTEGER NOT NULL DEFAULT 3,
    temperature              REAL,
    top_p                    REAL,
    prompt_version           TEXT NOT NULL DEFAULT 'v1',
    schema_version           TEXT NOT NULL DEFAULT 'v1',
    enabled                  INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1))
);

-- Agent 级模型覆盖（规格 3.2 优先级第 2 级）。留空则继承能力槽位。
CREATE TABLE agent_model_bindings (
    agent_id          TEXT PRIMARY KEY REFERENCES agents(agent_id) ON DELETE CASCADE,
    model_config_id   TEXT NOT NULL REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    updated_at        TEXT NOT NULL
);

-- 单次任务临时指定模型（规格 3.2 优先级第 1 级）。
CREATE TABLE agent_run_overrides (
    override_id       TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL,
    agent_id          TEXT NOT NULL REFERENCES agents(agent_id) ON DELETE CASCADE,
    model_config_id   TEXT NOT NULL REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    created_at        TEXT NOT NULL
);

CREATE TABLE model_test_results (
    test_id           TEXT PRIMARY KEY,
    provider_id       TEXT REFERENCES model_providers(provider_id) ON DELETE CASCADE,
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    success           INTEGER NOT NULL CHECK (success IN (0,1)),
    latency_ms        INTEGER,
    -- 规格 25.1.1 第 5 条：404 时必须记录实际请求 URL，避免误诊为模型不存在。
    request_url       TEXT,
    http_status       INTEGER,
    error_type        TEXT,
    error_detail      TEXT,
    tested_at         TEXT NOT NULL
);

CREATE INDEX idx_model_configs_provider ON model_configs(provider_id);
CREATE INDEX idx_model_test_results_provider ON model_test_results(provider_id, tested_at DESC);
```

### 3.2 项目、卷、章节（规格 26.2、29.2）

```sql
CREATE TABLE projects (
    project_id              TEXT PRIMARY KEY,
    title                   TEXT NOT NULL,
    -- 规格 29.2 的项目级创作参数。这些是普通配置，不是 Agent 决策。
    genre                   TEXT NOT NULL DEFAULT 'default',
    target_total_words      INTEGER,
    chapter_target_words    INTEGER NOT NULL DEFAULT 3000,
    chapter_word_tolerance  REAL NOT NULL DEFAULT 0.20,
    scenes_per_chapter_min  INTEGER NOT NULL DEFAULT 2,
    scenes_per_chapter_max  INTEGER NOT NULL DEFAULT 4,
    hook_required           INTEGER NOT NULL DEFAULT 1 CHECK (hook_required IN (0,1)),
    pov_mode                TEXT NOT NULL DEFAULT 'third_limited'
                            CHECK (pov_mode IN ('first','third_limited','third_omniscient')),
    revision_max_rounds     INTEGER NOT NULL DEFAULT 2,
    candidate_count         INTEGER NOT NULL DEFAULT 1,
    chapter_token_budget    INTEGER,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE volumes (
    volume_id       TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    volume_number   INTEGER NOT NULL,
    title           TEXT NOT NULL,
    summary         TEXT,
    status          TEXT NOT NULL DEFAULT 'planning'
                    CHECK (status IN ('planning','writing','completed','abandoned')),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (project_id, volume_number)
);

CREATE TABLE chapters (
    chapter_id        TEXT PRIMARY KEY,
    volume_id         TEXT NOT NULL REFERENCES volumes(volume_id) ON DELETE CASCADE,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_number    INTEGER NOT NULL,
    title             TEXT NOT NULL,
    -- 正文。草稿与已确认正文分开存：草稿不是事实（规格最高原则 13）。
    content           TEXT NOT NULL DEFAULT '',
    draft_content     TEXT,
    chapter_goal      TEXT,
    -- 字数由代码统计，不做成 Agent（规格 7.5、29.3）。
    word_count        INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'planned'
                      CHECK (status IN ('planned','drafting','reviewing','revising',
                                        'awaiting_confirm','committed')),
    summary           TEXT,
    committed_at      TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE (project_id, chapter_number)
);

-- 章节历史版本（规格 26.2 GET /api/chapters/{id}/versions）。
CREATE TABLE chapter_versions (
    version_id      TEXT PRIMARY KEY,
    chapter_id      TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    version_number  INTEGER NOT NULL,
    content         TEXT NOT NULL,
    word_count      INTEGER NOT NULL,
    -- 谁改的：user 手动编辑 / agent 修订 / commit 提交快照。
    source          TEXT NOT NULL CHECK (source IN ('user','agent','commit','import')),
    source_detail   TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (chapter_id, version_number)
);

CREATE INDEX idx_chapters_project_number ON chapters(project_id, chapter_number);
CREATE INDEX idx_chapters_volume ON chapters(volume_id, chapter_number);
CREATE INDEX idx_chapters_status ON chapters(project_id, status);
CREATE INDEX idx_chapter_versions ON chapter_versions(chapter_id, version_number DESC);
```

**FTS5 全文检索**（规格 21.1 第 4 项）。用外部内容表模式，避免正文存两份：

```sql
CREATE VIRTUAL TABLE chapters_fts USING fts5(
    title, content,
    content='chapters',
    content_rowid='rowid',
    -- 中文必须用 unicode61 并关掉默认的按空格分词依赖；
    -- Phase 1 先用 trigram 保证中文子串可检索。
    tokenize='trigram'
);

CREATE TRIGGER chapters_fts_insert AFTER INSERT ON chapters BEGIN
    INSERT INTO chapters_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;
CREATE TRIGGER chapters_fts_delete AFTER DELETE ON chapters BEGIN
    INSERT INTO chapters_fts(chapters_fts, rowid, title, content)
        VALUES('delete', old.rowid, old.title, old.content);
END;
CREATE TRIGGER chapters_fts_update AFTER UPDATE ON chapters BEGIN
    INSERT INTO chapters_fts(chapters_fts, rowid, title, content)
        VALUES('delete', old.rowid, old.title, old.content);
    INSERT INTO chapters_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;
```

**假设**：中文分词选 `trigram` 而非 `unicode61`。理由：`unicode61` 把连续汉字
当作一个大词，搜「林烬」搜不到「林烬睁开眼」。`trigram` 支持任意子串匹配，
代价是索引变大——自用项目可接受。Phase 11 百万字压测时复核性能。

> **Phase 1 实测修正（2026-08-13）**：trigram 索引 3 字符片段，因此 `MATCH`
> 查询**少于 3 个字符必然返回 0 命中**——而中文人名大量是 2 字（林烬、苏挽）。
> 好在 trigram 同时会加速 `LIKE '%…%'`（它是唯一支持 LIKE 优化的 FTS5 分词器），
> 2 字查询走 LIKE 可以正常命中。
>
> 落地方式：检索层按查询长度分派，≥3 字走 `MATCH`（有 rank 与 snippet），
> ≤2 字走 `LIKE`（无 rank，按章节号排序）。两者都吃 trigram 索引。
> 见 `backend/database/search.py` 与 `tests/test_search.py`。

### 3.3 Story Bible 16 类资产（规格第 10 章）

设计选择：**不为 16 类资产各建一张表，而用一张 `bible_assets` 主表 + 类型化 JSON 载荷。**

理由：

- 规格 26.3 的接口是 `GET /api/projects/{id}/bible/{asset_type}` —— 统一形态，
  16 张表会让路由层写 16 个分支。
- 三层分层（Canon / Plan / Candidate）、变更历史、提案接受/拒绝对所有类型逻辑相同，
  单表可以只实现一次。
- 各类型的差异字段用 JSON 存，Pydantic 按 `asset_type` 分派到对应模型校验。
  这不是「用 JSON 逃避建模」——每类都有严格的 Pydantic 契约，只是落库形态统一。

代价：跨类型的字段级 SQL 查询要用 `json_extract`。可接受——真正高频的检索
走 FTS5 与标签索引，不靠字段级 SQL。

```sql
CREATE TABLE bible_assets (
    asset_id      TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 规格第 10 章的 16 类。CHECK 约束住，新增类型必须同时改规格与迁移脚本。
    asset_type    TEXT NOT NULL CHECK (asset_type IN (
                      'character','character_relation','character_knowledge',
                      'location','faction','world_rule','item','term',
                      'timeline_event','foreshadow','narrative_line','redline',
                      'style_profile','author_preference','outline','reference')),
    name          TEXT NOT NULL,
    summary       TEXT,
    -- 类型专属字段的 JSON 载荷，由 Pydantic 按 asset_type 校验。
    payload       TEXT NOT NULL DEFAULT '{}',
    -- 规格 10.1 三层分层。
    status        TEXT NOT NULL DEFAULT 'candidate'
                  CHECK (status IN ('canon','plan','candidate')),
    -- Candidate 提案的来源：哪个 Agent 生成的、基于哪次运行。
    proposed_by_agent TEXT REFERENCES agents(agent_id),
    proposed_in_run   TEXT,
    -- 首次成为 Canon 的章节，用于「这个设定从第几章起有效」。
    canon_since_chapter INTEGER,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 变更历史（规格 26.3 GET /api/bible/{asset_type}/{asset_id}/history）。
CREATE TABLE bible_asset_history (
    history_id    TEXT PRIMARY KEY,
    asset_id      TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    change_type   TEXT NOT NULL CHECK (change_type IN ('create','update','status_change','delete')),
    old_payload   TEXT,
    new_payload   TEXT,
    old_status    TEXT,
    new_status    TEXT,
    -- 谁改的，以及为什么。用户手改与 State Manager 提交都要留痕。
    changed_by    TEXT NOT NULL CHECK (changed_by IN ('user','state_manager','import')),
    reason        TEXT,
    chapter_id    TEXT REFERENCES chapters(chapter_id) ON DELETE SET NULL,
    changed_at    TEXT NOT NULL
);

-- 资产标签。用于 Lorebook 标签命中与 Context Builder 检索（规格 11.2）。
CREATE TABLE asset_tags (
    asset_id  TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    tag       TEXT NOT NULL,
    PRIMARY KEY (asset_id, tag)
);

CREATE INDEX idx_bible_project_type_status ON bible_assets(project_id, asset_type, status);
CREATE INDEX idx_bible_name ON bible_assets(project_id, name);
CREATE INDEX idx_asset_tags_tag ON asset_tags(tag);
CREATE INDEX idx_bible_history_asset ON bible_asset_history(asset_id, changed_at DESC);
```

### 3.4 Lorebook（规格 11.1）

Lorebook 与 `bible_assets` 分开：它是**注入规则**，不是设定本身。
一条 Lorebook 可以引用某个资产，也可以是独立的注入片段。

```sql
CREATE TABLE lorebook_entries (
    entry_id     TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    title        TEXT NOT NULL,
    content      TEXT NOT NULL,
    weight       INTEGER NOT NULL DEFAULT 100,
    -- 规格 11.1：全局 / 卷 / 章节范围。
    scope        TEXT NOT NULL DEFAULT 'global'
                 CHECK (scope IN ('global','volume','chapter')),
    scope_ref_id TEXT,
    always_on    INTEGER NOT NULL DEFAULT 0 CHECK (always_on IN (0,1)),
    max_tokens   INTEGER,
    enabled      INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    -- 可选：这条 Lorebook 由哪个资产派生。
    source_asset_id TEXT REFERENCES bible_assets(asset_id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE lorebook_tags (
    entry_id TEXT NOT NULL REFERENCES lorebook_entries(entry_id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (entry_id, tag)
);

CREATE INDEX idx_lorebook_project_enabled ON lorebook_entries(project_id, enabled, always_on);
CREATE INDEX idx_lorebook_weight ON lorebook_entries(project_id, weight DESC);
CREATE INDEX idx_lorebook_tags_tag ON lorebook_tags(tag);
```

### 3.5 叙事线与三级大纲（规格第 12、13 章）

叙事线字段多且查询频繁（停滞告警要扫全表），单独建表而不塞进 `bible_assets`。

```sql
CREATE TABLE narrative_lines (
    line_id              TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    line_type            TEXT NOT NULL CHECK (line_type IN (
                             'main','sub','open','hidden','character',
                             'romance','faction','foreshadow','payoff')),
    title                TEXT NOT NULL,
    description          TEXT,
    status               TEXT NOT NULL DEFAULT 'not_started'
                         CHECK (status IN ('not_started','active','paused','resolved','abandoned')),
    current_stage        TEXT,
    target_stage         TEXT,
    last_active_chapter  INTEGER,
    -- 规格 12.3：超过这个章数未推进就告警。
    stall_threshold      INTEGER NOT NULL DEFAULT 10,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

-- 叙事线与角色 / 伏笔的关联。用连接表而非 JSON 数组，便于反向查询
-- 「这个角色牵涉哪几条线」。
CREATE TABLE narrative_line_links (
    line_id    TEXT NOT NULL REFERENCES narrative_lines(line_id) ON DELETE CASCADE,
    asset_id   TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    link_type  TEXT NOT NULL CHECK (link_type IN ('character','foreshadow')),
    PRIMARY KEY (line_id, asset_id)
);

CREATE TABLE outlines (
    outline_id      TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    -- 规格第 13 章：卷纲 / 近纲 / 单章纲。
    level           TEXT NOT NULL CHECK (level IN ('volume','near_term','chapter')),
    volume_id       TEXT REFERENCES volumes(volume_id) ON DELETE CASCADE,
    chapter_id      TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 近纲覆盖的章节区间。
    covers_from     INTEGER,
    covers_to       INTEGER,
    content         TEXT NOT NULL,
    payload         TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'plan'
                    CHECK (status IN ('canon','plan','candidate')),
    -- 大纲导演 Agent 每章提交后滚动更新近纲，记录版本便于对比。
    revision        INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX idx_narrative_lines_project ON narrative_lines(project_id, status);
CREATE INDEX idx_narrative_lines_stall ON narrative_lines(project_id, status, last_active_chapter);
CREATE INDEX idx_outlines_project_level ON outlines(project_id, level, revision DESC);
```

### 3.6 事实级校验：TruthEvent 与 FactAssertion（规格第 14 章）

这是长篇不崩的关键，字段完全按规格 14.1、14.2 落地。

```sql
CREATE TABLE truth_events (
    event_id          TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id        TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    scene_index       INTEGER,
    event_type        TEXT NOT NULL CHECK (event_type IN (
                          'state_change','relation_change','item_gained','item_lost',
                          'info_learned','death','location_move','power_up','oath','betrayal')),
    subject_id        TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    object_id         TEXT REFERENCES bible_assets(asset_id) ON DELETE SET NULL,
    predicate         TEXT NOT NULL,
    value_before      TEXT,
    value_after       TEXT,
    timeline_position INTEGER,
    confidence        REAL NOT NULL DEFAULT 1.0,
    -- 正文中的字符区间，用于点回原文。
    source_span_start INTEGER,
    source_span_end   INTEGER,
    status            TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('canon','candidate')),
    created_at        TEXT NOT NULL
);

-- 因果链。规格 14.1 的 caused_by 是 event_id 数组，用连接表实现，
-- 便于双向追溯「这个事件导致了什么」。
CREATE TABLE truth_event_causes (
    event_id        TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    caused_by_id    TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (event_id, caused_by_id)
);

CREATE TABLE fact_assertions (
    assertion_id        TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    entity_id           TEXT NOT NULL REFERENCES bible_assets(asset_id) ON DELETE CASCADE,
    -- 如 所在位置 / 是否存活 / 修为等级 / 是否知道真实血脉。
    attribute           TEXT NOT NULL,
    value               TEXT NOT NULL,
    valid_from_chapter  INTEGER NOT NULL,
    -- NULL 表示仍然有效。这是时间旅行查询的关键：
    -- 「第 N 章时这个角色在哪」= valid_from <= N AND (valid_to IS NULL OR valid_to > N)。
    valid_to_chapter    INTEGER,
    status              TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('canon','candidate')),
    created_at          TEXT NOT NULL
);

CREATE TABLE fact_assertion_sources (
    assertion_id  TEXT NOT NULL REFERENCES fact_assertions(assertion_id) ON DELETE CASCADE,
    event_id      TEXT NOT NULL REFERENCES truth_events(event_id) ON DELETE CASCADE,
    PRIMARY KEY (assertion_id, event_id)
);

-- 冲突记录。规格 14.4：用户可手动标记为「有意为之」，记录例外原因后不再告警。
CREATE TABLE fact_conflicts (
    conflict_id       TEXT PRIMARY KEY,
    project_id        TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id        TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    -- 规格 14.3 的 9 类可检测问题。
    conflict_type     TEXT NOT NULL CHECK (conflict_type IN (
                          'dead_revived','item_lost_but_used','character_in_two_places',
                          'knows_forbidden_info','power_regression','relation_without_cause',
                          'oath_or_redline_violated','timeline_contradiction',
                          'foreshadow_already_paid')),
    severity          TEXT NOT NULL CHECK (severity IN ('blocker','major','minor')),
    description       TEXT NOT NULL,
    new_event_id      TEXT REFERENCES truth_events(event_id) ON DELETE CASCADE,
    existing_assertion_id TEXT REFERENCES fact_assertions(assertion_id) ON DELETE CASCADE,
    resolution        TEXT NOT NULL DEFAULT 'open'
                      CHECK (resolution IN ('open','intentional','fixed','ignored')),
    resolution_reason TEXT,
    resolved_at       TEXT,
    created_at        TEXT NOT NULL
);

CREATE INDEX idx_truth_events_chapter ON truth_events(chapter_id, scene_index);
CREATE INDEX idx_truth_events_subject ON truth_events(project_id, subject_id, status);
-- 事实查询的主索引：按实体 + 属性 + 有效区间。
CREATE INDEX idx_fact_assertions_lookup
    ON fact_assertions(project_id, entity_id, attribute, valid_from_chapter);
CREATE INDEX idx_fact_assertions_active
    ON fact_assertions(project_id, entity_id, valid_to_chapter);
CREATE INDEX idx_fact_conflicts_open ON fact_conflicts(project_id, resolution, severity);
```

### 3.7 工作流、检查点、任务（规格 9.2、9.6、26.5）

```sql
CREATE TABLE jobs (
    job_id          TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    chapter_id      TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    job_type        TEXT NOT NULL CHECK (job_type IN (
                        'chapter_generate','chapter_review','chapter_revise',
                        'selection_polish','selection_rewrite','selection_expand',
                        'chat_message','memory_extract','import')),
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
                        'pending','running','paused','awaiting_user',
                        'completed','failed','cancelled')),
    current_node    TEXT,
    -- LangGraph 的 thread_id。一个 job 对应一个 thread。
    thread_id       TEXT NOT NULL UNIQUE,
    progress_note   TEXT,
    error_type      TEXT,
    error_detail    TEXT,
    -- 预算控制（规格 8.3 循环终止条件）。
    tokens_used     INTEGER NOT NULL DEFAULT 0,
    cost_used       REAL NOT NULL DEFAULT 0,
    revision_round  INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT
);

-- 自定义 Checkpointer 的落地表（规格 9.6）。
-- 不用 langgraph-checkpoint-sqlite 的默认表结构：检查点必须和章节、任务、
-- 运行日志在同一个 SQLite 文件、同一套事务里。
CREATE TABLE workflow_checkpoints (
    thread_id       TEXT NOT NULL,
    checkpoint_ns   TEXT NOT NULL DEFAULT '',
    checkpoint_id   TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    -- LangGraph 的 Checkpoint / CheckpointMetadata 经 serde 序列化后的字节。
    -- 用 BLOB 而非 TEXT：JsonPlusSerializer 的 dumps_typed 返回 (type, bytes)，
    -- 其中 msgpack 分支是二进制。
    checkpoint_type TEXT NOT NULL,
    checkpoint_blob BLOB NOT NULL,
    metadata_type   TEXT NOT NULL,
    metadata_blob   BLOB NOT NULL,
    -- 业务关联：这是把检查点和章节绑在一起的关键，也是规格 9.6 的理由所在。
    job_id          TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

-- put_writes 的落地表。task_id + idx 唯一，idx 允许负数
-- （规格外的 LangGraph 细节：WRITES_IDX_MAP 用 -1..-4 表示 ERROR/SCHEDULED/
-- INTERRUPT/RESUME 这些特殊写入）。
CREATE TABLE workflow_checkpoint_writes (
    thread_id      TEXT NOT NULL,
    checkpoint_ns  TEXT NOT NULL DEFAULT '',
    checkpoint_id  TEXT NOT NULL,
    task_id        TEXT NOT NULL,
    idx            INTEGER NOT NULL,
    channel        TEXT NOT NULL,
    value_type     TEXT NOT NULL,
    value_blob     BLOB,
    task_path      TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE INDEX idx_jobs_unfinished ON jobs(status, updated_at DESC);
CREATE INDEX idx_jobs_project ON jobs(project_id, created_at DESC);
CREATE INDEX idx_checkpoints_thread ON workflow_checkpoints(thread_id, checkpoint_ns, checkpoint_id DESC);
CREATE INDEX idx_checkpoints_job ON workflow_checkpoints(job_id);
```

### 3.8 Agent 运行记录、Findings、Patch（规格 3.6、17 章）

```sql
CREATE TABLE agent_runs (
    run_id            TEXT PRIMARY KEY,
    job_id            TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    agent_id          TEXT NOT NULL REFERENCES agents(agent_id),
    node_name         TEXT,
    -- 规格 17.1 统一信封 + 3.6 运行记录字段。
    contract_version  TEXT NOT NULL,
    schema_version    TEXT NOT NULL,
    prompt_version    TEXT NOT NULL,
    provider          TEXT NOT NULL,
    model_name        TEXT NOT NULL,
    model_config_id   TEXT REFERENCES model_configs(model_config_id) ON DELETE SET NULL,
    capability_slot   TEXT NOT NULL,
    -- 规格 19.3：不记录完整 prompt，只记录 hash。
    input_packet_hash TEXT,
    output_payload    TEXT,
    evidence          TEXT,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    cost              REAL NOT NULL DEFAULT 0,
    latency_ms        INTEGER,
    status            TEXT NOT NULL CHECK (status IN ('ok','schema_error','model_error','blocked')),
    error_type        TEXT,
    error_detail      TEXT,
    retry_count       INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

-- ContextPacket（规格 11.3）。存下来用于溯源与复现。
CREATE TABLE context_packets (
    packet_id        TEXT PRIMARY KEY,
    job_id           TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id       TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    total_tokens     INTEGER NOT NULL,
    budget_limit     INTEGER NOT NULL,
    -- 被裁剪的来源与完整来源清单，UI 必须可见（规格 11.4）。
    truncated_sources TEXT NOT NULL DEFAULT '[]',
    source_manifest  TEXT NOT NULL DEFAULT '[]',
    -- 用于缓存与复现（规格 11.3）。
    content_hash     TEXT NOT NULL,
    builder_version  TEXT NOT NULL,
    built_at         TEXT NOT NULL
);

CREATE TABLE context_packet_sections (
    packet_id    TEXT NOT NULL REFERENCES context_packets(packet_id) ON DELETE CASCADE,
    section_idx  INTEGER NOT NULL,
    -- 对应规格 11.2 固定检索顺序的 10 类来源。
    source_type  TEXT NOT NULL,
    source_id    TEXT,
    content      TEXT NOT NULL,
    token_count  INTEGER NOT NULL,
    PRIMARY KEY (packet_id, section_idx)
);

CREATE TABLE findings (
    finding_id     TEXT PRIMARY KEY,
    job_id         TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id     TEXT REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    source_agent   TEXT NOT NULL REFERENCES agents(agent_id),
    -- 规格 17.2。
    category       TEXT NOT NULL CHECK (category IN (
                       'logic','character','pacing','style','fact','redline','ai_style','naming')),
    severity       TEXT NOT NULL CHECK (severity IN ('blocker','major','minor')),
    span_start     INTEGER,
    span_end       INTEGER,
    description    TEXT NOT NULL,
    evidence       TEXT,
    suggestion     TEXT,
    auto_fixable   INTEGER NOT NULL DEFAULT 0 CHECK (auto_fixable IN (0,1)),
    -- 修订循环里这条是否已被处理。
    resolved       INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0,1)),
    revision_round INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

-- MemoryPatch（规格 17.3）与 RevisionPatch（规格 17.4）。
-- 两者结构差异大，分表存。
CREATE TABLE memory_patches (
    patch_id              TEXT PRIMARY KEY,
    job_id                TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id            TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    adds                  TEXT NOT NULL DEFAULT '[]',
    updates               TEXT NOT NULL DEFAULT '[]',
    removes               TEXT NOT NULL DEFAULT '[]',
    conflicts             TEXT NOT NULL DEFAULT '[]',
    requires_user_confirm INTEGER NOT NULL DEFAULT 1 CHECK (requires_user_confirm IN (0,1)),
    applied               INTEGER NOT NULL DEFAULT 0 CHECK (applied IN (0,1)),
    created_at            TEXT NOT NULL
);

CREATE TABLE revision_patches (
    patch_id            TEXT PRIMARY KEY,
    job_id              TEXT REFERENCES jobs(job_id) ON DELETE CASCADE,
    chapter_id          TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    based_on_findings   TEXT NOT NULL DEFAULT '[]',
    edits               TEXT NOT NULL DEFAULT '[]',
    unresolved_findings TEXT NOT NULL DEFAULT '[]',
    -- 规格 17.4：必须以 diff 形式呈现，用户逐条或整体确认。
    user_decision       TEXT NOT NULL DEFAULT 'pending'
                        CHECK (user_decision IN ('pending','accepted','rejected','partial')),
    accepted_edit_ids   TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL,
    decided_at          TEXT
);

CREATE INDEX idx_agent_runs_job ON agent_runs(job_id, created_at);
CREATE INDEX idx_agent_runs_agent ON agent_runs(agent_id, created_at DESC);
CREATE INDEX idx_findings_job_severity ON findings(job_id, severity, resolved);
CREATE INDEX idx_context_packets_hash ON context_packets(content_hash);
```

### 3.9 提交后闭环与派生索引（规格第 16 章）

```sql
-- 规格 16 章 10 项后处理。每项独立容错，失败进重试队列，
-- UI 后台任务面板可见、可手动重跑。
CREATE TABLE postcommit_tasks (
    task_id       TEXT PRIMARY KEY,
    chapter_id    TEXT NOT NULL REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    task_type     TEXT NOT NULL CHECK (task_type IN (
                      'summary','memory_patch','foreshadow_status','narrative_line_status',
                      'truth_events','pacing_data','vector_outbox','health_report',
                      'near_term_outline','author_preference')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','running','completed','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 向量索引的待办队列（规格 16 章第 7 项）。
-- Chroma 是可删除、可重建的派生索引，删掉目录后靠这张表 + 正文重建。
CREATE TABLE vector_outbox (
    outbox_id     TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    source_type   TEXT NOT NULL CHECK (source_type IN ('chapter','bible_asset','lorebook','summary')),
    source_id     TEXT NOT NULL,
    operation     TEXT NOT NULL CHECK (operation IN ('upsert','delete')),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','processing','done','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

-- 节奏与情绪曲线（规格 16 章第 6 项、第 20 章第 2 项）。
CREATE TABLE chapter_metrics (
    chapter_id       TEXT PRIMARY KEY REFERENCES chapters(chapter_id) ON DELETE CASCADE,
    word_count       INTEGER NOT NULL,
    scene_count      INTEGER,
    has_hook         INTEGER CHECK (has_hook IN (0,1)),
    -- 规则层与统计层的 AI 味指标（规格 15.1），全部由代码算，不经模型。
    sentence_len_variance  REAL,
    paragraph_len_variance REAL,
    idiom_density          REAL,
    repeated_pattern_count INTEGER,
    vocabulary_richness    REAL,
    style_deviation        REAL,
    payload          TEXT NOT NULL DEFAULT '{}',
    computed_at      TEXT NOT NULL
);

-- 迁移版本记录。Phase 1 的迁移机制靠它判断当前 schema 版本。
CREATE TABLE schema_migrations (
    version      INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    applied_at   TEXT NOT NULL,
    checksum     TEXT NOT NULL
);

CREATE INDEX idx_postcommit_pending ON postcommit_tasks(status, created_at);
CREATE INDEX idx_vector_outbox_pending ON vector_outbox(status, created_at);
```

### 3.10 外键与级联策略总结

| 关系 | 策略 | 理由 |
| --- | --- | --- |
| 项目 → 卷 / 章节 / 资产 / 叙事线 | `ON DELETE CASCADE` | 删项目就是删全部内容 |
| 卷 → 章节 | `ON DELETE CASCADE` | 卷不存在时章节无归属 |
| 章节 → 版本 / 事件 / Findings | `ON DELETE CASCADE` | 派生数据随章节走 |
| Provider → 模型配置 | `ON DELETE CASCADE` | 模型配置依附于 Provider |
| 模型配置 → 能力槽位绑定 | `ON DELETE SET NULL` | 删模型不能连带删掉槽位定义，
应变成未绑定状态并阻断相关功能（规格 3.2） |
| 模型配置 → agent_runs | `ON DELETE SET NULL` | 历史运行记录必须保留，
即使模型配置已删 |
| Agent → agent_runs | 无级联删除 | `agents` 是预置注册表，不删 |

**关键点**：`agent_runs`、`bible_asset_history`、`chapter_versions` 是审计数据，
任何情况下不因上游配置变更而丢失。删除项目时才连带清理。

---

## 4. Canon / Plan / Candidate 的 status 字段落地方式

规格 10.1 定义三层。落地要点不是「加一个 status 列」，而是**谁能改它、改的时候
发生什么**。

### 4.1 存储形态

带 `status` 列的表：`bible_assets`、`outlines`、`truth_events`、`fact_assertions`。
取值 `canon` / `plan` / `candidate`，由 `CHECK` 约束（`truth_events` 与
`fact_assertions` 只有 `canon` / `candidate`，它们不存在「计划中的事实」）。

### 4.2 状态迁移规则

```text
candidate ──用户确认──> canon        仅 State Manager 可执行
candidate ──用户确认──> plan         提案被接受为计划而非事实
plan      ──用户确认──> canon        计划落实为事实
plan      ──用户推翻──> candidate    退回待议
canon     ──────────>  不可自动降级
```

**`canon` 只能由 State Manager 写入，且必须有用户确认记录**（规格最高原则 11、12、13）。
代码层面的保证：

1. `bible_assets` 等表的写入函数只在 `backend/database/state_manager.py` 中定义。
   其他模块导入的是只读的 Repository 类，没有写方法。
2. Agent 的输出经 Schema 校验后，一律以 `status='candidate'` 落库，
   `proposed_by_agent` 与 `proposed_in_run` 必填——任何 Canon 记录都能追溯到
   「哪个 Agent 在哪次运行中提议、用户在何时确认」。
3. `canon` 状态的写入必须在事务内同时写 `bible_asset_history`，
   `changed_by='state_manager'`。缺历史记录的 Canon 变更视为 bug。

### 4.3 对生成的影响（规格 10.1 表格第 4 列）

Context Builder 按 status 分级注入：

| status | 是否注入 | 优先级 |
| --- | --- | --- |
| `canon` | 是 | 最高，与红线同级不可裁剪的部分见规格 11.2 第 1、2 项 |
| `plan` | 是 | 次于 canon，prompt 中明确标注「计划中，可被推翻」 |
| `candidate` | **否** | 除非用户在本次任务中显式引用 |

`candidate` 不进上下文是硬规则。规格最高原则 17 要求「对话、头脑风暴、圆桌讨论、
自然语言设定输入都不能自动污染小说记忆」——如果 candidate 会被自动注入，
一次随口的头脑风暴就会影响后续所有生成。

### 4.4 与 TruthEvent 的关系

`truth_events` 与 `fact_assertions` 的 `status` 语义略有不同：
连续性 Agent 从草稿提取的事件先落 `candidate`，用户在 Canon 变更确认界面
（规格 18.4）逐项勾选后才转 `canon`。未确认的事件不参与后续的冲突检测——
否则草稿里的错误事实会污染事实网关。

---

## 5. 能力槽位与模型解析的数据模型

### 5.1 四级解析（规格 3.2）

```text
resolve_model(agent_id, job_id=None) -> ModelConfig | raise ModelNotBoundError

第 1 级  agent_run_overrides   本次任务临时指定       WHERE job_id=? AND agent_id=?
第 2 级  agent_model_bindings  Agent 独立绑定         WHERE agent_id=?
第 3 级  capability_bindings   Agent 所属槽位绑定     经 agents.capability_slot
第 4 级  ——                    抛 ModelNotBoundError，阻断运行并提示用户配置
```

第 4 级**必须抛异常，不得回退**。规格 3.2 的禁止清单里明确列了
「自动使用内置默认模型」「静默切换模型」「Agent 找不到模型时继续运行」。

### 5.2 Pydantic 模型草案

```python
class CapabilitySlot(str, Enum):
    """规格 3.1 的 9 个槽位。新增槽位必须同时改规格表格与数据库 CHECK 约束。"""
    CONVERSATION_REASONING = "conversation_reasoning"
    SETTING_STRUCTURING = "setting_structuring"
    CREATIVE_LONGFORM = "creative_longform"
    PLANNING_REASONING = "planning_reasoning"
    REVIEW_REASONING = "review_reasoning"
    EXTRACTION_STRUCTURED = "extraction_structured"
    CONTINUITY_CHECK = "continuity_check"
    AI_STYLE_DETECTION = "ai_style_detection"   # 可留空，降级见规格 15.2
    EMBEDDING = "embedding"                     # 可留空

#: 未绑定即阻断的必需槽位。ai_style_detection 与 embedding 不在此列：
#: 规格 15.2 规定前者未绑定时降级到规则层+统计层并在 UI 提示；
#: 后者未绑定时语义检索不可用，但标签检索仍然工作（规格 11.2）。
REQUIRED_SLOTS: frozenset[CapabilitySlot] = frozenset({
    CapabilitySlot.CONVERSATION_REASONING,
    CapabilitySlot.SETTING_STRUCTURING,
    CapabilitySlot.CREATIVE_LONGFORM,
    CapabilitySlot.PLANNING_REASONING,
    CapabilitySlot.REVIEW_REASONING,
    CapabilitySlot.EXTRACTION_STRUCTURED,
    CapabilitySlot.CONTINUITY_CHECK,
})


class ModelConfig(BaseModel):
    model_config_id: str
    provider_id: str
    provider_type: ProviderType
    base_url: str
    model_name: str
    context_window: int
    max_output_tokens: int | None = None
    supports_structured: bool = False
    supports_streaming: bool = False
    supports_embedding: bool = False
    embedding_dimensions: int | None = None
    price_input_per_1m: float | None = None
    price_output_per_1m: float | None = None


class ModelResolution(BaseModel):
    """解析结果。resolved_by 用于日志与 UI 展示「这个模型是哪一级定的」。"""
    agent_id: str
    model_config: ModelConfig
    capability_slot: CapabilitySlot
    resolved_by: Literal["run_override", "agent_binding", "capability_slot"]
    #: 规格 3.4 的兼容性警告，不阻断但必须在 UI 显示。
    warnings: list[str] = Field(default_factory=list)


class ReadinessReport(BaseModel):
    """GET /api/readiness 的响应（规格 26.1）。

    UI 用它决定哪些按钮置灰（规格 18.5：未绑定必需槽位时相关功能按钮置灰，
    不得静默失败或回退到任何内置模型）。
    """
    unbound_required_slots: list[CapabilitySlot]
    unbound_optional_slots: list[CapabilitySlot]
    blocked_features: list[str]
    degraded_features: list[str]
    provider_issues: list[str]
```

### 5.3 兼容性校验（规格 3.4）

解析成功后立即校验，产出 `warnings` 或抛异常：

| 检查 | 不满足时 |
| --- | --- |
| Agent 需结构化输出，模型 `supports_structured=0` | 加 warning，UI 必须警告 |
| Agent 需流式，模型 `supports_streaming=0` | 加 warning，禁用流式显示但仍可运行 |
| `context_window` 小于 ContextPacket 的 `budget_limit` | Context Builder 压缩上下文；压不下去则抛异常阻断 |
| embedding 模型 `embedding_dimensions` 变化 | 标记向量索引需重建，写 `vector_outbox` 全量重建任务 |
| Provider 连接测试从未成功或最近一次失败 | 任务开始前提示，不得运行到一半才失败 |

最后一条的落地：启动章节生成前，对本次将用到的所有 Provider 查
`model_test_results` 最近一条记录；若无成功记录，先跑一次连接测试
（规格 25.1.1 第 4 条：真发 `POST /v1/messages` 并断言返回体有 `content`）。

---

## 6. ContextPacket 与 Agent 输出信封的 Pydantic 定义草案

Phase 1 落地到 `backend/schemas/`。这里是契约草案，字段与规格 11.3、17.1 一一对应。

### 6.1 ContextPacket（规格 11.3）

```python
class ContextSourceType(str, Enum):
    """规格 11.2 的固定注入顺序。枚举顺序即注入优先级，
    裁剪时从后往前，前两项不可裁剪。"""
    REDLINE = "redline"                     # 1 永远注入，不可裁剪
    CHAPTER_GOAL = "chapter_goal"           # 2 永远注入，不可裁剪
    LOREBOOK_TAGGED = "lorebook_tagged"     # 3 标签命中，按 weight 降序
    LOREBOOK_ALWAYS_ON = "lorebook_always_on"   # 4 按 weight 降序
    CHARACTER_CANON = "character_canon"     # 5 含知识状态
    WORLD_RULE = "world_rule"               # 6
    FORESHADOW_DUE = "foreshadow_due"       # 7 到期或临近到期
    NARRATIVE_LINE = "narrative_line"       # 8
    ROLLING_SUMMARY = "rolling_summary"     # 9 摘要 + 最近 N 章原文尾部
    SEMANTIC_SEARCH = "semantic_search"     # 10 可选，仅预算有余时

#: 不可裁剪的来源。规格 11.4：超预算时按顺序从后往前裁剪，第 1、2 项不可裁剪。
UNTRIMMABLE: frozenset[ContextSourceType] = frozenset({
    ContextSourceType.REDLINE,
    ContextSourceType.CHAPTER_GOAL,
})


class ContextSection(BaseModel):
    source_type: ContextSourceType
    source_id: str | None = None
    content: str
    token_count: int


class TruncatedSource(BaseModel):
    """被裁剪的来源。规格 11.4 要求记录并在 UI 可见。"""
    source_type: ContextSourceType
    source_id: str | None = None
    reason: Literal["budget_exceeded", "max_tokens_per_entry", "disabled"]
    dropped_tokens: int


class ContextPacket(BaseModel):
    packet_id: str
    chapter_id: str | None = None
    sections: list[ContextSection]
    total_tokens: int
    budget_limit: int
    truncated_sources: list[TruncatedSource] = Field(default_factory=list)
    #: 完整来源清单，用于溯源。即使被裁剪也出现在这里。
    source_manifest: list[dict[str, Any]] = Field(default_factory=list)
    #: 用于缓存与复现。对 sections 的 (source_type, source_id, content) 求 SHA256。
    content_hash: str
    built_at: datetime
    builder_version: str

    @model_validator(mode="after")
    def check_untrimmable_present(self) -> "ContextPacket":
        """红线与章节目标被裁剪就是 bug，直接拒绝构造。"""
        trimmed = {t.source_type for t in self.truncated_sources}
        violated = trimmed & UNTRIMMABLE
        if violated:
            raise ValueError(
                f"来源 {sorted(v.value for v in violated)} 不可裁剪，"
                "违反规格 11.4。这是 Context Builder 的实现错误。"
            )
        return self
```

### 6.2 Agent 输出信封（规格 17.1）

```python
class AgentRunStatus(str, Enum):
    OK = "ok"
    SCHEMA_ERROR = "schema_error"
    MODEL_ERROR = "model_error"
    BLOCKED = "blocked"


class Evidence(BaseModel):
    """支撑结论的来源引用。Agent 不能凭空断言，必须指出依据。"""
    source_type: str
    source_id: str | None = None
    excerpt: str | None = None
    chapter_number: int | None = None


#: 各 Agent 自己的载荷类型。ChapterBlueprint、PacingPlan、MemoryPatch 等
#: 都是 BaseModel 子类，由 Phase 5 起逐个定义。
PayloadT = TypeVar("PayloadT", bound=BaseModel)


class AgentEnvelope(BaseModel, Generic[PayloadT]):
    """所有 Agent 输出的统一信封。字段与规格 17.1 完全对应。

    泛型参数让每个 Agent 的 output 有精确类型，
    避免退化成 dict[str, Any] 后失去校验意义。
    """
    agent_id: str
    contract_version: str
    schema_version: str
    prompt_version: str
    #: 实际使用的模型。与 ModelResolution 的结果一致，用于事后审计
    #: 「这段内容是哪个模型写的」。
    model_id: str
    run_id: str
    input_packet_hash: str
    output: PayloadT | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    status: AgentRunStatus
    error_detail: str | None = None
    created_at: datetime

    @model_validator(mode="after")
    def output_required_when_ok(self) -> "AgentEnvelope":
        """status=ok 就必须有 output。

        规格 17.5 禁止伪造数据：校验失败要标记 schema_error 并中止节点，
        不允许返回 status=ok 却带空 output 蒙过去。
        """
        if self.status is AgentRunStatus.OK and self.output is None:
            raise ValueError("status 为 ok 时 output 不得为空。")
        if self.status is not AgentRunStatus.OK and self.error_detail is None:
            raise ValueError("非 ok 状态必须填写 error_detail，不允许静默失败。")
        return self
```

### 6.3 Finding（规格 17.2）

```python
class FindingCategory(str, Enum):
    LOGIC = "logic"; CHARACTER = "character"; PACING = "pacing"
    STYLE = "style"; FACT = "fact"; REDLINE = "redline"
    AI_STYLE = "ai_style"; NAMING = "naming"


class Severity(str, Enum):
    BLOCKER = "blocker"; MAJOR = "major"; MINOR = "minor"


class TextSpan(BaseModel):
    """正文字符区间。左闭右开。"""
    start: int
    end: int

    @model_validator(mode="after")
    def check_order(self) -> "TextSpan":
        if self.end <= self.start:
            raise ValueError(f"区间非法：start={self.start} end={self.end}")
        return self


class Finding(BaseModel):
    finding_id: str
    source_agent: str
    category: FindingCategory
    severity: Severity
    span: TextSpan | None = None
    description: str
    evidence: list[Evidence] = Field(default_factory=list)
    suggestion: str | None = None
    auto_fixable: bool = False
```

**明确不做的事**：规格 17.2 末句「不使用无法校准的百分制总分作为唯一门禁。
门禁只看 blocker 数量与用户确认」。因此 Finding 没有 `score` 字段，
质量网关的判定函数只数 `severity == blocker` 的条数。

### 6.4 RevisionPatch（规格 17.4）

```python
class RevisionEdit(BaseModel):
    edit_id: str
    span: TextSpan
    original_text: str
    new_text: str
    reason: str


class RevisionPatch(BaseModel):
    patch_id: str
    based_on_findings: list[str]
    edits: list[RevisionEdit]
    unresolved_findings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_spans_disjoint(self) -> "RevisionPatch":
        """编辑区间不得重叠。

        重叠会让 diff 应用顺序影响结果，用户逐条勾选时行为不可预测。
        修订 Agent 若产出重叠区间，按 17.5 走重试。
        """
        ordered = sorted(self.edits, key=lambda e: e.span.start)
        for prev, curr in zip(ordered, ordered[1:]):
            if curr.span.start < prev.span.end:
                raise ValueError(
                    f"编辑区间重叠：[{prev.span.start},{prev.span.end}) 与 "
                    f"[{curr.span.start},{curr.span.end})。"
                )
        return self
```

---

## 7. LangGraph 快速模式状态图节点与边的清单

对应规格 8.1 的 17 步。**节点是执行单元，网关判定是普通函数不是 Agent**
（规格 9.5、7.5）。

### 7.1 状态定义

```python
class ChapterWorkflowState(BaseModel):
    """章节生成状态。用 Pydantic 模型，不用裸 dict（规格 9.5）。"""
    # --- 输入，全程不变 ---
    job_id: str
    project_id: str
    chapter_id: str
    chapter_goal: str
    generation_mode: Literal["fast", "refined"] = "fast"
    candidate_count: int = 1

    # --- 各节点产出 ---
    context_packet: ContextPacket | None = None
    outline_patch: OutlinePatch | None = None
    blueprint: ChapterBlueprint | None = None
    pacing_plan: PacingPlan | None = None
    foreshadow_plan: ForeshadowPlan | None = None
    character_constraints: list[CharacterConstraint] = Field(default_factory=list)
    world_constraints: list[WorldConstraint] = Field(default_factory=list)
    draft_candidates: list[ChapterDraft] = Field(default_factory=list)
    selected_draft_index: int = 0

    # --- 审校与修订 ---
    findings: list[Finding] = Field(default_factory=list)
    revision_patch: RevisionPatch | None = None
    revision_round: int = 0

    # --- 预算与终止（规格 8.3） ---
    tokens_used: int = 0
    cost_used: float = 0.0
    blocker_count_history: list[int] = Field(default_factory=list)
    termination_reason: str | None = None

    # --- 人审网关 ---
    user_decision: Literal["pending", "approved", "rejected", "revise"] = "pending"
```

### 7.2 节点清单

| # | 节点名 | 类型 | 对应规格 8.1 步骤 | Agent / 实现 |
| --- | --- | --- | --- | --- |
| 1 | `confirm_intent` | 网关（函数） | 1 意图确认 | 无，普通代码 |
| 2 | `build_context` | 确定性 | 2 Context Builder | 无，普通代码 |
| 3 | `update_outline` | Agent | 3 更新近纲 | `outline_director` |
| 4 | `plan_chapter` | Crew | 4 ChapterBlueprint | Planning Crew |
| 5 | `plan_pacing` | Agent | 5 PacingPlan | `pacing_controller` |
| 6 | `plan_foreshadow` | Agent | 6 ForeshadowPlan | `foreshadow_tracker` |
| 7 | `collect_constraints` | 并行 Agent | 7 人物 + 世界观约束 | `character_keeper`、`worldbuilding_keeper` |
| 8 | `quality_gate_blueprint` | 网关（函数） | 8 Blueprint 完整性 + 红线 | 无，普通代码 |
| 9 | `write_prose` | Agent（流式） | 9 生成 ChapterDraft | `prose_writer` |
| 10 | `check_continuity` | 并行 Agent | 10 连续性 | `continuity_checker` |
| 11 | `check_redline` | 并行 Agent | 10 红线 | `redline_checker` |
| 12 | `review_editorial` | Crew（并行） | 11 三视角审校 | Editorial Review Crew |
| 13 | `detect_ai_style` | Agent + 规则 | 12 AI 味检测 | `ai_style_detector` |
| 14 | `normalize_naming` | Agent | 12 附带 | `naming_normalizer` |
| 15 | `aggregate_findings` | 确定性 | 13 汇总，分 blocker / soft | 无，普通代码 |
| 16 | `quality_gate_findings` | 网关（函数） | 14 判定是否需修订 | 无，普通代码 |
| 17 | `revise_draft` | Agent | 14 RevisionPatch | `reviser` |
| 18 | `human_review_gate` | `interrupt` | 15 人审网关 | 无，等待用户 |
| 19 | `fact_gate` | 网关（函数） | 提交前事实校验 | 无，普通代码 |
| 20 | `commit_chapter` | 确定性 | 16 State Manager 原子提交 | State Manager |
| 21 | `schedule_postcommit` | 确定性 | 17 写入闭环任务队列 | 无，普通代码 |

**精写模式**（规格 8.2，Phase 8 之后）在第 9 步替换为四个节点：
`write_skeleton` → `write_specialized`（对话/动作/心理/环境并行）→
`integrate_scenes` → `enforce_style`。契约不变，只换节点内部实现——
这是规格 8.2 能「后续阶段」加入的前提。

### 7.3 边清单

```python
graph = StateGraph(ChapterWorkflowState)

# --- 线性主干 ---
graph.add_edge(START, "confirm_intent")
graph.add_conditional_edges("confirm_intent", route_after_intent, {
    "proceed": "build_context",
    "ask_user": END,          # 意图不明确时反问用户（规格 9.1 意图网关）
})
graph.add_edge("build_context", "update_outline")
graph.add_edge("update_outline", "plan_chapter")

# --- 规划阶段的并行分支，汇聚到质量网关 ---
graph.add_edge("plan_chapter", "plan_pacing")
graph.add_edge("plan_chapter", "plan_foreshadow")
graph.add_edge("plan_chapter", "collect_constraints")
for node in ("plan_pacing", "plan_foreshadow", "collect_constraints"):
    graph.add_edge(node, "quality_gate_blueprint")

graph.add_conditional_edges("quality_gate_blueprint", route_after_blueprint, {
    "proceed": "write_prose",
    "replan": "plan_chapter",   # Blueprint 不完整，重新规划
    "abort": END,               # 违反红线且无法自动修正
})

# --- 审校阶段并行（规格 9.5 并行分支） ---
graph.add_edge("write_prose", "check_continuity")
graph.add_edge("write_prose", "check_redline")
graph.add_edge("write_prose", "review_editorial")
graph.add_edge("write_prose", "detect_ai_style")
graph.add_edge("write_prose", "normalize_naming")
for node in ("check_continuity", "check_redline", "review_editorial",
             "detect_ai_style", "normalize_naming"):
    graph.add_edge(node, "aggregate_findings")

graph.add_edge("aggregate_findings", "quality_gate_findings")

# --- 修订循环（规格 8.1 第 14 步，带 8.3 的终止条件） ---
graph.add_conditional_edges("quality_gate_findings", route_after_findings, {
    "revise": "revise_draft",
    "human_review": "human_review_gate",
})
graph.add_edge("revise_draft", "check_continuity")   # 回到第 10 步

# --- 人审网关与提交 ---
graph.add_conditional_edges("human_review_gate", route_after_human, {
    "approved": "fact_gate",
    "revise": "revise_draft",
    "rejected": END,            # 保留草稿与日志，不提交 Canon（规格第 6 章）
})
graph.add_conditional_edges("fact_gate", route_after_fact_gate, {
    "proceed": "commit_chapter",
    "blocked": "human_review_gate",   # 事实冲突阻断提交，退回用户处理
})
graph.add_edge("commit_chapter", "schedule_postcommit")
graph.add_edge("schedule_postcommit", END)
```

### 7.4 循环终止条件（规格 8.3）

`route_after_findings` 必须逐条检查，任一命中即离开循环：

```python
def route_after_findings(state: ChapterWorkflowState) -> str:
    """判定是否进入修订循环。普通函数，不是 Agent（规格 9.5）。"""
    blockers = [f for f in state.findings if f.severity is Severity.BLOCKER and not f.resolved]
    if not blockers:
        return "human_review"

    # 规格 8.3 条件 1：修订轮数达到上限。
    if state.revision_round >= project_settings.revision_max_rounds:
        state.termination_reason = (
            f"修订已达 {state.revision_round} 轮上限，仍有 {len(blockers)} 个阻断问题，"
            "交由你决定是否手动处理。"
        )
        return "human_review"

    # 规格 8.3 条件 2：连续两轮 blocker 数量没有下降。
    history = state.blocker_count_history
    if len(history) >= 2 and history[-1] >= history[-2]:
        state.termination_reason = (
            f"连续两轮阻断问题数量未下降（{history[-2]} → {history[-1]}），"
            "自动修订已无进展，交由你处理。"
        )
        return "human_review"

    # 规格 8.3 条件 4：单章总 token 消耗超预算。
    budget = project_settings.chapter_token_budget
    if budget and state.tokens_used >= budget:
        state.termination_reason = (
            f"本章 token 消耗已达预算上限 {budget}，停止自动修订。"
        )
        return "human_review"

    return "revise"
```

规格 8.3 条件 3（用户主动中止）不在这个函数里：它走 `POST /api/jobs/{job_id}/cancel`，
由 LangGraph 的取消机制中断执行，与路由判定无关。

---

## 8. 自定义 Checkpointer 的接口设计

规格 9.6 是硬性要求：不用 `langgraph-checkpoint-sqlite` 的默认表结构，
自己实现 Checkpointer 写本项目的 `workflow_checkpoints` 表。

### 8.1 要继承的基类（已核对 vendor 源码）

`BaseCheckpointSaver` 位于
`D:\Novel-OS-Desktop-vendor\langgraph\libs\checkpoint\langgraph\checkpoint\base\__init__.py:176`。
注意它在独立子包 `libs/checkpoint`，不在 `libs/langgraph` 内——
这也是 `requirements.txt` 必须显式声明 `langgraph-checkpoint==4.2.0` 的原因。

```python
from langgraph.checkpoint.base import BaseCheckpointSaver
```

### 8.2 必须实现的方法

基类里 `raise NotImplementedError` 的方法就是必须实现的。核对结果：

| 方法 | 必需性 | 说明 |
| --- | --- | --- |
| `get_tuple(config)` | **必须** | 取单个检查点。基类的 `get()` 依赖它 |
| `list(config, *, filter, before, limit)` | **必须** | 列检查点，返回 Iterator |
| `put(config, checkpoint, metadata, new_versions)` | **必须** | 写检查点，返回更新后的 config |
| `put_writes(config, writes, task_id, task_path)` | **必须** | 写中间结果 |
| `delete_thread(thread_id)` | **必须** | 删除整个 thread |
| `aget_tuple` / `alist` / `aput` / `aput_writes` / `adelete_thread` | **必须** | 异步版本。FastAPI 是异步的，主路径走这些 |
| `get_next_version(current, channel)` | 有默认实现 | 默认整数自增，够用，不覆写 |
| `get_delta_channel_history` | 有默认实现 | 走 `get_tuple` + `parent_config` 遍历。beta 特性，不覆写 |
| `delete_for_runs` / `copy_thread` / `prune` | 可选 | Phase 7 先不实现（抛 NotImplementedError）；沙盒分支（规格第 20 章第 6 项）需要 `copy_thread` 时再补 |

### 8.3 实现草案

```python
class NovelOSCheckpointer(BaseCheckpointSaver[int]):
    """把 LangGraph 检查点写入本项目 workflow_checkpoints 表。

    规格 9.6 的核心理由：检查点必须和章节、任务、运行日志在同一个
    SQLite 文件、同一套事务里，否则崩溃恢复会出现检查点与业务数据不一致。

    因此这个类不自己开连接，而是接受外部传入的连接/会话——
    State Manager 提交章节的事务里可以顺带写检查点。
    """

    def __init__(self, db: Database, *, job_id: str | None = None) -> None:
        super().__init__()   # 基类会包装 serde
        self._db = db
        self._job_id = job_id

    # --- 序列化：用基类给的 serde，不自己造 ---
    # self.serde.dumps_typed(obj) -> tuple[str, bytes]
    # self.serde.loads_typed((type_str, blob)) -> obj
    # 用 JsonPlusSerializer 的默认行为，msgpack 分支产出二进制，
    # 所以库表用 BLOB 列而不是 TEXT。

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        parent_id = config["configurable"].get("checkpoint_id")

        ckpt_type, ckpt_blob = self.serde.dumps_typed(checkpoint)
        # 用 get_serializable_checkpoint_metadata 而不是直接 dumps metadata：
        # 它会剥掉 metadata["writes"]（体积大且可重建），并合并 config 里的
        # 附加字段、清掉 NUL 字符。基类在 base/__init__.py:778 提供。
        meta = get_serializable_checkpoint_metadata(config, metadata)
        meta_type, meta_blob = self.serde.dumps_typed(meta)

        await self._db.execute(
            """
            INSERT OR REPLACE INTO workflow_checkpoints
                (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                 checkpoint_type, checkpoint_blob, metadata_type, metadata_blob,
                 job_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (thread_id, checkpoint_ns, checkpoint["id"], parent_id,
             ckpt_type, ckpt_blob, meta_type, meta_blob,
             self._job_id, utcnow_iso()),
        )

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """写中间结果。

        关键细节：特殊写入（ERROR / SCHEDULED / INTERRUPT / RESUME）的 idx
        必须取 WRITES_IDX_MAP 里的负值，不能用列表下标。
        基类在 base/__init__.py:795 定义了这个映射，
        每个 Checkpointer 实现都必须照用，否则特殊写入会和普通写入撞主键。
        """
        thread_id = config["configurable"]["thread_id"]
        checkpoint_ns = config["configurable"].get("checkpoint_ns", "")
        checkpoint_id = config["configurable"]["checkpoint_id"]

        rows = []
        for idx, (channel, value) in enumerate(writes):
            value_type, value_blob = self.serde.dumps_typed(value)
            rows.append((
                thread_id, checkpoint_ns, checkpoint_id, task_id,
                WRITES_IDX_MAP.get(channel, idx),
                channel, value_type, value_blob, task_path, utcnow_iso(),
            ))

        await self._db.executemany(
            """
            INSERT OR REPLACE INTO workflow_checkpoint_writes
                (thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                 channel, value_type, value_blob, task_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """取检查点。config 里给 checkpoint_id 就取指定的，
        没给就取该 thread 最新的。

        checkpoint_id 是 uuid6，单调递增，所以 ORDER BY checkpoint_id DESC
        就是按时间倒序（基类 Checkpoint.id 的文档明确保证这点）。
        """
        # 实现略：查 workflow_checkpoints + 关联 workflow_checkpoint_writes，
        # 用 serde.loads_typed 还原，组装 CheckpointTuple(
        #     config, checkpoint, metadata, parent_config, pending_writes)
        ...
```

### 8.4 与业务事务的关系

这是选择自己实现的全部意义所在：

```python
# 提交章节时，检查点与业务数据在同一事务内
async with db.transaction():
    await state_manager.commit_chapter(chapter_id, approved_changes)
    await state_manager.write_truth_events(events)
    await state_manager.update_bible_assets(patches)
    # 同一事务内推进检查点，崩溃时两者一起回滚
    await checkpointer.aput(config, checkpoint, metadata, versions)
```

若用 `langgraph-checkpoint-sqlite` 的独立表与独立连接，
上面这段就无法保证原子性：可能出现「章节已提交但检查点还在旧节点」
（重启后重复提交）或「检查点已推进但章节没写进去」（内容丢失）。

### 8.5 断点续跑（规格 9.2）

```text
GET /api/jobs/unfinished
  SELECT * FROM jobs WHERE status IN ('running','paused','awaiting_user')
  应用崩溃后重启，这些 job 会被列出

POST /api/jobs/{job_id}/resume-from-checkpoint
  1 查 jobs 拿 thread_id
  2 config = {"configurable": {"thread_id": thread_id}}
  3 graph.ainvoke(None, config)   传 None 表示从检查点恢复，不重新输入
  4 LangGraph 自动从最后一个成功节点继续，不重跑整章（规格 9.2）
```

人审网关的恢复走 `Command(resume=user_decision)`——
`interrupt()` 在 vendor 源码 `langgraph/types.py:851`，
恢复值通过 `Command` 传回（`types.py:799`）。

---

## 9. 三个 Crew 的构造方式与 9.7 节 8 条约束的落地

规格 9.7 允许三个 Crew，各自的成员、轮数、收敛输出：

| Crew | 所在节点 | 成员（agent_id） | 最大轮数 | 收敛输出 |
| --- | --- | --- | --- | --- |
| Planning Crew | `plan_chapter` | `plot_planner`、`character_keeper`、`worldbuilding_keeper`、`pacing_controller`、`foreshadow_tracker`、`narrative_line_keeper` | 3 | `ChapterBlueprint` |
| Editorial Review Crew | `review_editorial` | `reviewer_reader`、`reviewer_professional`、`reviewer_editor` | 2 | `list[Finding]` |
| Roundtable Crew | 对话模式圆桌 | 用户指定 | 用户可配，默认 3 | `RoundtableConclusion` |

### 9.1 统一构造工厂

所有 Crew 只能经这个工厂创建，不允许在业务代码里直接 `Crew(...)`。
把 8 条约束集中在一处，加一条测试就能守住全部。

```python
def build_crew(
    *,
    crew_kind: Literal["planning", "editorial_review", "roundtable"],
    agent_specs: Sequence[CrewAgentSpec],
    tasks: Sequence[Task],
    max_rounds: int,
) -> Crew:
    """构造受约束的 Crew。规格 9.7 的 8 条约束全部在此落地。"""
    crew_agents = [
        Agent(
            role=spec.role,
            goal=spec.goal,
            backstory=spec.backstory,
            # 约束 6：LLM 显式注入，按 agent_id 与能力槽位解析后传入。
            llm=spec.llm,
            # 约束 3：不给 Tools，Agent 只能读 ContextPacket。
            tools=[],
            # 约束 4 的配套：禁止委派，编排权在 LangGraph。
            allow_delegation=False,
            verbose=False,
        )
        for spec in agent_specs
    ]

    return Crew(
        agents=crew_agents,
        tasks=list(tasks),
        # 约束 4：只用 sequential，不用 hierarchical 自动管理者。
        process=Process.sequential,
        # 约束 1：显式禁用 memory。1.15.15 默认已是 False
        # （vendor crew.py:249 字段定义，257 行 default=False），
        # 但必须显式写，防止未来版本改默认值。
        memory=False,
        # 约束 2：不传 knowledge_sources，也不设 embedder。
        # 上下文只能来自 ContextPacket。
        embedder=None,
        max_rpm=None,
        verbose=False,
        # 轮数上限：CrewAI 没有直接的「讨论轮数」参数，
        # 用 task 数量 × max_iter 控制，见 9.3。
    )
```

### 9.2 8 条约束逐条落地

| # | 约束 | 落地方式 | 验证方式 |
| --- | --- | --- | --- |
| 1 | 禁用 Memory，显式 `memory=False` | `build_crew` 硬编码 `memory=False` | 测试断言 `crew.memory is False`；另加一条测试断言 CrewAI 未创建记忆存储目录 |
| 2 | 禁用 Knowledge 与 RAG | 不传 `knowledge_sources`，`embedder=None` | 测试断言 `crew.knowledge_sources` 为空 |
| 3 | 不用 Tools 让 Agent 自行查库 | 每个 Agent `tools=[]` | 测试断言所有 agent 的 `tools == []`；`FakeCrewLLM.supports_function_calling()` 返回 False |
| 4 | 不用 `Process.hierarchical` | 硬编码 `Process.sequential` | 测试断言 `crew.process is Process.sequential`，且 `manager_llm`/`manager_agent` 为 None |
| 5 | 不让 Crew 写数据库 | Crew 只返回结构化结果给 LangGraph 节点；`backend/agents/` 内不导入 `state_manager` | 静态检查：`agents/` 与 `workflows/crews/` 不得 import State Manager 的写方法 |
| 6 | LLM 必须显式注入 | `CrewAgentSpec.llm` 必填，由 `resolve_model(agent_id)` 产出后包装为 `BaseLLM` | 测试断言每个 agent 的 `llm` 是本项目的适配器实例，不是 CrewAI 默认 LLM |
| 7 | 必须关闭遥测 | `main.py` 顶部三个环境变量，见第 10 项 | mock OTLP exporter 断言零调用（已实现并通过） |
| 8 | Crew 输出必须过 Schema 校验 | 节点拿到 Crew 结果后用 Pydantic 校验，失败按 17.5 三次重试 | 测试用 Fake Provider 返回非法 JSON，断言走 schema_error 而非伪造数据 |

### 9.3 轮数限制的实现

CrewAI 没有「讨论轮数」这个直接参数。规格 9.7 要求「Crew 内部讨论必须有
最大轮数限制和收敛输出契约」。落地方式：

- 每个 Crew 的 `tasks` 数量固定（Planning Crew：每个成员一个发言 Task +
  一个收敛 Task）。
- 每个 `Agent` 设 `max_iter`，限制单个 Agent 内部的 ReAct 迭代次数。
- 「轮数」= 重复上述 task 序列的次数，由 LangGraph 节点内的 for 循环控制，
  不交给 CrewAI。达到 `max_rounds` 仍未产出合法 Schema 就返回 `schema_error`。

这样轮数控制权在本项目手里，不依赖 CrewAI 的内部行为——
也让规格 9.9 第 3 条的退路（换成自研轻量圆桌循环）只需替换节点内部实现。

### 9.4 CrewAI 延迟导入

规格 9.9 第 2 条预留了「CrewAI 改为延迟导入，只在真正进入 Crew 节点时 import」。
Phase 0 起就按这个写，避免 Phase 11 再改：

```python
# backend/workflows/crews/factory.py
def build_crew(...):
    # 函数内导入，不在模块顶层。
    # 好处一：未用到 Crew 的路径（对话模式、快速模式的非 Crew 节点）
    #        不付 CrewAI 的导入开销（它会拉起 chromadb、lancedb 等重依赖）。
    # 好处二：PyInstaller 收窄 hiddenimports 时有腾挪空间。
    from crewai import Agent, Crew, Process, Task
    ...
```

注意：延迟导入**不影响**遥测关闭的正确性。环境变量在 `main.py` 最顶部
（进程启动第一件事）就设好了，无论 CrewAI 何时被导入，它读到的都已是 `true`。

---

## 10. 遥测关闭的具体代码位置与验证方式

### 10.1 代码位置

**主路径**：`backend/main.py` 第 1 到 34 行，文件最开头，早于所有其他 import。

```python
import os
os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_DISABLE_TRACKING"] = "true"
for _trace_var in ("LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING", "LANGSMITH_TRACING",
                   "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY",
                   "LANGCHAIN_ENDPOINT", "LANGSMITH_ENDPOINT"):
    os.environ.pop(_trace_var, None)
```

三处冗余设置，覆盖不同入口：

| 位置 | 覆盖场景 |
| --- | --- |
| `backend/main.py` 顶部 | 生产运行（Tauri 启动 sidecar） |
| `backend/tests/conftest.py` 顶部 | 测试运行（pytest 导入 conftest 早于任何测试模块） |
| `frontend/src-tauri/src/sidecar.rs` 的 `.env(...)` | Rust 启动子进程时注入，覆盖 `main.py` 被绕过的情况 |
| `scripts/dev-env.ps1` | 手工在 PowerShell 里跑命令的场景 |

### 10.2 比规格多设的一个变量

规格 9.8 只提 `CREWAI_DISABLE_TELEMETRY` 与 `OTEL_SDK_DISABLED`。
核对 vendor 源码
`crewAI\lib\crewai-core\src\crewai_core\telemetry.py:222-227`，
判定函数实际读**三个**变量：

```python
@classmethod
def _is_telemetry_disabled(cls) -> bool:
    return (
        os.getenv("OTEL_SDK_DISABLED", "false").lower() == "true"
        or os.getenv("CREWAI_DISABLE_TELEMETRY", "false").lower() == "true"
        or os.getenv("CREWAI_DISABLE_TRACKING", "false").lower() == "true"
    )
```

任一为 `true` 即禁用，所以设两个已经够。第三个 `CREWAI_DISABLE_TRACKING`
也一并设上，成本为零。规格记录的行号 224-225 指向前两个条件，
实际范围是 222-227——**规格与源码不矛盾，只是行号范围略窄**。

### 10.3 为什么必须在 import 之前

`telemetry.py` 在模块导入期就构造 `TracerProvider` 与
`BatchSpanProcessor(SafeOTLPSpanExporter(endpoint=...))`（源码 199-210 行）。
等 `import crewai` 完成再设环境变量，provider 已经建好了。

### 10.4 验证方式（已实现并通过）

`backend/tests/test_telemetry_disabled.py`，三层验证：

| 层 | 测试类 | 断言内容 | 价值 |
| --- | --- | --- | --- |
| 环境变量 | `TestTelemetryEnvVars` | 三个开关为 `"true"`；7 个 LangSmith 变量未设置 | 证明配置对了 |
| 判定逻辑 | `TestCrewAITelemetryVerdict` | `Telemetry._is_telemetry_disabled()` 为 True；实例 `_should_execute_telemetry()` 为 False | 跟着上游走：CrewAI 升级若改了变量名，这条立刻失败而非静默恢复上报 |
| 网络层 | `TestNoOutboundTelemetry` | monkeypatch `OTLPSpanExporter.export`，构造真实 Crew 并 `kickoff()`，断言 export 零调用 | 端到端证明配置确实阻断了出网行为 |

第三层是真正有说服力的那层。它不 mock CrewAI 自己的代码，只 mock 最外层
真正发 HTTP 请求的 `export` 方法，并且被 patch 的实现里直接
`raise AssertionError`——即使断言列表检查失效，调用发生时也会立刻炸。

LangGraph 侧无需等价测试：它不内置遥测上报，只在设置了 `LANGCHAIN_TRACING_V2`
等变量时才走 LangSmith。`TestTelemetryEnvVars.test_no_langsmith_cloud_tracing`
参数化断言这 7 个变量全部未设置。

---

## 11. Tauri 与 Python sidecar 的启动、通信、退出方案

### 11.1 启动时序

```text
1  用户启动 novel-os-desktop.exe
2  Tauri Builder.setup() 执行
3  resolve_project_root()
     优先 NOVEL_OS_PROJECT_ROOT 环境变量
     否则从 cwd 向上找含 backend\main.py 的目录
     兜底 D:\Novel-OS-Desktop（规格 25.2）
4  resolve_sidecar_command()
     打包模式：exe 同目录的 novel-os-sidecar.exe（Phase 11 的 PyInstaller 产物）
     开发模式：backend\.venv\Scripts\python.exe backend\main.py
     两者都找不到 -> 返回中文错误，窗口照常打开并显示原因
5  spawn 子进程，注入：
     --parent-pid <Tauri PID>      看门狗用
     --data-dir <NOVEL_OS_DATA_DIR>
     env CREWAI_DISABLE_TELEMETRY / OTEL_SDK_DISABLED / CREWAI_DISABLE_TRACKING = true
     env PYTHONUNBUFFERED=1        否则握手行卡在 stdout 缓冲区
     env PYTHONUTF8=1              中文日志不受系统区域设置影响
     CREATE_NO_WINDOW              不弹黑色控制台窗口
6  sidecar 侧：
     main.py 顶部设遥测环境变量
     pick_free_port()      bind 127.0.0.1:0 让系统分配，读出后释放
     generate_launch_token()  secrets.token_urlsafe(32)，约 256 位熵
     往 stdout 写一行 JSON 握手信息并 flush
     启动父进程看门狗线程
     uvicorn 绑定 127.0.0.1:<port>
7  Tauri 侧在独立线程按行读 stdout，匹配 type == "novel-os-sidecar-ready"
   主线程带 60 秒超时等待（Python 加载 CrewAI 依赖树需要几秒）
8  防御性校验：
     host != "127.0.0.1"  -> kill + wait，报错拒绝启动
     token 为空           -> kill + wait，报错拒绝启动
9  连接信息存入 Tauri State（内存，不落盘）
10 前端 connectToSidecar() 经 invoke('get_sidecar_connection') 取用
11 前端所有请求带 X-Novel-OS-Token 头
```

### 11.2 为什么令牌走 stdout 而不是命令行参数

Windows 上任意进程都能通过 WMI（`Win32_Process.CommandLine`）读到其他进程的
完整命令行。把令牌放参数里等于公开它。stdout 管道只有父进程能读。

同理，令牌不写文件、不进环境变量、不进日志。前端拿到后只存在
`services/sidecarClient.ts` 的模块闭包里，不放 Zustand store——
避免出现在 devtools 或任何序列化路径中。

### 11.3 三重退出保障

| 机制 | 触发时机 | 实现位置 |
| --- | --- | --- |
| 窗口关闭事件 | 用户点关闭按钮 | `lib.rs` 的 `on_window_event` 匹配 `CloseRequested` |
| 应用退出事件 | 任何退出路径（托盘退出、系统关机） | `lib.rs` 的 `RunEvent::Exit` |
| 父进程看门狗 | Tauri 被强杀，来不及清理 | `main.py` 的 `start_parent_watchdog`，1 秒轮询 |

`shutdown_sidecar()` 用 `Option::take()` 取出进程，可重复调用——
前两个机制都触发时，第二次是空操作。

`SidecarProcess::shutdown()` 的顺序：

```text
1  drop stdin / stdout 管道，让 sidecar 感知父进程断开
2  轮询 try_wait()，最多等 5 秒（SHUTDOWN_GRACE）
3  超时则 kill()
4  必须 wait() 回收进程表项 —— 否则 Windows 上留下僵尸条目
```

看门狗侧用 `os._exit(0)` 而不是 `sys.exit()`：它跑在守护线程里，
`sys.exit()` 只结束当前线程，进程仍然挂着。

判断父进程存活用 `OpenProcess` + `GetExitCodeProcess`，
不用 `os.kill(pid, 0)`——后者在 Windows 上语义不一致。

### 11.4 实测结果

Phase 0 已实际验证（见第 13 项）。进程树：

```text
novel-os-desktop.exe  PID 17308  (Tauri)
└── python.exe        PID 29420  parent=17308  main.py --parent-pid 17308
    └── python.exe    PID 34548  parent=29420  (uvicorn worker)
                      监听 127.0.0.1:50494
```

`CloseMainWindow()` 后：Tauri 与两个 Python 进程全部退出，无残留。

---

## 12. 随机端口 + 启动令牌的具体实现方案

### 12.1 端口

```python
def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
```

绑定 0 号端口让操作系统挑空闲端口，读出后立刻释放，交给 uvicorn 复用。

**已知的极小竞争窗口**：释放到 uvicorn 重新绑定之间，理论上端口可能被别的进程抢走。
单机自用场景可接受；uvicorn 绑定失败会直接报错退出，不会静默换端口
——不会出现「前端连到别的服务」这种更坏的情况。

绑定地址硬编码 `127.0.0.1`，不是 `0.0.0.0`。Rust 侧还会二次校验握手行里的
host 是否为 `127.0.0.1`，不是就拒绝启动。

### 12.2 令牌

```python
def generate_launch_token() -> str:
    return secrets.token_urlsafe(32)   # 43 个字符，约 256 位熵
```

用 `secrets` 而非 `random`：后者是伪随机，可预测。

### 12.3 校验中间件

`backend/utils/auth.py` 的 `LaunchTokenMiddleware`：

```python
TOKEN_HEADER = "X-Novel-OS-Token"
PUBLIC_PATHS: frozenset[str] = frozenset()   # 空集合，无豁免路径
```

设计选择：

- **`/health` 也要校验令牌**。它返回版本、PID、数据目录路径，属于内部信息。
  Tauri 拿到握手行时就已持有令牌，探活时带上没有额外成本。
- **未注册路径也先过令牌校验**，再谈 404。若先返回 404，就等于向未授权调用者
  暴露「哪些路径不存在」。测试 `test_unknown_path_also_requires_token` 守住这点。
- **用 `hmac.compare_digest` 做常量时间比较**。本项目只监听回环、令牌每次启动即变，
  计时攻击风险本来极低，但这是一行的成本。
- **前缀不通过**。测试 `test_token_prefix_not_accepted` 断言 `token[:-4]` 被拒，
  防止将来有人图省事改成 `startswith`。

返回码区分：

| 情况 | 状态码 | error 字段 | 中文提示 |
| --- | --- | --- | --- |
| 缺少令牌头 | 401 | `missing_launch_token` | 请求缺少启动令牌请求头… |
| 令牌不匹配 | 403 | `invalid_launch_token` | 启动令牌无效。令牌每次启动都会更换… |

### 12.4 前端唯一出口

`services/sidecarClient.ts` 的 `callSidecar()` 是所有后端调用的唯一入口，
自动附带令牌。规则：**不在别处手写 fetch**——否则容易漏令牌，
或把令牌复制到多个地方。

---

## 13. Phase 0 的可运行验证步骤

### 13.1 一次性前置

```powershell
# 1 引入开发环境（必须用点号 dot-source，否则变量只在子进程生效）
. D:\Novel-OS-Desktop\scripts\dev-env.ps1

# 2 安装后端依赖（首次约需数分钟，CrewAI 依赖树较大）
D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pip install -r D:\Novel-OS-Desktop\backend\requirements.txt

# 3 安装前端依赖
cd D:\Novel-OS-Desktop\frontend
npm install
```

### 13.2 自动化验证

```bash
# 后端测试（用 Bash 而非 PowerShell，理由见下方注意事项）
cd /d/Novel-OS-Desktop/backend
./.venv/Scripts/python.exe -m pytest
# 预期：67 passed
```

```powershell
# 端到端环境与安全验证
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
# 预期：通过 21 项，失败 0 项，退出码 0
```

```bash
# 前端类型检查与构建
cd /d/Novel-OS-Desktop/frontend
npx tsc --noEmit          # 预期无输出
npm run build             # 预期 built in <1s

# Rust 编译
cd /d/Novel-OS-Desktop/frontend/src-tauri
cargo build               # 预期 Finished，零 warning
```

**注意事项**：跑 pytest 用 Bash 工具，不用 PowerShell。PowerShell 5.1 会把原生 exe
写到 stderr 的内容包装成 `NativeCommandError` 并把 `$?` 置为 false，
即使 pytest 退出码是 0。CrewAI 依赖树稳定产出一批 DeprecationWarning 与
sqlite ResourceWarning（来自 `crewai/crew.py`、`inspect.py`，不是本项目代码），
会导致 PowerShell 侧输出被截断在警告处，看不到 `N passed` 汇总行。

### 13.3 手动验证：Tauri 窗口

```bash
cd /d/Novel-OS-Desktop/frontend
npx tauri dev
```

预期观察：

1. 窗口打开，标题「Novel OS Desktop」，深色主题，1440×900 居中。
2. 界面显示「后端已连接，启动令牌校验通过。」
3. 版本、PID、启动时间、已运行秒数、运行数据目录（应为 `D:\Novel-OS-Desktop-Data`）。
4. 遥测三项全部显示「已关闭」。
5. 点「重新检查」按钮，uptime 数字增大。

### 13.4 手动验证：进程与清理

```powershell
# 应用运行中，查进程树
Get-CimInstance Win32_Process -Filter "Name='novel-os-desktop.exe' OR Name='python.exe'" |
  Select-Object ProcessId, ParentProcessId, Name

# 查监听地址：必须只有 127.0.0.1
Get-NetTCPConnection -OwningProcess <sidecar_pid> -State Listen |
  Select-Object LocalAddress, LocalPort

# 关闭窗口后确认无残留
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*Novel-OS-Desktop*main.py*' }
# 预期：无输出
```

### 13.5 手动验证：令牌拦截

```powershell
# 用运行中实例的端口。无令牌应返回 401
Invoke-WebRequest -Uri 'http://127.0.0.1:<port>/health' -UseBasicParsing
# 预期：抛异常，状态码 401

# 伪造令牌应返回 403
Invoke-WebRequest -Uri 'http://127.0.0.1:<port>/health' `
  -Headers @{ 'X-Novel-OS-Token' = 'forged' } -UseBasicParsing
# 预期：抛异常，状态码 403
```

### 13.6 已执行的验证结果

| 验证项 | 结果 |
| --- | --- |
| `pytest` | 67 passed |
| `verify-phase0.ps1` | 21 项通过，0 失败 |
| `npx tsc --noEmit` | 通过，无错误 |
| `npm run build` | 通过，595ms，产物 194.90 kB |
| `cargo build` | 通过，零 warning |
| Tauri 窗口启动 | 通过，进程树正确，监听 127.0.0.1:50494 |
| 运行中实例的无令牌请求 | 401，通过 |
| 关窗后进程清理 | Tauri 与两个 sidecar 全部退出，无残留 |
| `git status` 卫生 | 无 `.venv` / `node_modules` / 缓存 / 构建产物 / 运行数据 / vendor |

---

## 14. 风险最高的 3 个点与应对方案

### 风险 1：CrewAI 依赖树过重，打包体积与启动时间失控

**现状实测**：`backend\.venv` 754.2 MB，166 个包。CrewAI 拉入 `chromadb`、
`lancedb`、`tokenizers`、`pdfplumber`、`openpyxl`、`opentelemetry` 全套。
其中 `lancedb` 与 `chromadb` 本项目完全不用——向量检索按规格 21.2 属 MVP 暂缓项，
且真要做也用独立的 Chroma 而非 CrewAI 的 RAG。

**为什么这是最高风险**：不只是体积。这些包在 `import crewai` 时被拉起，
拖慢 sidecar 冷启动；`tokenizers` 与 `lancedb` 含原生扩展，
PyInstaller 打包时容易漏 hiddenimports，在开发机跑得好、打包后崩。
而这个问题要到 Phase 11 才暴露，届时改动成本最高。

**应对**（已开始 / 计划）：

1. **已落地**：Crew 构造工厂里用函数内延迟导入 CrewAI（第 9.4 项）。
   未进 Crew 节点的路径完全不付这个代价。
2. **已落地**：三个 Crew 的输入输出契约由本项目定义
   （`ChapterBlueprint`、`list[Finding]`、`RoundtableConclusion`），
   轮数控制也在本项目手里（第 9.3 项）。这让规格 9.9 第 3 条的退路
   ——换成自研约 300 行的轻量圆桌循环——只需替换三个节点内部实现，
   不动流程、不动契约、不动数据模型。
3. **Phase 11 计划**：先按规格 9.9 顺序收窄 PyInstaller 的 hiddenimports，
   实测体积。规格 25.1 已明确自用项目对体积不敏感（几百 MB 可接受），
   所以判定标准是**能否正确打包运行**，不是体积数字。
4. **提前降低耦合**：Phase 8 落地 Editorial Review Crew 时，
   同步写一版自研圆桌循环的测试用例（同一套契约、同一组断言），
   保证两种实现可互换。这样 Phase 11 若要切换，不是从零开始。

### 风险 2：长篇场景下 Context Builder 与 SQLite 的性能

**问题**：目标是百万字级连载。规格 11.2 要求每次生成都按 10 类来源固定顺序组装
上下文，其中包含「标签命中的 Lorebook」「本章出场角色 Canon 含知识状态」
「相关叙事线状态」——这些在 300 章、上千个 Canon 资产、数千条
`fact_assertions` 的规模下，如果实现成朴素查询会很慢。

FTS5 用 `trigram` 分词解决了中文子串检索，但代价是索引体积膨胀，
百万字正文的索引可能达到正文本身的数倍。

`fact_assertions` 的时间区间查询（「第 N 章时这个角色在哪」）是
`valid_from <= N AND (valid_to IS NULL OR valid_to > N)`——
这种范围查询在没有正确复合索引时会退化成全表扫。

**应对**：

1. **已在 schema 设计里预埋索引**：`idx_fact_assertions_lookup`
   （`project_id, entity_id, attribute, valid_from_chapter`）与
   `idx_fact_assertions_active`。第 3.6 节。
2. **ContextPacket 的 `content_hash` 做缓存键**（规格 11.3 已要求）。
   同一章重跑节点时不重复组装。
3. **Phase 4 落地 Context Builder 时就写性能测试**，不等 Phase 11。
   用生成语料造 300 章 / 2000 资产的库，断言单次组装在可接受时间内完成。
   规格 24.2 把压力测试列为测试层次之一，Phase 4 提前跑其中的上下文组装部分。
4. **保留 trigram 的退路**：若 Phase 11 实测索引体积或写入速度不可接受，
   改用 `unicode61` + 应用层 n-gram 预处理。这只影响 `chapters_fts` 的建表语句
   与检索函数，不影响其他表。

### 风险 3：Canon 写入路径被绕过

**问题**：规格最高原则 11、12、13 与第 25.1 节的「不可放宽项」都强调
「只有 State Manager 能写 Canon」「草稿不是事实」。但这是**架构约定，
不是语言强制的**。项目有 30 个 Agent、20+ 工作流节点、40+ API 接口，
任何一处图省事直接写库，就破坏了整个可信性基础——
而且这种错误不会立刻报错，会在几十章之后表现为「设定莫名其妙变了」，
届时极难追查。

同类风险：Agent 绕过 ContextPacket 自行查库（规格 7.5、9.7 第 3 条）。

**应对**：

1. **模块级隔离**：写方法只存在于 `backend/database/state_manager.py`。
   其他模块导入的 Repository 类只有读方法。
   Agent 实现所在的 `backend/agents/` 不导入 `database` 包的任何写接口。
2. **自动化守卫测试**（Phase 1 就加，不等后期）：
   遍历 `backend/agents/`、`backend/workflows/crews/` 下所有 `.py`，
   用 `ast` 解析 import 语句，断言未导入 `state_manager` 或 `sqlite3`。
   这条测试比 code review 可靠——它在每次 pytest 时都跑。
3. **数据库层留痕强制**：`canon` 状态的写入必须同时写 `bible_asset_history`
   且 `changed_by='state_manager'`。Phase 1 加一条集成测试：
   直接构造一次绕过 history 的 Canon 写入，断言事务失败。
4. **Agent 契约层面**：`AgentEnvelope` 的 `output` 只能是结构化提案
   （`status='candidate'`），没有任何字段能表达「请直接写入 Canon」。
   Agent 在类型层面就无法表达越权意图。
5. **prompt 层面**（规格 28.5）：禁止在 prompt 里写「你可以调用某个工具查数据库」。
   Phase 5 加一条测试扫描所有 prompt 文件，断言不含工具调用类措辞。

---

## 附：本阶段遗留与后续依赖

以下不是问题，是明确记录的「本阶段刻意不做」：

| 项 | 原因 | 落地阶段 |
| --- | --- | --- |
| SQLite 建库与迁移脚本 | 本文件第 3 项只是设计，Phase 1 才写实现 | Phase 1 |
| 自定义 Checkpointer 实现 | 第 8 项是接口设计，需先有数据库 | Phase 1 |
| 真实 Provider 适配器 | Phase 0 只有 Fake Provider（规格 24.1 要求） | Phase 2 |
| 编辑器选型（CodeMirror / Tiptap） | 需求未明确前盲选无意义 | Phase 10 |
| PyInstaller 打包配置 | 依赖体积实测已完成，打包本身属 Phase 11 | Phase 11 |
| 三栏工作台 UI | 规格第 22 章允许 Phase 0-9 用简易 UI | Phase 10 |

Phase 1 的输入是本文件的第 3、4、8 项。开始前应重读这三节，
schema 若需调整，先改本文件再改代码，保持设计记录与实现一致。

