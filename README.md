# Novel OS Desktop

**面向长篇小说创作的本地工作台。** 在一个项目中管理正文、人物与世界设定、参考资料、章节计划和 AI 创作任务，让长篇写作过程可追溯、可复核。

项目当前主要以 Windows 本机浏览器模式运行。仓库保留 Tauri 桌面架构，暂未发布可直接安装的桌面安装包。

## 功能

- **作品与正文管理**：管理多部作品、卷章、草稿、正文版本、归档与还原点。
- **设定与资料库**：维护人物、地点、组织和世界规则，导入参考资料并检索原文。
- **章节创作工作流**：按需规划章节、生成整章正文、综合审稿和定向修订。
- **持久化执行助手**：将复杂操作作为可恢复任务运行，查看进度、审批写入并定位任务成果。
- **可核对的记忆**：摘要保留原文证据；审稿意见可以回看对应章节内容。
- **模型选择**：为不同创作职责配置兼容的云端模型或本机 OpenAI 兼容服务。

## 创作流程

1. 为本章准备作品设定、前情和参考资料。
2. 生成或复用章节计划。
3. 生成正文，并根据审稿意见选择是否修订。
4. 作者检查草稿、审稿意见和设定变更。
5. 经作者确认的内容才会成为作品正式设定与章节事实。

AI 生成的草稿、记忆提案和审稿意见不会自动写入正式设定。SQLite 是作品数据的事实来源，向量索引可以重建。

## 技术栈

| 部分 | 技术 |
| --- | --- |
| 前端 | React、TypeScript、Vite、CodeMirror 6 |
| 桌面架构 | Tauri 2 |
| 本地服务 | Python、FastAPI |
| 工作流 | LangGraph |
| 数据 | SQLite、可重建的向量索引 |

## 本机运行

当前开发脚本面向 Windows，默认使用 `D:\Novel-OS-Desktop`，并要求 D 盘至少有 15 GiB 可用空间。项目仍在完善跨机器的安装与首次启动流程。

需要 Python 3.13 和 Node.js 24。克隆到默认目录后，在 PowerShell 中执行：

```powershell
git clone https://github.com/Fhonglei/Novel-OS-Desktop.git D:\Novel-OS-Desktop
Set-Location D:\Novel-OS-Desktop

python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
npm --prefix frontend ci

powershell -NoProfile -ExecutionPolicy Bypass -File scripts\dev-web.ps1
```

脚本启动本地后端与前端开发服务器，并打开 `http://127.0.0.1:5183`。停止时在 PowerShell 窗口按 `Ctrl+C`。

模型由使用者自行配置。可以使用本机 OpenAI 兼容服务，也可以连接已配置凭据的模型服务。程序不会自动下载模型，本机服务失败时也不会静默改用云端服务。

## 开发与测试

统一检查命令会运行前端类型检查与测试、后端测试和本地桩端到端验收：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\quality-check.ps1
```

单独运行前端检查：

```powershell
npm --prefix frontend run typecheck
npm --prefix frontend test
```

后端测试默认串行运行：

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pytest
```

本地桩端到端验收不需要模型 API Key，也不会调用真实模型。自动化测试通过不代表真实模型的文笔、事实准确度或费用表现已经通过验收。

## 文档

- [精简写作流程](docs/compact-writing-workflow.md)
- [工作台执行助手](docs/workspace-agent.md)
- [连续性效果评测](docs/continuity-evaluation.md)
- [文档索引与阅读顺序](docs/README.md)
- [开发规格书](docs/Novel-OS-Desktop-开发规格书.md)

## 项目状态

这是仍在开发中的个人创作工具。当前仓库没有正式安装包，也没有声明开源许可证。桌面安装、跨机器首次启动和真实模型的长期质量表现仍需单独验证。
