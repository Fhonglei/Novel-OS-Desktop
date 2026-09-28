-- 026：模型的额外请求体参数（用户填写，原样合并进上游请求体）
--
-- ## 补的是什么
--
-- 有的服务商要靠请求体里的私有字段控制模型行为，最常见的是「思考模式」：
-- 实测一个中转站上的模型默认开思考，思考 token 计入 max_tokens，额度用完时
-- `content` 为空、`finish_reason=length`，全部输出都在 `reasoning_content` 里。
-- 真实整章实测第 8 个 Agent 连续 3 次空内容，整章在写正文前失败。
-- 同一个请求加上 `{"thinking": {"type": "disabled"}}` 立刻正常。
--
-- 这类字段因服务商而异，名字和取值都没有统一标准，所以不能写死在代码里
-- （最高原则 15、16）。只能由用户按服务商文档填写，本项目原样透传。
--
-- ## 为什么是侧表
--
-- 与 013 的 model_config_identity 同形：主键即外键，一对一挂在 model_configs 上。
-- 不用 ALTER TABLE ADD COLUMN——它不幂等，runner 重跑脚本会让后端起不来
-- （见 023 的说明）。只有真正填了参数的模型才有一行。
--
-- 属于全局模型配置，不进项目归档（project_archive_service.EXCLUDED_ENTITIES）。

CREATE TABLE IF NOT EXISTS model_request_options (
    model_config_id   TEXT PRIMARY KEY
                      REFERENCES model_configs(model_config_id) ON DELETE CASCADE,
    -- JSON 对象文本。写入前由 model_config_store 校验：必须是对象、不得覆盖
    -- 本项目自己管理的字段（model、messages、max_tokens 等）。
    extra_body        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
