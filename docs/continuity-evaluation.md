# 连续性效果评测

这个入口用于回答“综合审稿是否发现已知连续性问题，会不会把合理变化误报”。流程成功、接口返回正常或 `findings` 非空都不算质量通过。

案例位于 `scripts/evals/continuity_cases.json`，共 12 个：7 个明确矛盾和 5 个负例。包括真实试写漏检的匿名等价案例：同一枚物品埋藏七年、从未取出，却又在这七年每晚拿着翻看。其他案例覆盖前文存亡、人物知识、唯一物品、时间顺序、资源数量与身体状态。负例覆盖物品归还、正常获知、猜测、倒叙和有依据的恢复。

## 默认离线校验

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe scripts/evals/continuity_eval.py
```

默认检查案例格式、ID、期望问题类型及正文证据锚点，并用合成意见检查评分器的 6 项确定性契约。不会读取模型配置、解密凭据或联网，输出 `model_quality: not_evaluated`；合成意见不进入模型成绩。评分器单元测试同样只验证评分逻辑，不能拿测试通过率宣称模型表现。

## 明确开启真实评测

先准备已验证的隔离配置目录，包含 `novel_os.db` 与当前 Windows 用户可解密的 `secrets`。必须明确选择来源和模型 ID；入口不会自行使用真实小说库，也不迁移源库。凭据仅通过本机 `SecretStore` 解密后交给生产 Provider，不放入命令行、环境变量或报告。

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe scripts/evals/continuity_eval.py live `
  --source-data-dir D:\某个隔离配置目录 `
  --model-config-id 指定模型配置ID `
  --cases buried_seal_access key_returned_normally cross_chapter_dead_horse `
  --variant both --max-calls 6 --max-output-tokens 4096
```

上述命令显式固定 3 个不同案例：真实漏检等价问题、正常钥匙归还、前章死亡坐骑再次出现。`both` 按每个案例先 baseline 后 production 执行，最多预留 6 个调用名额；若提前失败，实际请求会少于 6，不补跑、不自动续跑。重复或未知案例 ID 会被拒绝。未选中的另外 9 个案例，在每条路径中都保留为未评测。

全部案例须显式列出 ID 并增加预算，CLI 硬上限 24 个调用名额。每次默认输出上限 4096 token，CLI 允许最多 8192；当前两条路径的实际请求上限为 CLI 限额、模型声明上限及 Agent 偏好 6144 三者的最小值。Provider 超时配置为 120 秒。两条路径都走项目 `LiteLLMProvider` 及同一个报告 Schema、温度和输出限制。这些限制控制调用次数及请求参数，不是金额硬上限，也不保证上游计费规则。

- `baseline`：固定、简短、独立版本的 `baseline_v1.md` 连续性检查提示。
- `production`：直接调用当前 `ComprehensiveReviewerAgent.run_review`，运行时选择 `reviewer_editor` 的 `comprehensive` 生效版本，不能只看默认用途的 `current_version`。本轮实现将 comprehensive 设为 v4，实际报告仍以运行时版本及哈希为准。案例按局部片段送审，避免把缺少完整章节的篇幅、钩子评价混入本评测。
- `both`：相同正文与前文事实对照上述两条路径。案例名称、标签、期望问题和答案说明不送给模型；生产入口使用中性的章节 ID。

这个入口没有经过 `ComprehensiveReviewAdapter` 的两侧引用定位、`FactValidationService` 的状态链、ContextBuilder 检索或提交后摘要生成。因此它只能评价审稿 Agent 与提示，不证明证据后处理、旧摘要排除、事实候选持久化或完整工作流已经通过。上述实现边界见[本轮验收记录](audits/2026-10-07-grounded-memory-continuity.md)。

Agent 设为 `max_attempts=1`，Provider 为 `max_retries=0`，生产 SDK 和传输层也关闭重试。每个已预留调用的实际 HTTP 请求最多一次；额外重试会被阻止并记入报告。实际发出请求的输出上限也会校验，额外请求体配置不能绕过。任何运行或解析错误停止后续调用，保留已完成结果。预算耗尽和未选择的案例明确标成未评测。

验收 3×2 运行时，先检查 `selected_case_ids`、`variants` 和 `limits.max_calls`，再核对 `usage.model_call_count` 与 `usage.http_request_count`。前者是已预留的调用记录，可能包含发请求前就失败的记录；后者才是到达传输层的实际请求数。完整跑完时两者应为 6，两条路径各 3 个 `evaluated`，各 9 个 `not_evaluated`。逐次记录应只有 1 个 HTTP 请求、0 个 `blocked_extra_http_requests`，并且传输已关闭。无法观察到实际 HTTP 请求的响应不会算作真实已评测结果。

## 看报告

报告默认保存到 D 盘项目下新建的 `.tmp/continuity-eval-时间-随机标识/report.json`，不会覆盖旧运行。报告按调用增量写入，包含案例原文与期望问题、生效提示版本/模板哈希/实际请求哈希、原始结构化意见、逐案评分、人工复核栏、模型及配置哈希、每次调用的真实 token/耗时/HTTP 计数和安全错误分类。响应中如果意外回显本次凭据，会先隐藏再写入报告。未知 usage 或价格保留 `null`，不解释成零花费。

命中要求问题类别和问题类型词匹配，再由证据组或预置正文定位支持；一条意见最多匹配一个期望问题。`fact/logic/character` 范围内未匹配的意见记为自动初筛误报，未匹配的期望问题记为漏报。风格等范围外意见单独列出，仍保留原文。负例没有这些连续性意见才记为真阴性。未调用或无有效结构化输出的案例属于 `not_evaluated`，既不是成功，也不算模型漏报。

**自动初筛不等于完整语义评判。** 同义改写可能匹配不到；类别较宽，人物塑造意见也可能被初筛归入误报；定位正确也不保证理由正确。当前评分器检查 `description/evidence` 和正文区间，不单独解析新 Schema 的 `evidence_pair`；只把关键原句放在引用对中的正确意见可能被初筛漏配。逐条查看 `raw_findings`、`raw_report`（包括引用对）和 `manual_review`，人工填写确认命中、误报、漏报与理由。报告中的 precision/recall 仅是已运行项的锚点初筛值；比较提示时先核对相同案例覆盖率、错误数量和人工结论。这个小样本也不能推导整本小说的质量、文学性、字数达标或长期稳定性。

`usage_finalized` 表示调用已结束并完成最终计量写入，`usage.usage_complete` 才表示每次都取得可用 token 用量；二者不能互相替代。错误、超时或缺少价格时，不用 0 填补未知成本。本轮具体执行结果由[验收记录](audits/2026-10-07-grounded-memory-continuity.md)单独填写，不引用此前两章验收数字代替本轮结果。

## 维护

发现新问题时优先加入匿名等价的最小案例，同时加入容易混淆的合理负例。修改评分规则时更新 `SCORER_VERSION`；改案例时更新 `dataset_version`。保留旧报告，避免用新的评分标准覆盖历史结论。

开发验证（与其他后端测试串行执行）：

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
& D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_continuity_eval.py -q
```
