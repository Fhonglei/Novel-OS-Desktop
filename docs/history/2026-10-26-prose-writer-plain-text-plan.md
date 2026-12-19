# 正文写手：整章纯文本输出、按需申请输出额度与截断续写

日期：2026-10-26。状态：已实施，未提交，待作者用新模型实测（实施结果见文末）。
本文件原是交给新会话的完整任务说明。

## 背景

整章正文是一次调用写完的，但真实模型验收一直卡在这一步（见同目录
`2026-10-08-workspace-agent-progress.md`）：思考 Token 吃满 8192 的输出额度，
正文 JSON 被截断后整次作废；有的服务商拒绝 JSON Schema；关掉思考的模型又把
整章压成梗概。作者会换用输出上限更高的模型，**整章一次写完的方式保持不变**，
本任务要去掉妨碍它的四个结构问题。

不要改成按场景分段生成；分段只在本任务之外作为未来兜底方案讨论。

## 开工前必读

- 根目录 `CLAUDE.md`（D 盘环境、串行测试、架构红线、中文注释、不得硬编码模型）。
- `backend/agents/prose_writer.py`、`backend/agents/base.py`（`run`、`_output_tokens`、
  `_worth_retrying`、`_charge`）、`backend/prompts/prose_writer/`（`meta.yaml`、`v1.md`、
  `v1_continue.md`）、`backend/prompt_versions.py`、`backend/providers/base.py`、
  `backend/providers/litellm_provider.py`（`complete`、`_parse_response`、
  `_empty_response_message`）、`backend/providers/stream_completion.py`、
  `backend/workflows/nodes.py` 的 `write_prose`、`backend/utils/tokens.py`。
- 当前分支 `feat/agentic-tool-loop`，开工时工作区应是干净的；先 `git status` 确认。

## 已核实的现状（以代码为准，若不符先更新本节再动手）

1. `prose_writer.py` 的 `_execute` 以 `self._output_tokens(8192)` 申请输出；
   `base.py` 的 `_output_tokens` 取 `min(偏好值, 模型声明上限)`，模型未填上限时原样用偏好值。
   结果：模型上限再高，写手也只申请 8192。
2. 写手带 `response_schema=ProseDraft` 要求 JSON；`v1.md` 要求填 `content/word_count/paragraph_count`。
   程序在本地按 `content` 复核字数与段落（约第 405–418 行），模型自报的数字从未被采用。
3. 非流式路径：截断时 `CompletionResponse` 正常返回，`raw_meta["finish_reason"] == "length"`，
   正文保留在 `text`。流式汇总路径分两种（2026-10-26 开工时用合成 SSE 实测核对，原稿此处
   把两者写成一样，已更正）：
   - `OpenAIStreamEvidence.verified_usage` 在 `finish_reason` 不是 stop/tool_calls/function_call
     时抛 `ProviderError(INVALID_RESPONSE, finish_reason=...)`，**已生成的正文被丢弃**，
     只保留核实过的用量。
   - `AnthropicStreamEvidence.verified_usage` **不看** stop_reason：`max_tokens` 截断照常返回
     `CompletionResponse`，`raw_meta["finish_reason"] == "length"`，与非流式同形。写手按
     `raw_meta` 判截断即可覆盖它；该路径带工具调用时的截断是否会被执行不在本任务范围，
     只在交付时列为遗留风险。
   - 非流式空正文：`_parse_response` 在取用量**之前**抛 `EMPTY_RESPONSE`，这次调用的
     用量被丢掉（不进 `_charge`）。思考吃满额度正是这条路。
7. 生成预检 `ChapterReadinessGate` 只有 `assert_ready_for(agent_ids)`，不暴露模型输出上限；
   `ModelResolver.resolve()` 的 `resolved_model.max_output_tokens` 可取到。
4. `base.py` 的 `_worth_retrying` 对 `finish_reason == "length"` 不重试——这是对的，保留。
5. `v1_continue.md` 是编辑器「光标续写」用的（`agents/prose_continuer.py`，usage=`continue`），
   要求 JSON 且禁止收尾，**不能**用于整章截断续写，也不要改它。
6. `prompt_versions.VERSION_PATTERN` 允许 `v2` 这类版本名；`.md` 模板运行时现读，
   直接改 `v1.md` 会影响正在跑的任务。

## 要做的四件事

### 1. 输出额度按目标字数计算

- 有目标字数时：用目标上限字数（目标 ×（1+容差））按 `utils/tokens.py` 的中文估算口径
  换算成正文 Token，加适当余量，再加一份**命名常量**表示的思考预留，作为偏好值传给
  `_output_tokens`。系数从现有估算器推出并在注释里写明来源，不要拍脑袋写 1.6。
- 无目标字数时：保持现在的 8192 偏好，不改变行为。
- 模型声明了上限且**小于正文本身所需**（不含思考预留）：在发请求**之前**失败，
  不重试，中文提示写明目标字数、估算所需、模型上限，以及可做的事（换上限更高的模型、
  调低本章目标字数）。上限够正文但不够正文+预留：照常发请求并记一条日志，不拦。
