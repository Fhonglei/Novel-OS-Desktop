# 端到端实测（手动执行）

```powershell
. D:\Novel-OS-Desktop\scripts\dev-env.ps1
backend\.venv\Scripts\python.exe scripts\e2e\write_chapter.py
```

退出码 0 = 全部链都通；1 = 后端没起来；2 = 生成链跑完但没到终态成功；
3 = 生成链通了但「对话 → 向导」那条有缺口；4 = 第 1 章的 Canon 没传给第 2 章；
5 = 工具循环有缺口。分开编号是因为它们是几条独立的链，一个笼统的「失败」
会让人从错误的那头开始查。
全程只碰 `.tmp/e2e-run`，不碰 `D:\Novel-OS-Desktop-Data`。

| 文件 | 作用 |
|---|---|
| `write_chapter.py` | 驱动：起后端，建项目/卷/章，触发生成，读回结果 |
| `stub_upstream.py` | 本机 OpenAI 兼容桩上游，按 JSON Schema 造结构合法的最小响应 |

## 为什么不进默认测试集

25 秒起步、真 socket、要拉起服务，而本项目的测试必须串行（见 AGENTS.md）。
参照 `scripts/check-contrast.py` 的模式：committed、文档齐、手动跑，
由被守护的代码里一句注释留下指针（这里是 `backend/api/chapters_router.py` 文件头）。

过期风险由 `backend/tests/test_e2e_driver_not_stale.py` 兜住：它在常规 pytest
里静态断言驱动脚本调用的每个 API 路径仍在 FastAPI 路由表里。那条测试红了，
就是 `write_chapter.py` 该更新——而不是管线坏了。

## 它能告诉你什么

单测结构性看不见的那一类：

- `httpx.MockTransport` 只能注进连接测试端点（`models_router` 的
  `_http_transport`），生产路径 `build_provider()` 走真 socket。litellm 的请求
  构造、Base URL 拼接、重试层、超时归类全在 MockTransport 之外。
- 节点单测断言节点返回的 state 更新，而那部分一般是对的。「state 之外的世界
  有没有变」没人问——「生成完成却没有任何地方存住正文」就是在 3731 条绿测试
  下活下来的。

已发现的十二个缺陷里，除上面那条外还包括：三个规格 29.2 项目参数被整条丢掉、
CrewAI 默认开 `tracing` 把正文外发、修订 Agent 被迫编一个 64 位哈希才能过校验、
最贵的 Agent 不进 `agent_runs`。

第十二个是 `[6.8/9]` 那步抓的（2026-09-02）：卡片参数在契约里是顶层字段，
存储却放在 `payload` 列，三条出口给出三种形状，前端读顶层拿到 undefined。
两侧单测各用手写 fixture 全绿——**发现它的正是「断言写在哪一侧都不算数、
只有真跑一遍才算」这条**。已由 `test_seam_guards.py::TestCardShapeSeam`
与一条跨出口一致性测试钉住。

## 设定到底有没有进提示词

驱动脚本的 `[6.5/9]` 步会先往设定库播种一份可验证的 Canon（一个带外貌特征与
能力的角色、一条限定到该角色的红线、一条世界规则），再在跑完后逐份检查桩收到
的提示词里有没有这些关键词，打印「命中/缺失 + 份数」。

播种不是装饰。空设定库跑出来的提示词里查不到任何设定痕迹，既可能是组装漏了，
也可能是本来就没东西可组——这两种情况在输出上完全一样，不播种就没有判据。

桩会把每次收到的请求体落盘到 `.tmp/e2e-run/data/prompts/NN-<model>.json`
（目录由环境变量 `NOVEL_OS_E2E_DUMP_DIR` 指定，未设则不落盘）。序号即调用顺序，
所以「第几个 Agent 少了什么」可以直接翻文件比对，不用改代码加日志。

这一步抓到的是「取了 id 但没取内容」这一类：适配器把 `context_packet_id`
原样塞给 CrewAI 成员，而成员的 backstory 里写着「你已获得本章设定依据」。
Agent 不得访问数据库（见 AGENTS.md 架构红线），拿到 id 等于拿到一串废字符串，
于是模型在没有依据的情况下照样给出 redline / character 类别的审校意见。
调用侧一切正常，测试全绿，只有把提示词摊开看才发现。

## 工具循环那一步验什么

`[6.9/9]` 跑一遍「AI 自己查设定 → 反问 → 提交提案 → 用户确认」。三条只有走真
socket 才成立的东西：

1. **`tools` 有没有真的进请求体。** `drop_params=True` 会静默丢掉上游不接受的
   参数；丢掉 tools 的表现是「AI 光说不做」——它收不到工具，只能用自然语言
   描述意图，而调用方在等 tool_calls。没有任何报错。
2. **只发工具调用时 `content` 是 null。** 本项目的适配器原先会把它判成
   EMPTY_RESPONSE，而那一行判断在 MockTransport 之外。
3. **确认闸门。** 断言「确认之前设定不在提案列表里」，以及「确认之后落成
   candidate 而不是 canon」。这是最高原则 13、17 在这条新路径上的落点。

第一次跑这一步就抓到两个：`load_prompt` 的目录名写死成了一个不存在的值
（循环的单测用替身，从不调那个方法，所以全绿），以及
`_execute_create_candidate_proposal` 不认批量载荷——五条设定会变成一条名叫
「未命名提案」的垃圾记录，而界面显示操作成功。

桩按固定剧本走（read_settings → ask_user → propose_settings），理由与
Planning Crew 那条相同：桩读不懂中文指令，而这一步要验的是管线不是模型。
剧本刻意覆盖只读、提问、写入各一次——少任何一类，对应的分支就没走过，
而写入那一类正是闸门所在。

## 它不能告诉你什么

桩验的是管线，不是文笔。它不回答「小说好不好看」，也不回答「上下文组装在
第 100 章还保不保得住连贯性」——桩每次返回同一段占位正文，长程一致性这条
只能靠真实上游加足量章节才验得出来。

桩还有一处已知局限：Planning Crew 只用中文说「至少包含 scene_list、key_beats、
chapter_goal」，没有机器可读的 schema，所以桩按字段名硬编了一份返回
（`stub_upstream.py` 的 `_NAMED_SHAPES`）。真实模型读得懂那句中文，桩读不懂。
改了那几个 Agent 的输出要求时，这里要跟着改。

**意图判断同理，而且更要紧。** `[6.8/9]` 那步验的是「生成第 N 章」这句话能不能
把章号一路送到向导卡，但桩是用正则从 prompt 里取数、并按关键词认意图的
（`_plausible` 里那段，理由写在原处）。不这么做的话桩会恒选
`create_candidate_proposal`——16 个意图值全印在 prompt 的清单里，而
`_pick_enum` 在同时命中时取最长的那个，它比 `start_chapter_creation` 长 3 个字符。

所以那一步通过只说明**管线**接得住章号。「真模型读了 prompt 第 9 条会不会给出
`chapter_number`」是另一回事，只有真实上游能回答（`NOVEL_OS_E2E_LIVE=1`）。
改 `intent_dispatcher/v1.md` 的第 9 条时别指望这一步会红。

�ű���������� .tmp/e2e-run/summary.json д������ɶ�ժҪ������������״̬���Ի������ڶ��¼��䴫�ݡ��������͵��ô��������ļ������� API ��Կ���������Ļ����� prompt���ʺ��ύ�� CI ���������ڲ�ͬģ�͵Ľ���Աȡ�
