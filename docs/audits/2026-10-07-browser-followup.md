# 接续浏览器验收

2026-10-06 夜间至 10-07 凌晨，使用 Playwright CLI 操作真实 Chromium 与 `web_main` 浏览器入口。数据来自之前的隔离响应桩 E2E 库，只复制到工作区 `.tmp`；没有打开真实作品数据目录、使用真实 Key 或调用收费模型。最后实例为 `127.0.0.1:8775`，数据库位于 `.tmp/takeover-browser-verified-20261007`。

最后一批入口验收使用 10-07 构建，顶栏已显示“待确认”。早期保存/恢复截图仍显示修改前的 Canon 标题，其保存控制逻辑相同。本报告不将本机响应桩输出当作文笔、诊断质量或实际费用证据。

## 已完成的真实操作

| 场景 | 操作与结果 | 证据 |
| --- | --- | --- |
| 本机免 Key、未同意云端 | 新浏览器配置中没有接受云端告知；全部 Provider 指向本机桩且 Key 引用为空。最新构建可发送助手消息并收到桩返回，旧构建的云端误拦消失。 | `.tmp/output/playwright/takeover-local-chat.png`、`.tmp/takeover-after-slow.log` 中的实际对话 |
| 慢保存前置 | 将草稿 PUT 保持未返回后点击顶栏确认入口。等待期间确认页不打开、prepare-commit 请求为 0；放行保存后可打开确认页并读取清单，HTTP 200，且说明审稿后改稿不能沿用旧事实。 | `.tmp/takeover-slow-save.log`；`takeover-slow-save-wait.png`、`takeover-slow-save-ready.png` |
| 保存失败保护 | 对草稿 PUT 返回 503；顶栏确认入口被阻止，prepare-commit 为 0，编辑器仍保留刚输入正文，界面明确显示“保存失败，内容仍在”。撤掉故障后可正常保存。 | `.tmp/takeover-failed-save.log`；`takeover-failed-save.png`（已视觉核对） |
| 整库恢复刷新 | 在 UI 保存基线并建还原点；改标题与正文后执行确认恢复。真实 restore 返回 200，随后重新 GET 项目/就绪状态，界面清空当前项目与章节，避免继续编辑旧缓存；重新选择后标题和正文准确回到基线。 | `.tmp/takeover-verified-requests.log` 第 43–45 个请求；`.tmp/takeover-verified-restored-content.log`；`takeover-restore-refreshed.png` |
| 预览章作用范围 | 保持第 2 章为编辑章，单击第 1 章进入预览。正文标明第 1 章预览，助手引用与作用范围改为第 1 章，审阅显示对应预览稿内容；退出预览回到第 2 章编辑稿。 | `.tmp/takeover-preview.log`、`.tmp/takeover-preview-review.log`；`takeover-preview-review.png` |
| 文风诊断错误与成功 | 通用桩返回不存在于正文的引用时，后端 422 并显示中文错误。临时桩随后返回逐字匹配当前稿的结构，真实接口 200，界面展示原文、问题、建议、模型、token 与稿件 hash。 | `.tmp/takeover-style-result.log`、`.tmp/takeover-style-success.log`、`.tmp/takeover-style-success-ui.log` |
| 文风报告失效提示 | 诊断成功后手动修改草稿，报告立即改为“稿件已变化，请重新诊断；以下为旧稿建议”。 | `.tmp/takeover-style-stale-ui.log`；`takeover-style-stale.png` |
| 重点打磨入口 | 选中正文后展开重点打磨；目标可以从“叙事节奏”切为“减少重复表达”，补充要求可填，生成按钮可用；页面明确结果进入修改对比、由作者接受/拒绝。 | `.tmp/takeover-polish-open.log`、`.tmp/takeover-polish-goals.log`；`takeover-polish-goals.png` |
| 作品隐藏与恢复 | 在 UI 新建无任务的临时空作品，整理页隐藏后显示“已隐藏”并提供恢复按钮；恢复后标签恢复原样，两次 visibility PUT 都为 200。 | `.tmp/takeover-project-visibility.log`、`.tmp/takeover-final-requests.log`；`takeover-project-hidden.png`、`takeover-project-restored.png` |

截图统一在 `.tmp/output/playwright/`，操作脚本与原始日志保留于 `.tmp/takeover-*`。
Playwright 原始快照与控制台日志已移入 `.tmp/takeover-playwright-cli/`。本次创建的浏览器会话已关闭，8773/8774/8775 三个隔离后端均已停止；临时数据库、还原点与日志全部保留。

## 复现过程中的两个夹具问题

最早实例启动后迁移 062 在开发中改变，恢复时被迁移 checksum 守卫拒绝；保护副本保留且错误明确给出路径。该实例废弃后，以最终迁移重新创建隔离库。

第二个实例沿用了旧审查启动脚本的 SQLite 上下文写法：`with sqlite3.connect()` 不自动关闭连接，模块变量持有句柄导致 Windows 拒绝替换。临时脚本补显式 close 后，第三个实例完成真实恢复。两次失败都未用于宣称生产恢复缺陷。最终恢复会清空当前选择，旧脚本等待原编辑器自动出现曾超时；重新选择并读取基线后验证通过。

## 没有宣称完成的范围

