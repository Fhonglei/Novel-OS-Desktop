# Novel OS 网页版体验评审

评审日期：2026-09-08。对象是 `D:\Novel-OS-Desktop` 当前工作区，包含尚未提交的改动。

按“本机自用的 AI 小说创作工作台”评价，综合约 **7/10**。视觉体系和功能组织已经有成型产品的基础，交互一致性和写作数据保护仍需要优先补齐。当前最有价值的工作是把已有能力做稳、做顺。

本次启动当前源码的开发预览，实际查看首页、创作工作台、模型配置和通用设置，观察了 1280×720 与 1024×768 两种窗口。执行了页面导航、专注模式及命令面板操作，并交叉阅读源码。没有编辑书稿、修改模型配置或发起 AI 生成；没有运行自动化测试。以下明确区分已复现现象与源码风险，不评价 AI 生成质量。

## 值得保留的部分

- **以手稿为中心的三栏结构合理。** 左侧组织卷章与设定，中间写正文，右侧提供助手、审阅和上下文；相比频繁跳转独立页面，更适合连续创作。
- **视觉语言比较统一。** 深色底、细分隔线、小圆角和紫色主操作形成了稳定的工作台风格。首页、模型卡片和设置导航之间有一致性。
- **有实际功能和状态基础。** 模型配置、槽位绑定、就绪提示、版本、导出、本机持久化均有对应实现。关页提醒、多标签章节提示和乐观锁也已存在，不能把项目当成只有正常状态截图的原型。
- **窄窗口下隐藏 AI 坞的方向正确。** 在 1024 宽的工作区，AI 面板转为按需展开，正文获得了更多宽度。

## 优先处理的问题

### 1. P1：切换项目后保留另一项目的正文【已复现】

先从首页进入已有章节，再返回首页，点击另一部尚无章节的作品。顶栏和左栏变成新项目、显示“0 卷 · 0 章”，中间仍显示原项目的“第一章”和原有正文，右侧上下文也仍引用第 1 章。

这会让用户误判正在编辑哪一本书。此次仅导航，没有编辑正文；没有据此宣称数据库已经发生串写。

原因是首页项目行以空章节 ID 调用工作区入口，而入口只在章节 ID 非空时更新它。章节归属检查又只在恢复位置时执行一次。

定位：[App.tsx:136](D:/Novel-OS-Desktop/frontend/src/app/App.tsx:136)、[HomeDashboard.tsx:489](D:/Novel-OS-Desktop/frontend/src/features/home/HomeDashboard.tsx:489)。

建议把项目与章节作为一组切换状态处理：跨项目时明确清除或选择新项目的章节，并验证正文、上下文和项目归属一致。

### 2. P1：保存尚未完成时，切章保护可能提前放行【源码风险】

`flush()` 在已有保存请求进行中时直接返回成功。切章流程据此继续，新章载入又替换共用的正文缓冲区，并清掉保存期间的脏标记。

可能出问题的顺序是：A 章开始保存 → 继续输入 → 切 B 章 → B 章先载入。A 章追加的文字可能失去缓冲，原保存失败也无法再阻止离开。

另一个相关分支是单击预览：代码假定预览不会影响编辑缓冲，但预览章节实际使用同一个 `draftRef` 和加载逻辑。

定位：[useAutoSave.ts:112](D:/Novel-OS-Desktop/frontend/src/features/manuscript/useAutoSave.ts:112)、[ChapterContextProvider.tsx:164](D:/Novel-OS-Desktop/frontend/src/features/chapter/ChapterContextProvider.tsx:164)、[ChapterContextProvider.tsx:179](D:/Novel-OS-Desktop/frontend/src/features/chapter/ChapterContextProvider.tsx:179)、[ManuscriptPane.tsx:387](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx:387)。

建议让 flush 等待当前保存及后续追加内容都落盘；编辑与预览分别持有文档状态。此项没有通过输入用户书稿进行复现，需要后续在隔离数据中验证。

### 3. P1：左侧卷章列表被挤成 0 高度【已复现】

在 1280×720 的默认布局下，左侧能看到搜索框、本章相关信息和设定分类，却看不到卷章列表。

