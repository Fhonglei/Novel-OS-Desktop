-- 015：能力槽位的备用候选
--
-- ## 这不是自动降级链
--
-- 设计稿的任务分配表上写着「Sonnet 4→DeepSeek V4 Pro」，读起来像失败即自动
-- 换下一个。**不这么做。** `models/resolver.py` 刻意不做 fallback，注释写着
-- 「这个模块里没有任何默认模型常量，也没有任何 `or fallback_model` 之类的
-- 表达式」，并有一条测试断言解析失败时不返回任何值。
--
-- 理由：静默换模型会让不同章节被不同模型写，而用户不知情。几十章之后表现为
-- 「文风忽然变了」，届时要从头比对每一章才可能定位到某次静默降级。
--
-- 所以这张表只是**候选清单**：主模型调用失败时，界面弹一次确认
-- 「主模型调用失败，是否改用某个候选重试本节点」，用户点了才换，
-- 并在 `agent_runs` 里记下实际用的模型。resolver 一行不改——候选不进解析链，
-- 只给确认闸门看。
--
-- ## 为什么是新表而不是给 capability_bindings 加列
--
-- 两个理由，第一个是硬约束：
--
-- 1. `ALTER TABLE ADD COLUMN` **不幂等**，重跑会报 duplicate column name，而
--    `runner.py` 在「脚本成功但版本记录失败」时会重跑整个脚本
--    （见 013 迁移文件头的同一条说明）。
-- 2. 一个槽位本来就该允许多个候选并带优先级，那是一对多关系。
--    塞进 capability_bindings 只能存一个，或者存成 JSON 列——后者又回到
--    「用文本承载结构化状态」的老问题上。
--
-- ## 优先级不加唯一约束
--
-- 与 `chapter_goal_items.position` 同一个理由（迁移 014）：重排时任何中间态
-- 都会撞唯一约束，而 SQLite 没有可延迟约束。顺序由服务层在每次增删改后
-- 归一化为 1..n。

-- ============================================================================

CREATE TABLE IF NOT EXISTS capability_fallbacks (
    fallback_id      TEXT PRIMARY KEY,
    capability_slot  TEXT NOT NULL
                     REFERENCES capability_bindings(capability_slot) ON DELETE CASCADE,
    -- 删模型时连带删掉这条候选：一个指向已删模型的候选，
    -- 在确认闸门上会变成一个点了必然失败的选项。
    model_config_id  TEXT NOT NULL
                     REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    -- 1 起。用户点「确认重试」时按这个顺序给出候选。
    priority         INTEGER NOT NULL DEFAULT 1,
    -- 用户为什么把这个模型选成候选。可空。
    -- 记下来是因为半年后回看时，「为什么这里备的是它」通常已经想不起来。
    note             TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    -- 同一个槽位下同一个模型不能重复登记：重复项会让确认闸门上出现两个
    -- 一模一样的选项。这一条是内容唯一性，与 priority 无关，可以安全加。
    UNIQUE (capability_slot, model_config_id)
);

CREATE INDEX IF NOT EXISTS idx_capability_fallbacks
    ON capability_fallbacks(capability_slot, priority);
