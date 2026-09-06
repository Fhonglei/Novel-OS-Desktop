-- 023：失败任务可以从首页待办里清掉
--
-- ## 补的是什么
--
-- 首页「待你处理」把 `status IN ('pending','running','paused','awaiting_user','failed')`
-- 的任务全列出来（`dashboard_service._tasks`），上限 `MAX_TASKS = 8`。
-- 其中 failed 是终态——它不会自己走掉，而在这之前没有任何接口能让它消失。
--
-- 于是实机上出现了这个状态：待办 8 个格子被两周前的 7 条失败任务占满，
-- 首页常驻「7 项等你」，而那 7 条是同一天调试留下的、早就不需要处理的东西。
-- 真正新来的待办被挤出上限，看不见了。
--
-- 待办区的价值全在「这里列的都是还需要我做的事」。一旦掺进不会消失的历史噪音，
-- 用户就会停止阅读它——这比列表为空更糟，因为空列表至少是诚实的。
--
-- ## 为什么是加一列而不是删记录
--
-- 「从待办里清掉」不等于「这次运行没发生过」。失败记录要留着：
-- 运行日志要能翻到它，`agent_runs` 的记账挂在 job 上，项目归档也导出终态 jobs
-- （`project_archive_service` 的 `status IN ('completed','failed','cancelled')`）。
-- 删了这些全都跟着断。
--
-- 所以只加一个「用户已经知道了」的时间戳。NULL = 还在待办里，有值 = 已确认过。
-- 读取侧只在首页待办那一处过滤，日志、统计、归档一律不看这一列。
--
-- ## 为什么不用 ALTER TABLE ADD COLUMN
--
-- 这里要加一列可空字段，直觉上一句 `ALTER TABLE jobs ADD COLUMN` 就够。
-- 但那句**不幂等**，而这个 runner 会重跑脚本：`runner.py:171-178` 说明了
-- 原因——迁移 SQL 可能含多条语句所以用 `executescript`，它隐式提交，
-- 于是「执行脚本」与「记录版本」不在同一个事务里。脚本成功而记录失败时
-- （罕见但可能），下次启动会重跑整个脚本，此时 ADD COLUMN 抛
-- 「duplicate column name」，整个后端起不来。
--
-- SQLite 的 ADD COLUMN 没有 IF NOT EXISTS，纯 SQL 里也没法先查 pragma 再决定。
-- 所以走一张单独的表记录「用户已经知道了」，而不是往 jobs 上加列：
-- CREATE TABLE IF NOT EXISTS 天然幂等，与 020/021/022 的做法一致。
--
-- 顺带一个好处：这张表只有被划掉的那几条有行，而不是给每条 job 都挂一个
-- 几乎永远是 NULL 的列。
--
-- ## 为什么不重建 jobs 表
--
-- 迁移 017 为了改 CHECK 约束重建过 jobs，那次要 `PRAGMA foreign_keys=OFF`
-- 并手工重建两个索引，因为 DROP TABLE 会级联清空 8 张引用表——017 的文件头
-- 把这个坑写得很清楚。为加一个可空字段去碰那条路径不划算。

CREATE TABLE IF NOT EXISTS job_dismissals (
    -- 与 jobs 一对一。ON DELETE CASCADE：job 没了，「已知道」也就无意义。
    job_id        TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,
    dismissed_at  TEXT NOT NULL
);

-- 待办查询的形状是「未完成或已失败、未被划掉、按 updated_at 倒序取前 N 条」，
-- 用 NOT EXISTS 关联这张表。主键即索引，关联查询不必再建。
--
-- 已有的 idx_jobs_unfinished 是 (status, updated_at DESC)，加了这层关联后
-- 仍然能用（status 是最左前缀）。这张表在本机自用规模下最多几千行。
