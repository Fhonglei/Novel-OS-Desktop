# 摘要证据与连续性核对验收记录

日期：2026-10-07。本记录对应这轮摘要证据、前情修复、综合审稿引用、状态链与正文坐标改动。下面分别记录程序回归、真实短文审稿和浏览器验收。此前两章真实流程只提供问题背景，其调用量、通过数和稿件表现不计入本轮结果。

## 要解决的问题

自由摘要即使附有引文，也可能把角色猜测写成客观事实，或在压缩中省去否定、时间与物品归属。后续章节若继续使用这样的摘要，错误会累积。另一个已观察到的问题是：同一物品埋藏多年、期间未取出，却又被写成这些年反复拿着查看，审稿没有指出冲突。

本轮分别处理“哪些文字允许进入记忆”和“怎样提示及核对连续性”，并保留作者判断。引文能定位只证明文字出处；模型是否正确理解、是否漏掉重要线索，需要单独评测。

## 摘要与上下文的改变

摘要 Agent 的 v2 提示在同一次响应中返回展示摘要、要点和 1–8 条原文证据，不增加一个默认验证模型调用。提交后路径要求证据逐字匹配当前已提交正文，不能模糊补字或替换标点。常规证据须保留完整段落；超过 2400 字符的长段落可选完整句子，代码补入相邻句作为上下文。重复原句须有准确位置；重叠、越界或总长超过 2400 字符的证据会被拒绝。长度限制意味着可能无法覆盖一章所有事实。

展示用 `summary/key_points` 不进入供后续写作使用的摘要记忆；记忆文本由已核对摘录和字符位置构成，并明确提示人物猜测、传闻、否定仍按原意理解。保留完整段落也无法保证段外上下文完整，更不能证明摘要选择覆盖了全部关键事件。

迁移 `063_chapter_summary_evidence.sql` 新建证据旁表，记录正文哈希、展示摘要哈希、摘录、证据 JSON、核验版本与时间。`StateManager.save_chapter_summary` 在同一事务中核对当前正文版本、保存摘要与证据；生成过程中正文已变化时拒绝写入。没有证据的旧调用只保存展示文本，不沿用旧核验结果。

后续读取会重新核对正文及摘要哈希、引文和记忆文本。滚动章节摘要、卷级记忆、语义检索摘要及聊天查询使用这条读取边界。卷级记忆只组合有效章节摘录，按完整章节条目裁剪；历史 `volumes.summary` 不能直接绕过核验。向量索引重建会移除缺少有效证据的旧摘要条目，不将自由摘要重新编码成可信记忆。

缓存指纹包含摘要证据和正文内容，不能只靠更新时间；工作流恢复时也会拒绝旧版摘要规则或已过期的证据包。原有上下文报告仍保留历史快照，不将重建后的内容伪装成本次生成当时使用的内容。

## 旧摘要逐章重建

迁移不为历史摘要补造证据，也不自动重跑全书。旧展示摘要保留，但在缺少有效证据时不参与后续摘要记忆。

1. 在「模型与设置 → 记忆系统」确认摘要模型已配置；使用本机模型时，先启动对应服务。核验已有证据本身不调用模型。
2. 打开当前章节的上下文报告，点击「检查前情摘要」。只读列表按页核验当前章之前的已提交章节，界面每页 10 章（接口最多 50 章），不在打开报告时扫描全书或调用模型。
3. 对「尚无摘要」「尚未核验原文」或「原文或摘要已变化」的章节，点击该章的「重新生成摘要」。每次只触发这一章的 `summary` 后处理任务，可能按已配置模型产生费用，不重跑其他提交后任务。
4. 等待生成及原文核验完成。有效证据重复请求会幂等返回，不再调用模型；同章任务运行中不会被另一次请求重置。失败时保留原有内容和任务错误，核对原因后再显式重试。
5. 下一次生成或重新组装上下文时使用新证据。本次报告不回写历史；已有任务若提示上下文版本或证据已变化，应重新组装后再生成。继续分页即可逐章处理更后面的前情。

草稿需先经作者确认提交，才能生成供后续章节使用的摘要。工具栏对正文/选区的临时总结仍只展示，不能替代提交后摘要重建。这里重建的是摘要证据，不等于“重建向量索引”；仅重建索引不会替旧自由摘要补上证据。