- 这道检查也应进生成任务启动前的预检（在 `services/chapter_operations_service.py`
  找现有预检入口），避免先付规划的钱、写正文时才失败；Agent 内的检查保留作最后一道。
- 不得在代码里出现真实模型名，不得猜测模型上限。

### 2. 正文改为纯文本输出

- 新建 `prompts/prose_writer/v2.md`：内容沿用 v1 的创作规则，删掉 JSON 输出、Schema、
  `word_count/paragraph_count` 相关段落与 JSON 示例，改为「只输出正文本身，不加标题、
  说明、代码块或任何包装」。在 `meta.yaml` 增加 v2 条目并把 `current_version` 设为 v2。
  **不修改 v1.md。**
- 输出模式按**实际生效的模板版本**决定：v2 走纯文本，v1 保留原 JSON 解析路径——作者
  可能在 Prompt 编辑器或 Agent 定制里固定了 v1，不能因此坏掉。两条路径都要有测试。
- 纯文本路径：请求不带 `response_schema`；拿到响应后**先** `_charge`（架构守卫强制）；
  去掉模型误加的代码块围栏；空文本按空响应处理；由本地组装 `ProseDraft`
  （字数、段落沿用现有统计与目标范围核对）。
- **不要对正文做 `.strip()`**：`\u3000` 是空白字符，会删掉首段全角缩进（此前修过，见
  `test_prose_whitespace.py`）。只去掉首尾的换行与半角空格，保留行首全角空格。
- 检查 `BaseAgent.run` 重试时追加的格式提醒：纯文本路径重试时不能再要求输出 JSON。
- 若模型仍整段返回 `{"content": ...}` 形式的 JSON，可识别后取 `content`，但不要为此
  放宽其他校验。
- 写手 Fake/桩响应会受影响：`scripts/e2e/write_chapter.py`（CI 的 e2e-stub 会跑）、
  `scripts/e2e/workspace_assistant_deterministic.py`，以及 `backend/tests` 里构造
  `word_count/paragraph_count` 写手响应的用例。按实际用途逐个改，不要靠跳过或删断言通过。

### 3. 思考控制保持为用户配置

- 不在代码里自动加 `reasoning_effort`、`thinking` 等参数；它们由作者在写手绑定的模型配置
  「额外请求体参数」里填（原则 15、16）。
- 截断或空正文的错误文案里，若用量里确实有思考 Token 数，就写出思考与正文各占多少，
  并提示可在模型配置里降低思考；没有该数据时不要估算。
- 在面向作者的文档（模型配置或写作流程相关的现有文档）补一段：写手模型建议降低思考，
  并说明这会影响文笔、需作者实读判断。

### 4. 截断时从断点续写

- Provider：流式汇总在 `finish_reason == "length"`、**没有工具调用**、有正文时，抛出的
  `ProviderError` 要带上已生成的正文（例如新增 `partial_text` 属性）和核实过的用量。
  有工具调用时行为不变——执行助手依赖「截断的工具调用不执行」。不要把截断改成成功返回。
- 写手（仅纯文本路径）：拿到截断正文（非流式看 `raw_meta`，流式看 `partial_text`）后，
  去掉最后一个不完整的段落；只有一段时截到最后一个句末标点（。！？…」』）。然后以多轮
  消息续写：原提示 → assistant 已保留的正文 → user「从断点接着写完本章，不重复前文，
  按蓝图完成剩余场景与章末钩子」。续写指令放在模板文件或模块常量里，遵守现有 Prompt 守卫。
- 每次续写都 `_charge`，并受 `max_cost` 闸门约束；续写次数设上限（建议 2，命名常量）；
  每次申请的额度按剩余所需计算。拼接时检查续写开头是否重复了前文末尾，重复部分去掉。
- 拼接后的整章再做一次字数范围核对。用尽续写次数仍截断：明确失败、不重试、保留用量。

## 不在本任务范围

- 正文生成中实时显示到创作页（作者已选「只读预览、审批流程不变」，是下一个任务，
  依赖本任务的纯文本输出）。
- 按场景分段生成；审稿、修订、光标续写、摘要等其他 Agent；人审、提交与 Canon 写入流程。
- 真实模型调用。不要发付费请求，作者会自己用新模型实测。

## 验证

在当前 PowerShell 点号引入 `. D:\Novel-OS-Desktop\scripts\dev-env.ps1`；Python 用
`backend\.venv\Scripts\python.exe`；pytest 串行，不用 `-n`。PowerShell 5.1 下 npm 的
stderr notice 会被当成错误中断脚本，跑 npm 时改用 Git Bash 或单独一条命令。

新增或更新的测试至少覆盖：