实际 DOM 测量：`.tree-pane` 高度为 0；`.tree-scroll` 高度为 0，但内容高度为 82px。章节没有消失，而是被布局裁掉。在 1024×768 下，卷章容器也只剩约 8.6px。

原因是资料区占据了高度，而卷章区域采用 `flex: 1; min-height: 0`，父容器又隐藏溢出。最重要的导航承担了全部收缩压力。

定位：[browser.css:14](D:/Novel-OS-Desktop/frontend/src/styles/browser.css:14)、[browser.css:74](D:/Novel-OS-Desktop/frontend/src/styles/browser.css:74)、[shell.css:99](D:/Novel-OS-Desktop/frontend/src/styles/shell.css:99)、[LeftRail.tsx:114](D:/Novel-OS-Desktop/frontend/src/layouts/LeftRail.tsx:114)。

建议给卷章导航保留最小可用空间，把本章相关信息和设定分类放进独立的滚动或折叠区域。单独增加树的固定最小高度，会把裁切转移到底部，需要一起调整滚动归属。

### 4. P2：章节读取失败后仍可能编辑旧内容【源码风险】

读取新章节失败时只显示错误并结束 loading，旧正文与标题仍留在缓冲区。编辑器的只读条件只包含预览和 loading，没有包含加载失败。

因此，旧内容可能留在新的章节身份下继续接受输入。不能把这种失败仅作为一条提示处理，应隔离当前显示内容与可写入的章节身份。

定位：[ManuscriptPane.tsx:398](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx:398)、[ManuscriptPane.tsx:836](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx:836)、[ManuscriptPane.tsx:1054](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx:1054)。

### 5. P2：顶栏入口会被挤走，首页和工作区响应策略不一致【已复现】

1280 宽的工作区在项目名、章节信息和状态胶囊较多时，数据统计与模型配置进入被裁切的导航区域，缺少明显的横向滚动提示。

在同样的 1024 宽窗口，工作区导航可用宽度为 376px，首页却只剩 167px，而导航内容仍需要 376px。首页错过了工作区的窄屏收缩规则。

定位：[shell.css:363](D:/Novel-OS-Desktop/frontend/src/styles/shell.css:363)、[shell.css:485](D:/Novel-OS-Desktop/frontend/src/styles/shell.css:485)、[useNarrowViewport.ts:23](D:/Novel-OS-Desktop/frontend/src/hooks/useNarrowViewport.ts:23)、[App.tsx:173](D:/Novel-OS-Desktop/frontend/src/app/App.tsx:173)。

建议统一两种页面的顶栏规则；限制项目名与章节名宽度，把低频状态收进菜单，导航放不下时显示明确的“更多”。

### 6. P2：保存和待办提示的含义不一致【已观察，并核查源码】

已加载的章节没有经过编辑，顶部写“尚未保存”，底部同时写“与已保存内容一致”。顶部实际把“本次没有保存时间”当成了“尚未保存”。对于写作软件，这种表述会让人怀疑书稿是否安全。

定位：[ManuscriptPane.tsx:727](D:/Novel-OS-Desktop/frontend/src/features/manuscript/ManuscriptPane.tsx:727)、[StatusLine.tsx:61](D:/Novel-OS-Desktop/frontend/src/layouts/StatusLine.tsx:61)。建议两处复用同一套状态文案，并区分“没有改动”“等待保存”“保存中”“已保存”“保存失败”。

另外，顶栏“Canon 1”与首页“没有待处理项”可以同时出现。源码确认，前者统计全部项目，后者的 Canon 待办只统计首页主卡片对应项目，所以不能直接判为计数错误。但界面没有标明范围，而且点击全局 Canon 计数只进入当前项目的处理页，未定位到实际待办所在项目。

定位：[useTopBarStats.ts:66](D:/Novel-OS-Desktop/frontend/src/hooks/useTopBarStats.ts:66)、[TopBar.tsx:439](D:/Novel-OS-Desktop/frontend/src/layouts/TopBar.tsx:439)、[HomeDashboard.tsx:551](D:/Novel-OS-Desktop/frontend/src/features/home/HomeDashboard.tsx:551)、[OverlayRouter.tsx:284](D:/Novel-OS-Desktop/frontend/src/layouts/OverlayRouter.tsx:284)。建议统一统计与点击入口的范围，或明确写出“全部项目”“本项目”。