对应接口为 `GET /api/projects/{project_id}/summary-health`（可传 `before_chapter_id/offset/limit`）及 `POST /api/chapters/{chapter_id}/summary/rebuild`。应通过当前本机应用会话调用，无需把模型密钥交给前端或手工修改数据库。

## 综合审稿与事实状态核对

`reviewer_editor` 的 comprehensive 用途在本轮配置为 v4；默认 editor 用途仍独立保留。新提示按实体、时间、物品、人物知识交叉核对，要求明确矛盾给出正文/实际上下文中的两侧原句，检查合法交接、正常获知、倒叙、猜测等解释。

`ComprehensiveReviewAdapter` 会定位两侧引用，将出处写入可持久化意见。引用无效或两侧落在同一处时保留待核对意见，并将这类 blocker 降为 major。旧报告没有引用对时保留兼容，不能称为已核验。两侧引用都有效仍不证明语义上的矛盾成立，作者需要对照原文判断。

候选 `TruthEvent` 增加原句、实体提及、状态属性、变化/观察、事实语气、叙述时间域及本轮局部因果 ID。唯一原句允许代码纠正偏移；重复原句需准确区间。引用中的实体提及须能归属本作品的实体，物品、人物及具体知识对象不能混用。不确定、传闻、否定、回忆或非当前事件不作为本章新增当前事实。

事实服务先检查有效实体及因果引用，再按正文位置维护同一主体、宾语、属性和时间域的状态链，检查前后状态、同一标注时间的地点和顺叙时标。已经发生的合法状态变化会覆盖本轮比较基线，后续事件不再反复与旧开章状态比较；不会由此直接修改 Canon。旧断言缺少相同物品/知识归属或可比时间域时，明确跳过并留痕。

这些检查依赖模型提取的结构化事件，不是通用自然语言证明器。字段不衔接可能源于省略过渡、同义表述或提取错误，因此新增状态链意见保留双方证据和人工复核说明，不自动改写正文或正式设定。复杂实体指代、长距离因果及未被模型抽出的事件仍可能漏检。

## 正文修改的字符坐标

Python API 使用 Unicode 码点，CodeMirror 和浏览器使用 UTF-16 码元。本轮新增统一转换：选区、局部改写/扩写/打磨、总结和 AI 坞引用出站时转为码点；续写光标单独转换；补丁与审稿定位进入编辑器时转回 UTF-16。光标记忆、恢复和编辑器内部滚动仍使用 UTF-16。

越界和半个代理对会拒绝定位，不扩大作者选区；零宽补丁也需位置合法，不能因空串相等绕过。补丁确认仍只发送 patch_id，由后端应用正文替换。相关测试包含 emoji 与扩展汉字；这不解决模型对原句语义的误解。

## 评测与流程验收的区别

| 验证层 | 能说明什么 | 不能据此声称什么 |
| --- | --- | --- |
| 离线单测/桩流程 | 证据校验、事务、缓存、候选状态规则、接口和 UI 合同在给定样本下是否符合预期 | 真实模型能准确选证据、长篇不矛盾 |
| `continuity_eval.py validate` | 12 案例及评分器确定性契约是否有效；零模型响应 | 模型命中率或改进幅度 |
| 3 案例 × 两条提示真实评测 | 同一模型、相同短文及前文条件下，基础提示与当前审稿 Agent 的输出和误报/漏报 | 摘要检索、引用对后处理、事实服务及整条工作流端到端通过 |
| 多章真实生成与提交验收 | 指定模型在对应篇幅和轮次下的正文、摘要、检索、审稿及提交行为 | 超出所测章节数、上下文长度和模型配置的长期可靠性 |

小样本入口直接调用 `ComprehensiveReviewerAgent.run_review`，不经过 `ComprehensiveReviewAdapter` 或 `FactValidationService`；按局部片段范围返回空候选事件。它记录原始意见及人工复核字段，自动评分只是“问题类型词 + 证据/定位”初筛，不能把 findings 非空算作命中。完整方法、预算和安全配置见[连续性效果评测](../continuity-evaluation.md)。

这轮真实小样本的固定命令如下，两个配置值须由执行者填入已明确选定的隔离来源；命令不含凭据：

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe scripts/evals/continuity_eval.py live `
  --source-data-dir D:\某个隔离配置目录 `
  --model-config-id 指定模型配置ID `
  --cases buried_seal_access key_returned_normally cross_chapter_dead_horse `
  --variant both --max-calls 6 --max-output-tokens 4096
