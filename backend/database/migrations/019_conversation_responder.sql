-- 第 31 个 Agent：对话回复（conversation_responder）
--
-- 规格依据：第 3.1 节（`conversation_reasoning` 槽位职责）、第 4.1 节
-- （对话模式用途清单）、第 27 章末句（新增 Agent 必须同时更新第 7 章表格、
-- 第 27 章命名表，并在数据库的 Agent 注册表中插入记录）。
--
-- ## 为什么要加这一个
--
-- 规格 3.1 第 152 行给 `conversation_reasoning` 定的职责是四件：
-- 「对话、问设定、剧情讨论、自然语言控制」。而第 27 章名册里绑到这个槽位的
-- 只有 `intent_dispatcher` 一个，它的契约是 `IntentResult`——分类结果，
-- 没有任何字段能放一段回复。
--
-- 结果是四件里只有「自然语言控制」真做了：意图判出来之后，闲聊、问设定、
-- 剧情讨论的回复全是 `chat_service.py` 里的固定字符串。用户配好了模型，
-- 对话却每次回同一句话——这不是模型不好，是那条路径根本没有模型参与。
--
-- 槽位职责与 Agent 名册之间的这个缺口，补 Agent 是唯一的补法：
-- 让 `intent_dispatcher` 顺带生成回复会污染它的分类契约，
-- 而分类要低温、回复要高温，一次调用满足不了两个要求。
--
-- ## 为什么归 memory 组
--
-- `agents.agent_group` 的 CHECK 只允许 planning / writing / review / memory 四值。
-- `intent_dispatcher` 与 `setting_structurer` 都在 memory 组（规格 27.4），
-- 对话链路的 Agent 归在一起，不为它放宽 CHECK。
--
-- ## 参数取值理由
--
-- requires_structured_output = 1：规格第 17 章要求所有 Agent 输出结构化 JSON。
--   例外只有「产出小说正文本身」的写手（见 003_seed_agents.sql 的说明）。
--   对话回复是给用户看的文本，但不是小说正文，所以照常走 JSON，
--   回复放在 `ConversationReply.reply` 字段里。
--
-- requires_streaming = 0：前端 `POST /api/chat/message` 是一次性返回，
--   没有流式通道。设成 1 会让 resolver 的兼容性校验要求模型支持流式，
--   而这条链路并不流式——那是凭空多出来的绑定门槛。
--
-- temperature = 0.7：回复要像人说话，不能像模板。
--   必须与 prompts/conversation_responder/meta.yaml 的 temperature_hint 一致，
--   test_prompt_files.py 从库里读出来逐个比对。

INSERT OR IGNORE INTO agents
    (agent_id, agent_name, agent_group, capability_slot,
     requires_structured_output, requires_streaming, temperature)
VALUES
    ('conversation_responder', '对话回复', 'memory', 'conversation_reasoning', 1, 0, 0.7);