重点打磨完整生成、逐项接受/拒绝及卷改名、章节移动已在下面的补验完成。没有用真实模型评价文风诊断；临时桩仅验证协议和呈现。前轮没有展开审阅抽屉重验刷新，本轮已补保存后的真实 HTTP 刷新；已审→未审转换见独立 `2026-10-07-review-refresh.md` 的传输桩回归。前轮恢复浏览器证明项目/正文/标题缓存不再沿用；完整模型配置恢复后来由 `test_restore_model_configuration.py` 的真实 API 回归完成，不属于浏览器逐字段操作。

启动 Vite 代理的组合命令曾被自动审批拒绝，工具未提供具体原因；随后使用 `web_main` 正常注入令牌的入口完成验收，没有绕过拒绝去读取或转发令牌。

## 10-07 重点打磨和目录完整补验

使用全新 `.tmp/browser-polish-complete-20261007` 库、`127.0.0.1:8776` 和专用本机结构化响应桩，种子通过生产 HTTP API 创建。脚本 `scripts/e2e/browser_polish_directory_server.py` 只接受不存在的 `.tmp` 直接子目录，不清理或复用真实数据。

选区前后分别为“前文保护：沈砚站在渡口。”与“后文保护：铜印仍在他的口袋里。”，选区为“他跑得很快，后面的人追不上。”。通过真实键盘选择第二行，生成后修订记录显示偏移 13–27、完整选区的删除/新增对比，仅将“很快”替换为“飞快”。预览不改草稿；第一次填写拒绝原因并拒绝，编辑器和 HTTP 读取的正文都与原稿逐字相等。第二次重新生成并应用，编辑器与持久化正文均准确等于预期全文，选区外逐字不变。

随后在首页整理界面将“原始卷”改为“验收改名卷”，把该章移到“目标卷”。两个真实请求均为 200；源卷章节列表为空，目标卷含原章节 ID；章号、标题、正文保持不变。重新打开编辑器，左侧目录展示新卷名和正确章节归属。

证据截图：`.tmp/output/playwright/polish-diff-preview.png`、`polish-accepted.png`、`polish-directory-moved.png`。可重复完整流程：`scripts/e2e/browser_polish_directory.js`，通过 Playwright CLI 的 `run-code --filename` 执行。

第二次在全新 `.tmp/browser-polish-replay-20261007` / 8777 上用最新构建重放，真实点击新增“查看修改对比”直接进入差异页，拒绝、再生成接受、目录整理均再次完成。最终 HTTP 记录一个本轮拒绝补丁和一个应用补丁，正文逐字匹配预期，顶栏与目录均显示第 2 卷。证据 `.tmp/polish-replay-verified.log`、`polish-replay-final.png`。CLI 遇原生拒绝原因对话框可能先返回 modal 状态，脚本中 `page.once('dialog')` 接受后会继续；完成结果也写入浏览器临时 `window.__NOVEL_OS_E2E_RESULT__`，仅为测试结果标记，不改变应用数据。

四个审阅抽屉（本章审校意见、审稿来源与历史视角、文风规则与统计、状态矩阵）均真实展开后手动改稿保存。`polish-final-requests.log` 第 236 项为草稿 PUT 200，随后 237–241 项重新读取 findings、review、ai-style、finding-matrix，全部 200；界面摘要显示尚未审校，三个审稿面板明确当前稿未完成，文风规则不把旧记录当作当前稿通过。此样本原本未完成综合审稿，所以不将它宣称为已审→未审浏览器验证。截图 `polish-review-refresh.png`，文本 `.tmp/polish-review-refresh-result.log`。最新构建日志 `.tmp/polish-latest-build.log`（通过，保留现有分包体积提示）。

最终文案版重新构建退出码 0，真实浏览器确认“重点打磨”“未改正式正文与设定”“打开正文与设定确认”，技术详情默认折叠且正文不展示原始来源 ID；已直接视觉核对 `.tmp/output/playwright/polish-final-copy.png`，机器断言记录 `.tmp/polish-final-copy.log`。8776/8777 隔离服务及本轮浏览器会话均已关闭，端口不再监听；本轮 Playwright 快照移入 `.tmp/polish-playwright-cli-20261007/`，隔离数据库和证据保留。

## 执行中离开页面的补查（源码与组件回归）

以下不宣称已在浏览器逐个操作通过：

- 设定导入：`SettingImportPanel.tsx` 的卸载清理同时设置 `aliveRef=false`、`stopRef=true`，当前请求完成后立即退出，不再继续下一块或回调旧页面。`SettingImportPanel.test.tsx` 已有停止后不再发 run、从历史恢复会话不启动模型调用的回归；这些覆盖循环中断与恢复机制，尚非真实离开页面验收。
- 归档：普通导入完成后只调用 `onProjectsChanged` 刷新列表，不自动切换项目。整库恢复在 `OverlayRouter` 用共享 `beginBusy/endBusy` 包裹；原有 `ArchivePanel.test.tsx` 覆盖先保存、先创建安全备份、再恢复和刷新缓存的顺序。此前浏览器已操作真实恢复，但没有在请求中途导航离开。
- 冷启动：源码发现创建请求晚到后无卸载守卫地调用 `onCreated`，会抢走后来选择的项目。现改为成功落库总调用独立 `onProjectsChanged`，只有向导仍挂载才调用 `onCreated` 切项目；卷纲响应也不再更新卸载后的页面。新增延迟 Promise + unmount 组件回归证明只刷新列表、不抢选择，正常成功仅刷新一次。`ColdstartWizard.test.tsx` 本轮 **17 passed**，日志 `.tmp/coldstart-leave-test.log`。