```

最多预留 6 次调用，每次实际 HTTP 请求最多 1 次；Agent、Provider 与传输重试均关闭。提前失败会停止，不为凑齐 6 次自动补发。其余 9 案例在两条路径中各自保留为未评测。只有本轮新报告中的实际调用、用量、原始意见与人工结论可以写入下表。

## 本轮验收结果

| 项目 | 当前记录 | 执行证据 |
| --- | --- | --- |
| 后端全量首轮 | 4973 passed、5 failed、6 skipped，987.28 秒；434 项警告；退出码 1 | [.tmp/grounding-backend-full.log](../../.tmp/grounding-backend-full.log)；命令为项目虚拟环境 Python 执行 `-m pytest backend/tests -q`；失败项及后续复测分开记录 |
| 全量失败项修复后的专项 | 9 文件、189 passed、2 warnings，46.78 秒；退出码 0；覆盖全部 5 个首轮失败项 | [.tmp/summary-final-verified.log](../../.tmp/summary-final-verified.log)；修复仅涉及测试与迁移/模板守卫，没有再改生产代码；未再次执行全量，不将重叠数相加 |
| 综合审稿引用与事实状态链回归 | 469 passed；退出码 0 | [.tmp/grounding-backend-facts.log](../../.tmp/grounding-backend-facts.log) |
| 摘要重建接口与异步模型入口 | 24 passed；退出码 0 | [.tmp/grounding-backend-repair.log](../../.tmp/grounding-backend-repair.log) |
| 前端全量回归 | 132 文件、2004 passed；退出码 0 | [.tmp/grounding-frontend-full-final.log](../../.tmp/grounding-frontend-full-final.log)；首轮唯一间距规范失败已修复，未放宽规范 |
| 类型检查与前端构建 | tsc 和 Vite 构建均退出码 0；保留已有大于 500 kB 产物提醒 | [.tmp/grounding-frontend-typecheck.log](../../.tmp/grounding-frontend-typecheck.log)、[构建日志](../../.tmp/grounding-frontend-build.log)；最后构建包含 Unicode 修复 |
| 评测数据及评分器离线验证 | 12 案例（7 正例、5 负例）、6 项评分器合同检查通过；零网络请求 | [.tmp/grounding-eval-validation.log](../../.tmp/grounding-eval-validation.log) |
| 3×2 真实审稿对照 | 已完成 6 次实际 HTTP 请求；baseline_v1 和 production v4 各 2 命中、0 漏报、0 误报，正常归还负例各 1 个真阴性；各仍有 9 案例未评测 | [原始报告](../../.tmp/grounding-continuity-live-20261007/report.json)；19,173 输入 / 1,897 输出 token，用量已完整返回并结束计量，成本未知 |
| 逐案例 AI 助手复核 | 已核对 3 例语义、逐字引文及位置；不是人类盲审，原报告人工复核状态保持 pending | [AI 助手复核记录](../../.tmp/grounding-continuity-live-20261007/reviewer-notes.md)；两组语义判断符合本例，但 6 个显式引用区间均错误，4 条意见均缺少修订建议 |
| 录制响应的生产引用后处理离线重放 | 普通 Python 退出码 0；6 份报告、4 条意见、8 段引用全部完成核对，6 个错误显式坐标被修正，2 个省略坐标得到定位；零网络调用 | [adapter-replay.json](../../.tmp/grounding-continuity-live-20261007/adapter-replay.json)；直接调用生产 `_ground_finding`，原 report.json 字节保持不变 |
| 人类独立/盲审 | 未执行 | 不将 AI 助手复核标成人类完成 |
| 本地桩两章完整流程 | 两章 completed，chat/tools/compact_workflow/chapter2 全通过，resources_drained=true；23 次本机桩请求，退出码 0 | [summary.json](../../.tmp/grounding-e2e-20261007/summary.json)；[日志](../../.tmp/grounding-e2e.log)；验证第一章提交后的 Canon 和正文进入第二章；额外[核对](../../.tmp/grounding-e2e-20261007/evidence-verification.json)确认第一章证据有效、10 项后处理全部完成 |
| 浏览器摘要修复 | 实际界面完成检查、单章重建；只执行一次 summary 任务；新上下文保留否定/猜测，旧虚构摘要未注入 | [落库与上下文核对](../../.tmp/grounding-browser-20261007/verification.json)、[截图](../../.tmp/grounding-browser-20261007/verified-context.jpg)；隔离库，摘要为本地替身，零网络 |
| 本轮多章真实流程 | 未额外运行；本轮付费测试仅为上面的 6 次审稿对照 | 此前真实两章结果见另一份可靠性验收记录，不能与本轮桩验收混淆 |

本次真实结果说明两个明确矛盾均被发现，正常归还没有误报；**基础提示和 v4 同分，不能宣称新版优于 baseline**。production 使用 12,747 输入 / 1,067 输出 token，baseline 使用 6,426 输入 / 830 输出 token。这是单次、短文本、同模型的小样本对照，不代表原始长章节或整本小说的表现。

后端全量后的 5 项修复分别是：按实际 101 token 基准及单条 18 token 的临界预算测试语义裁剪；从数据库取详细卷摘要裁剪记录，而非把 Adapter 的 `list[str]` 简写当对象；将新增迁移 063 显式纳入清单及幂等检查；只允许 summarizer v2 在 INPUT 中用唯一成对边界包住原文，并补反例守卫；将旧的无证据摘要索引夹具改成经 State Manager 保存的真实证据。未放松“无证据摘要禁止注入”和“高优先级资料先保留”的断言。中途一次专项仍有 1 项测试误读数据类型，日志保留在 `.tmp/summary-final-focused.log`；最后同范围 189 项全部通过。

最后专项命令（先点号加载 `scripts/dev-env.ps1`，在 `backend` 执行）：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_context_semantic_slot.py tests/test_generation_budget.py tests/test_prompt_placeholder_scope.py tests/test_summary_evidence.py tests/test_stub_summary_evidence.py tests/test_chapter_summary.py tests/test_summary_repair.py tests/test_vector_chapter_bound.py tests/test_phase9_architecture_guards.py --basetemp=D:\Novel-OS-Desktop\.tmp\pytest-summary-final-verified-20261007
```

