# Novel OS Desktop

Novel OS Desktop 是一个面向长篇小说创作的 Windows 桌面工作台：正文编辑、作品设定（Canon）、章节工作流、多 Agent 规划与审校、知识检索、归档与还原点集中在同一个项目中。

## 技术栈

- 前端：Tauri、React、TypeScript、Vite、CodeMirror 6
- 后端：Python、FastAPI、SQLite、LangGraph
- Agent：CrewAI 仅用于工作流内部的多角色协作；Canon 统一由 State Manager 写入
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

发布前可以直接运行统一入口；它与 GitHub Actions 使用相同的检查顺序：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\quality-check.ps1
```

只检查某一层时可以跳过其他步骤，例如 `-SkipE2E` 或 `-SkipBackend`。

```powershell
# 后端（必须串行）
cd backend
python -m pytest

# 前端
npm --prefix frontend test
npm --prefix frontend run typecheck

# 端到端桩上游验收，不需要 API Key
$env:NOVEL_OS_E2E_LIVE='0'
backend\.venv\Scripts\python.exe scripts\e2e\write_chapter.py
```

端到端脚本会在 `.tmp/e2e-run/` 生成 `summary.json`、`calls.json` 和必要的正文/Prompt 工件。`summary.json` 适合放入 CI 工件或用于不同模型运行结果对比；它不包含 API Key。

真实模型验收只在本机通过环境变量提供 Key 时运行，不要把密钥写入仓库：

```powershell
$env:NOVEL_OS_E2E_LIVE='1'
$env:NOVEL_OS_E2E_MODEL='服务商要求的 wire model ID'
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

自动化测试和本地桩上游已经覆盖主要工作流、归档、恢复、模型配置和 UI 合同。真实模型输出质量、费用与服务稳定性仍需使用用户自己的 Provider 进行验收；安装后的 Tauri GUI 也需要在目标 Windows 环境中单独验证。

详细规格见 [`docs/Novel-OS-Desktop-开发规格书.md`](docs/Novel-OS-Desktop-开发规格书.md)；全部文档的索引与阅读顺序见 [`docs/README.md`](docs/README.md)，阶段报告、交接与实现记录已归入 [`docs/history/`](docs/history/README.md)（结论可能已过期，以索引里的标注为准）。