- 额度：有/无目标字数、模型上限未填、上限不够正文时请求前失败（断言没有发出请求）。
- 纯文本：v2 不带 `response_schema`；v1 仍走 JSON；首段全角缩进保留；代码块围栏被去掉；
  重试提醒不要求 JSON；解析失败前已 `_charge`。
- 截断续写：非流式与流式两条路径；不完整段落被丢弃；重复开头被去掉；续写上限耗尽后失败；
  每次续写都计费；有工具调用的截断仍被拒绝。
- 断言**线上真正收到的请求体**（`max_tokens`、无 `response_format`、多轮消息内容），
  不要只断言 state。

最后跑：相关专项 → 后端全量（约 20 分钟，可后台）→ `scripts/e2e/write_chapter.py`
桩模式 → `git diff --check`。前端没改动则不必跑前端。

## 交付

汇报：改了哪些文件与行为、新 prompt 版本、每组测试的真实通过/失败数量和日志位置、
仍存在的限制。测试数字必须是本次实际结果。不要自行提交或推送，等作者决定。
全部注释、错误文案与说明使用简体中文，注释写「为什么」，涉及规格处标注章节号。

## 实施结果（2026-10-26，未提交）

- 额度：`utils/prose_budget.py`。每汉字 1.3 Token（v1 正例实测 391/304=1.286 向上取），
  余量 15%，思考预留 8192；目标 3000 字、容差 20% 时申请 13574。无目标字数仍是 8192。
  上限放不下正文时写手在请求前失败，`generate_chapter` 预检经 `ModelResolver.output_limit_for` 先拦（503）。
- 纯文本：新增 `prompts/prose_writer/v2.md` 并设为默认，v1 未改。模式按本次渲染结果是否含
  Schema 判，固定 v1 或基于 v1 的版本仍走 JSON。第三次重试的严格提醒改为可覆盖钩子。
- 思考：`TokenUsage.reasoning_tokens` 只作诊断；非流式空正文现在保留用量并计费。
- 续写：流式 `ProviderError.partial_text`（仅无工具调用且用量已核实）；写手最多续写 2 次。
  `_BudgetProvider` 现在也计入带用量的失败调用。
- 桩：`stub_upstream.py`、`workspace_assistant_deterministic.py` 按 v2 输出要求认出写手；
  `write_chapter.py` 桩模型上限 4096→16384（否则会被新预检拒绝），调用计数认 `plain_prose`。

验证（日志在 `.tmp/prose-v2-logs/`）：相关专项 27 个文件 937 通过 1 失败
（`test_prompts_router` 写死默认 v1，已改为断言「默认不变」，后在全量中通过）；
后端全量 5368 通过、6 跳过、0 失败（15 分 53 秒）；`write_chapter.py` 桩模式 exit 0；
`git diff --check` 无输出。负向验证：关掉 `partial_text`、去重或额度计算后对应测试变红。

遗留风险：文笔与续写衔接只能靠真实模型实读判断；每汉字 1.3 Token 的系数待真实用量校准。

## 第二轮跟进（同日，未提交）

- 真实验收入口 `run_configured_live.py`：单次输出闸门 8192→16384，可用 `--max-output-tokens` 调；
  写进隔离库的模型上限与请求层夹取用同一个数。
- 截断的工具调用一律不交付：Anthropic 流式现在看 `stop_reason`（`max_tokens`/`refusal`/
  `pause_turn`/未知值都拒收并带核实用量），非流式 `finish_reason=length` 且带工具调用也拒收。
  纯正文截断仍正常返回或带 `partial_text`，写手照常续写。
- 字数终验改为不对称：低于下限仍作废重写；高于上限照常交付，由章节字数报告标为 too_long
  （规格 29.3 本就定为 minor）。偏短**没有**改成补写：实际失败形态是整章压成梗概，
  在章末钩子之后追加文字修不好它。
- 输出形式显式声明：meta.yaml 版本条目加 `output: json | plain_text`（v1 json、v2 plain_text），
  Prompt 编辑器新建版本从来源继承；未声明的旧版本才按渲染结果是否含 Schema 判；
  声明了未知值时请求前明确失败。
- 桩标记钉住：测试断言两个桩的 `PLAIN_PROSE_MARKER` 在 v2.md 与续写指令里都存在。
  顺带修正续写指令原先不含该标记、桩认不出续写请求的缺口。
- `.gitattributes`：`* text=auto` 与二进制声明。加入时索引已全是 LF，核对过不产生任何重写。
- 并行测试：引入 pytest-xdist 3.8.0（execnet 2.1.2），CrewAI 存储目录按 worker 分开。
  并行全量三轮（-n 4 两轮、-n 6 一轮）均 5387 通过、6 跳过、0 失败，墙钟 5:37 / 5:51 / 4:40。
  默认与 CI 仍串行。

第二轮验证：相关专项 320 + 391 通过；串行全量 5387 通过、6 跳过、0 失败（22 分 26 秒，
日志 `.tmp/prose-v2-logs/backend-full-round2.log`）；`write_chapter.py` 桩模式 exit 0。
