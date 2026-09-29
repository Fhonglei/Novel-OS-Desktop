# 网页验收工具

本工具区分实际主题、布局测量、可见文字对比度采样和业务写入结果。截图不能替代结果回读，列表切换也不能替代详情或编辑验收。

先在当前 PowerShell 点号引入 `scripts/dev-env.ps1`。工具默认使用本轮 `.tmp/ui-completion-20260912` 中的独立状态文件与 Playwright 1.58.2；也可显式指定：

```powershell
$env:UI_REVIEW_STATE = 'D:/Novel-OS-Desktop/.tmp/自己的隔离环境/qa-state.json'
$env:PLAYWRIGHT_MODULE = 'D:/Novel-OS-Desktop/.tmp/自己的工具目录/node_modules/playwright/index.mjs'
node .tmp/ui-scale-20260912/measure-cdp.mjs
```

状态文件需要 `runtime`、`frontend`、`projectId`、`chapterId`。入口只接受本仓库 `.tmp` 下的运行数据与回环地址，拒绝 8760。服务必须事先启动，验收入口不会替用户配置真实服务商。

- `measure-cdp.mjs`、`contrast-all.mjs`：1366×768、1024×768 的工作区深浅主题采样。
- `verify2.mjs`：相同尺寸与主题下的设定分类列表采样。它仍不是完整人物关系／编辑流程，完整操作证据单独记录在本轮 `functional` 目录。
- `browser-probe.mjs`：每次截图前断言实际主题和 computed style；通过原背景与浏览器绘制色块截图测量文本色差，保留透明度、渐变及实际遮挡。

`contrastChecked: false` 明确表示该截图没有做对比度检查，不能根据空 `failures` 数组声称通过。开启时也只覆盖视口内实际采到的文字节点；输入框值、复杂背景裁字、控件边界与焦点需要相应的操作或专项检查，不能外推为全站达标。采样期间节点脱离或移动会重试，持续不稳定则失败。

本轮功能脚本、模型桩和运行状态均位于 `.tmp/ui-completion-20260912`，最终交付记录见 `docs/history/ui-function-completion-20260912.md`。前端已按用户最新要求恢复原样式，因此不能把撤销前的改版截图当成当前版本。