### 7. P2：专注模式和覆盖层缺少完整的退出体验【已复现】

进入专注模式后，顶栏、侧栏和状态栏都隐藏了，但手稿中没有可见的退出按钮。原来用于进入专注模式的按钮也被隐藏，只能靠快捷键或命令面板返回。

定位：[StatusLine.tsx:139](D:/Novel-OS-Desktop/frontend/src/layouts/StatusLine.tsx:139)、[shell.css:57](D:/Novel-OS-Desktop/frontend/src/styles/shell.css:57)。建议保留一个轻量的“退出专注”入口，并支持 Escape。

在设置页按 Ctrl+K 打开命令面板，再按一次 Escape，命令面板和底下的设置页同时关闭。事件冒泡与覆盖层全局 Escape 处理没有按层级隔离。源码还显示模态焦点没有形成完整闭环。

定位：[CommandPalette.tsx:72](D:/Novel-OS-Desktop/frontend/src/layouts/CommandPalette.tsx:72)、[OverlayHost.tsx:118](D:/Novel-OS-Desktop/frontend/src/layouts/OverlayHost.tsx:118)。建议一次只关闭最上层，并补上焦点圈定及关闭后的焦点恢复。

### 8. P2：设置页暴露了过多开发中的入口和工程文案【已观察】

通用设置中，启动页面、停止生成确认等项仍禁用；模型验真明确标为未做。诚实标注状态是优点，但大量不可用项占据正式导航，会让人高估可用范围，又在进入后失望。

用户界面还直接显示“缺一处偏好存储，还没接”“要后端……”“本轮 503 故障的根因”等开发记录。它们适合留在工程文档里。模型 ID 等必要技术信息可以保留，但应给面向使用者的短说明。

定位：[GeneralSettingsPanel.tsx:288](D:/Novel-OS-Desktop/frontend/src/features/settings/GeneralSettingsPanel.tsx:288)、[GeneralSettingsPanel.tsx:336](D:/Novel-OS-Desktop/frontend/src/features/settings/GeneralSettingsPanel.tsx:336)、[ModelSection.tsx:538](D:/Novel-OS-Desktop/frontend/src/features/settings/ModelSection.tsx:538)、[modelCenterPages.ts:65](D:/Novel-OS-Desktop/frontend/src/features/settings/modelCenterPages.ts:65)。

建议正式设置优先展示可用能力，把计划中的功能集中放到“即将支持”，并清理规格编号、修复历史及面向开发者的说明。

## 视觉与信息层级建议

- 保留整体配色、三栏组织与模型中心的统一样式，不需要重新推翻设计。
- 压缩正文上方重复的卷章信息、标题区留白和多层工具栏。当前 720px 高窗口里，正文第一行约在 y=380px 才开始，可用于连续阅读的首屏空间偏少。
- 左栏优先保证卷章，其次才是本章相关资料与设定分类；空资料提示可以汇总，避免三块空态长期占据导航空间。
- 首页主标题、当前项目卡片和顶栏多次重复项目身份，可以精简为“继续创作＋本项目待办＋最近项目”。推荐项目与当前选择项目应使用不同名称，避免将推荐卡片也称为“当前项目”。
- 减少常驻的小字说明和状态胶囊。把详细原因放到用户需要它的位置，同时保留关键失败的可执行提示。

## 建议的实施顺序

1. 修复跨项目章节归属、保存中切章、预览缓冲与加载失败后的编辑边界。
2. 修复左栏高度分配，统一首页和工作区顶栏的响应策略。
3. 统一保存与待办状态，补齐专注和覆盖层的退出体验。
4. 收敛未完成入口，清理工程文案，压缩正文上方的工具占位。

本次只新增评审文档，没有修改业务代码或书稿。上述分数是针对当前界面与操作体验的主观评价，不代表 AI 写作质量或完整生成流程的通过率。
