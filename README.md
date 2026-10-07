# Novel OS Desktop

Novel OS Desktop 是一个面向长篇小说创作的本地工作台：正文编辑、作品设定（Canon）、章节工作流、AI 规划与审校、知识检索、归档与还原点集中在同一个项目中。当前主要通过本机浏览器使用，保留 Tauri 桌面架构。

按作者 2026-10-06 的决定，创作围绕五类职责组织：剧情规划、正文写作、综合审稿、定向修订、设定与记忆整理。新任务默认一次综合规划、一次整章写作和综合审稿，有需要才修订；连续性与红线专项检查由作者显式选择。对话助手继续作为操作入口。旧角色与旧检查点保留兼容，不以补齐 31 个角色为目标。

设定整理、记忆提取与摘要可分别选择本机小模型或已配置 API Key 的模型，在「模型与设置 → 记忆系统」中保存绑定。本机服务需自行启动并加载模型，程序不会自动安装模型，也不会在本机服务失败后自动改用云端模型。流程与配置说明见 [`精简写作流程`](docs/compact-writing-workflow.md)。

提交后摘要同时生成展示文本与原文证据，后续写作只使用通过逐字、段落边界及正文版本核验的摘录。旧摘要仍可查看；缺少或过期的证据可在上下文报告中点击「检查前情摘要」，逐章重新生成。综合审稿增加两侧原文引用及实体、时间、物品和人物知识核对，但引用有效不等于语义判断正确。设计和迁移边界见 [`摘要证据与连续性验收记录`](docs/audits/2026-10-07-grounded-memory-continuity.md)。

## 技术栈

- 前端：Tauri、React、TypeScript、Vite、CodeMirror 6
- 后端：Python、FastAPI、SQLite、LangGraph
- Agent：新任务使用独立的结构化规划与综合审稿调用；CrewAI 保留用于旧流程兼容，Canon 统一由 State Manager 写入
- 数据：SQLite 是事实源，向量索引可删除并重建

## 本地启动

在 PowerShell 中先加载项目环境：

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
```

浏览器开发模式：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev-web.ps1
```

然后打开 `http://127.0.0.1:5183`。开发数据、缓存、构建产物和临时文件由环境脚本统一放在 D 盘。

## 验证命令

发布前可以直接运行统一入口；它与 GitHub Actions 一样，在前端检查后构建最新页面，再执行后端和桩 E2E。Python 检查统一使用项目的 `backend/.venv`：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\quality-check.ps1
```

只检查某一层时可以跳过其他步骤，例如 `-SkipE2E` 或 `-SkipBackend`。`-SkipFrontend` 跳过独立的前端检查和单测步骤；只要后端或 E2E 仍要运行，就会执行含类型检查的前端构建，避免浏览器入口测试使用旧页面或缺少构建产物。

```powershell
# 后端（必须串行）
cd backend
.\.venv\Scripts\python.exe -m pytest

# 前端
npm --prefix frontend test
npm --prefix frontend run typecheck

# 端到端桩上游验收，不需要 API Key
$env:NOVEL_OS_E2E_LIVE='0'
backend\.venv\Scripts\python.exe scripts\e2e\write_chapter.py
```

端到端脚本会在 `.tmp/e2e-run/` 生成 `summary.json`、`calls.json` 和必要的正文/Prompt 工件。`summary.json` 适合放入 CI 工件或用于不同模型运行结果对比；它不包含 API Key。

小规模真实模型验收优先使用已明确配置的模型来源，Key 由本机 SecretStore 在进程内读取，不写入命令、环境变量、日志或明文工件：

```powershell
backend\.venv\Scripts\python.exe scripts\e2e\run_configured_live.py `
  --source-data-dir D:\Novel-OS-Desktop\.tmp\独立的模型配置来源 `
  --model-config-id 选定模型的配置ID
```

来源目录须已有 `novel_os.db`、指定模型和对应的 DPAPI 密文文件。程序只读指定模型配置，不迁移源库、不复制小说，也不自动选择或更换模型；每次在 `.tmp/live-two-chapters-*` 新建唯一工作目录。固定验收两章、一个候选、零自动修订，每个 Agent 一次尝试、无 Provider 重试，每次最多输出 8192 token、全程最多 16 次真实模型调用。聊天工具专项和真实 embedding 不在这次范围内；遇上游失败后停止后续调用，不自动续跑。

`live-summary.json` 与 `live-calls.json` 记录每章生成结果、逐次调用/阶段/耗时和上游返回的 token；缺少 usage 或价格时相应统计保留 `null`，金额仅按已配置单价估算，不是账单。两章正文另存 `chapter-01.md`、`chapter-02.md`。这些限制控制调用范围，不构成金额硬上限。

正常结束或异常退出都会先关闭新增调用闸门，再等待在途请求、工作流与已发起调用结束，最后保存最终用量。未能确认服务收敛时保持闸门关闭，只写 `live-incomplete.json`，不把过程用量当作最终结果；上游异常只保留错误类别，原始错误文本不会传入业务日志。

连续性效果另有 [`12 案例评测入口`](docs/continuity-evaluation.md)：`scripts/evals/continuity_eval.py` 默认只离线检查案例和评分器，不给模型质量打分。显式 `live` 可用同一模型对比基础提示与当前综合审稿 Agent；默认 3 个案例、两条路径、最多 6 次调用，分别保留命中、误报、漏报、未评测项与人工复核栏。它检验审稿提示效果，不替代完整写作流程或长篇记忆验收。

仍可手动运行原有完整验收（包含额外聊天与工具调用）；它通过当前进程环境变量提供 Key，不要把密钥写入仓库：

```powershell
$env:NOVEL_OS_E2E_LIVE='1'
$env:NOVEL_OS_E2E_BASE_URL='服务商的基础地址'
$env:NOVEL_OS_E2E_MODEL='服务商要求的 wire model ID'
$env:NOVEL_OS_E2E_PROTOCOL='openai_compatible 或 anthropic'
$env:NOVEL_OS_E2E_API_KEY='仅存在于当前 PowerShell 会话'
backend\.venv\Scripts\python.exe scripts\e2e\write_chapter.py
```

## 核心约束

1. Agent 只能消费工作流注入的 ContextPacket，不能直接访问数据库。
2. 正式设定和章节 Canon 必须经过用户确认；草稿、候选和审校意见不会自动成为事实。
3. SQLite 是唯一事实源，向量索引属于可重建的派生数据。
4. 模型配置使用 Provider、wire model ID 和显示名分离的结构；代码中不硬编码 API Key。
5. 开发环境关闭第三方遥测，测试保持串行以避免共享 SQLite 和临时目录互相污染。

## 当前边界

项目使用自动化测试和本地桩上游验证工作流、归档、恢复、模型配置和 UI 合同。2026-10-06 的精简流程改动需以本次实际验证记录为准；真实模型输出质量、费用与服务稳定性仍需使用用户自己的 Provider 验收，安装后的 Tauri GUI 也需单独验证。

详细规格见 [`docs/Novel-OS-Desktop-开发规格书.md`](docs/Novel-OS-Desktop-开发规格书.md)；全部文档的索引与阅读顺序见 [`docs/README.md`](docs/README.md)，阶段报告、交接与实现记录已归入 [`docs/history/`](docs/history/README.md)（结论可能已过期，以索引里的标注为准）。
