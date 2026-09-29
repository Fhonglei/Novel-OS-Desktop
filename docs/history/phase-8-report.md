# Phase 8 报告：审校与修订事实归档

## 范围

本报告只归档已完成的 Phase 8 事实，不重新实现或修改 RevisionPatch、E3、CraftReference，也不把未验证的前端行为写成验收结论。

## 已验证证据

- [backend/phase8_final_full_pytest.log](../../backend/phase8_final_full_pytest.log)：最终记录为 **2055 passed，0 failed，0 errors，166 warnings**。
- [backend/phase8_valid_full_pytest.log](../../backend/phase8_valid_full_pytest.log)：中间验证记录为 **2054 passed，1 failed**；失败是旧的 prompt reviser 正例，后续最终日志已记录修复后的全绿结果。
- [tests/test_phase8_revision_patch.py](../../backend/tests/test_phase8_revision_patch.py)：验证 RevisionPatch 严格契约、草稿 hash/offset/重叠校验、确认只修改 `draft_content` 而不修改正式 `content`，以及陈旧补丁处理。
- [tests/test_phase8_e3_and_thresholds.py](../../backend/tests/test_phase8_e3_and_thresholds.py)：验证 E3 模型层不可用时不伪装为 `completed`，统计层与模型层分离，以及 CraftReference 阈值对节奏/伏笔检查的影响。
- [docs/phase-7-report.md](phase-7-report.md)：Phase 7 生产图止于人审与 `awaiting_explicit_commit`；Canon 原子提交属于 Phase 9。

## 边界

Phase 8 的 RevisionPatch 只处理正文草稿 diff。正式 Canon 仍由 Phase 9 的显式提交服务调用 [StateManager.commit_chapter()](../../backend/database/state_manager.py) 写入。Phase 8 生产图未被接上自动 Canon 写入路径。

本归档没有对前端行为、真实 Provider、真实网络或真实数据库做额外推断。
