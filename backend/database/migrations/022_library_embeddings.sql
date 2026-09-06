-- 022：知识库各自的 embedding 模型
--
-- ## 补的是什么
--
-- 021 之前只有一个全局 embedding 槽位（`capability_bindings` 里的 `embedding`）。
-- 所有向量都用那一个模型算，全部落在同一个 Chroma collection 里。
--
-- 这在一种真实用法下不够：知识库的内容价值差别很大。几十万字的「别人的小说，
-- 只作文风参考」和几千字的核心设定，用户没有理由为前者付和后者一样的
-- embedding 成本 —— 尤其是本机小模型与云端大模型混用的时候。
--
-- 022 让每个库可以单独指定用哪个模型。不指定 = 用全局槽位（这是默认，
-- 也是升级上来的行为，不变）。
--
-- ## 为什么这必然是「一个模型一个 collection」
--
-- Chroma 的一个 collection 绑定一个 embedding function，因此绑定一种维度。
-- 往里塞另一种维度的向量会直接报错。所以「库各自选模型」不可能在同一个
-- collection 里实现 —— 一个库改绑一个不同维度的模型，就得换一个 collection。
--
-- collection 名字由 `model_config_id` 派生（`library_embedding.py` 里的
-- `collection_name_for()`），不由 library_id 派生：绑同一个模型的多个库应当
-- 共用一个 collection，否则十个库就是十份重复的模型加载与十个目录。
--
-- ## 为什么键是 model_config_id 而不是 wire model id
--
-- 因为用户绑的是「配置」不是「名字」。同一个 wire ID 可以在两个 Provider 下
-- 各配一份（一个本机 Ollama、一个云端），它们的向量空间不保证一致；
-- 按 wire ID 合并会把两个模型的向量混进一个 collection，而这种错误的表现是
-- 「检索结果莫名其妙变差」，不会报错。
--
-- 反过来的代价是：两份配置指向同一个模型时不共用向量。那是可接受的浪费，
-- 而前者是不可接受的静默错误。
--
-- ## 为什么记 wire_model_id 与 dimensions
--
-- 它们是**绑定当时**的事实，不是当前事实。用户可以原地编辑一个模型配置，
-- 把 wire ID 换成另一个模型 —— 此时 model_config_id 没变，collection 没变，
-- 但里面的向量是上一个模型算的。不记下来就没有任何办法发现这件事，
-- 表现为「检索突然全是不相关的结果」。
--
-- 记下来之后，服务层可以把「库记着的 wire ID」与「配置现在的 wire ID」比一下，
-- 不一致就在 UI 上要求重建这个库的索引（与记忆系统页那条维度变更提示同一条思路）。
--
-- dimensions 允许为 NULL：第一次绑定时还没发过一次 embedding 请求，
-- 维度要等第一批向量算出来才知道。写死一个猜测值比留空更糟。
--
-- ## 为什么是独立的一张表，而不是给 knowledge_libraries 加列
--
-- 与 013、015、016、020、021 同一条：`ALTER TABLE ADD COLUMN` 不幂等
-- （`runner.py` 有「脚本成功但版本记录失败」的重跑窗口）。这里新开一张表，
-- 只有 `CREATE TABLE IF NOT EXISTS`。
--
-- 而且「没有这一行」正好是「用全局槽位」的自然表达 —— 加列的话要靠一个
-- NULL 值表示同一件事，语义一样但要多一层「NULL 是什么意思」的解释。
--
-- 没有种子数据：默认状态就是没有行。

-- ============================================================================

CREATE TABLE IF NOT EXISTS knowledge_library_embeddings (
    -- 与 knowledge_libraries 同一组键（021）。按项目隔离。
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    library_id      TEXT NOT NULL,
    -- 指向 model_configs。ON DELETE CASCADE：模型配置被删掉时这条绑定也没了，
    -- 库自动回落到全局槽位。留着一个指向不存在配置的绑定会让这个库的索引
    -- 与检索都报「绑定坏了」，而用户已经在模型设置页把它删了 —— 那时他要的是
    -- 「回到默认」，不是「这个库坏了」。
    model_config_id TEXT NOT NULL REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    -- 绑定当时的 wire model ID。用来发现「配置被原地改成了另一个模型」。
    -- 见文件头。
    wire_model_id   TEXT NOT NULL,
    -- 第一批向量算出来时观察到的维度。绑定时未知，所以可空。
    dimensions      INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (project_id, library_id)
);

-- 按模型配置反查「哪些库绑着它」。改绑与清理旧向量时要走这条路：
-- 一个 collection 里可能有多个库的向量，删 collection 之前得确认没有别的库还在用。
CREATE INDEX IF NOT EXISTS idx_library_embeddings_model
    ON knowledge_library_embeddings(model_config_id);