AI 助手逐字复核确认 8 段引用都唯一存在于给定原文，但 6 个显式 `evidence_pair.source_span` 全部错误，另 2 个 context 引用未填位置。baseline 两条顶层问题区间越界；production 两条区间合法但覆盖整段。四条正例意见的 `suggestion` 均为 null；命中分数未覆盖建议质量。

随后对录制响应另做零网络后处理重放：真实 `ComprehensiveReviewAdapter._ground_finding` 成功按唯一原句纠正全部坐标，两组铁牌意见最终范围为 [48,77)，坐骑 baseline 为 [12,52)、production 为 [12,45)，均与最终正文引用完全一致。两侧坐标写入 evidence，严重度保持 blocker，并附“只证明文字出处、仍需作者核对”的提示。这是离线重放结果，不是另一次真实端到端运行，也未证明意见落库或状态链完成。

填写后续结果时保留未评测、失败和未知费用；专项与全量可能重叠，测试数不能简单相加。小样本审稿命中不能替代摘要证据生成、前文检索、事实链及长篇工作流的真实验收，不能写成“连续性问题已解决”。本记录未确认或操作作者的真实小说数据目录。

## 仍需观察的边界

- 本轮本机桩流程仍出现 LiteLLM `LoggingWorker` 退出时任务清理告警。流程及业务资源收敛检查通过，但该依赖后台协程告警尚未修复。
- 全量警告还包含既有依赖弃用提示及测试数据库/文件的 ResourceWarning；没有把警告数量当成已修复结果。
- 真实模型的新摘要证据输出尚未在本轮重新跑整章验收；不能用本地替身成功替代这一结论。
- 样本数量、篇幅和重复轮数不足以评估百章写作稳定性，且本次新提示输入开销大于基线。后续应优先扩大带负例的录制回归，再用有界预算验证真实长文。
- 未执行 Windows 安装包重建和安装态验证；本轮验收对象为当前源码与新构建的浏览器模式。

本轮浏览器控制台未发现 warn/error；临时浏览器页和自建服务均已关闭，60728 端口无监听。所有修改保留在工作区，没有提交 Git，没有更改作者的真实小说数据。
