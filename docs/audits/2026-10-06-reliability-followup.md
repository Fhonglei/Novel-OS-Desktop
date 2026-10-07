# 可靠性接续核对

本记录接续 `2026-10-06-workflow.md`、`2026-10-06-modules.md` 与主审查报告，核对当前未提交修复。没有访问真实运行数据库、调用收费模型或自行运行 pytest；测试统一由主任务串行执行。下面列出的用例是可复核证据入口，最终通过情况以主任务本次日志为准。

## 写作主链 W1–W7

| 编号 | 已有修复与核对证据 |
| --- | --- |
| W1 | `SelectionRevisorAdapter` 将局部补丁应用到完整选区；`test_selection_patch_preserves_unselected_and_unchanged_text` 经适配器、差异补丁确认与 SQLite 保存断言选区内外未改文字保留。 |
| W2 | `FactValidationService.persist_and_check` 整轮事务激活事实集合，提交读取当前稿件 hash 的集合；空新轮替换旧事实/冲突、旧提案拒绝提交、失败整轮回滚分别有回归。历史留存。 |
| W3 | `CommitService._latest_job` 限定整章生成/审稿/修订并排除蓝图；`test_auxiliary_summary_and_blueprint_do_not_replace_approved_review` 走真实执行器批准后再运行辅助任务。 |
| W4 | Agent 审计、Job 用量、图状态快照与 Provider 请求前预算检查已有实现；回归覆盖保留首份候选后阻止下一调用、格式重试用量、分支合并与恢复不重复累计。 |
| W5 | 同 W1 参数化用例，零宽开头插入依次通过严格补丁、兼容编辑投影、图节点应用、实际确认保存。 |
| W6 | 事实检测与因果入库使用同一已验证引用；`test_unresolved_cause_is_not_accepted_as_an_explanation` 断言不存在的因果不能解除 blocker，并保留跳过原因。 |
| W7 | 已完成正文/规划节点禁止使用失败重试入口再次生成；`test_completed_writer_retry_never_calls_writer_or_changes_review` 断言写手调用数和现有审稿不变。 |

以上用例位于 `backend/tests/test_workflow_audit_regressions.py`。本次没有再次改动这些生产模块。

## 数据与知识可靠性 K1–K7

| 编号 | 已有修复与本次增强证据 |
| --- | --- |
| K1 | 恢复失败关闭新连接并重新接线；回退失败保留独立保护副本。已有两个真实 SQLite 故障注入用例，本次新增 `test_restore_real_windows_file_lock_reopens_original_sqlite`：使用 Win32 文件共享权限真实阻止 `os.replace`，确认重新打开后保留最新正文且完整性检查正常。不是对真实作品做故障实验。 |
| K2 | 归档导入从提取文本重建 pending 切块；归档往返用例断言切块非空且能重新索引。 |
| K3 | 删库迁移清理旧模型向量与绑定、切块重置待建；新增 `test_real_collections_library_move_and_document_delete` 用真实 8/13 维 Chroma 集合验证旧集合清空、目标集合重建可检索。 |
| K4 | 删除走旧库路由，失败保留可重试清理记录；上述真实集合用例继续删除资料，断言目标集合与清理队列均为空。已有故障重试用例保留全部断言。 |
| K5 | 导入副本的 stored_path 置空；归档往返删除副本不影响源文件，旧共享路径也有保护回归。 |
| K6 | 全局与独立知识库索引使用模型身份分集合；已有同/异维度参数化用例使用真实 Chroma，新模型不查询旧模型向量，旧集合保留；所有作品待建状态与指纹等待全部重建有回归。本次新增旧 pending 块迁移用例，确认未知旧路由的真实残留也会清理。 |
| K7 | 导入保留历史 changed_by、reason 与 evidence；归档往返用例断言原文依据仍存在。 |

这些用例位于 `backend/tests/test_audit_knowledge_reliability.py`。

旧日志中 `test_deleted_document_cleanup_is_durable_and_retryable` 的队列残留来自简化 Index 替身没有实现真实 `delete_from_collection` 协议。真实 Chroma 对不存在集合的删除应成功。本次完善该替身，并保留删除故障、重试成功、队列归零的断言；没有删除断言或放宽生产清理条件。新增 `test_first_route_cleans_real_legacy_vectors_even_when_chunk_is_pending` 还特意保留升级前 pending 块的旧集合清理要求，防止为通过替身测试而遗漏真实历史向量。

## 额外并发与限制

设定导入现有锁以数据库路径和 session_id 为键跨服务实例共享；本次并发用例改为两个独立 SQLite 连接，在第一次抽取被阻塞期间从另一个服务推进和删除均报忙，释放后总抽取次数为一次。这验证当前单进程 sidecar 的并发请求，不证明多个后端进程之间的互斥；显式指定已完成块重跑仍是已有允许行为。

现有章节版本恢复回归验证恢复事务内自动保存等待，恢复前草稿保留快照，随后最新自动保存不丢失。

剩余边界：一次已开始的模型调用可能超过剩余预算；服务商未返回 usage 时不推算收费。模型身份切换后旧集合保留不代表可以拿旧 embedding 查询；待建状态明确要求按新模型重建。本次确定性 embedding 只验证集合隔离、维度与数据迁移，不评价真实模型检索质量。Windows 实际锁用例仅在 Windows 执行，其他平台明确跳过，不能算跨平台实测。
