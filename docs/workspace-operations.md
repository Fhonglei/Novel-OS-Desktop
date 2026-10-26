# 工作台操作清单

由 scripts/audits/workspace_operation_inventory.py 生成。分类不等于功能已验收，not_verified 表示尚无专用完成验证器。

生产业务路由 250 项，已分类 250 项，前端主要操作 7 项。

| 操作键 | 功能 | 效果 | 确认策略 | 完成验证 | 入口或限制 |
|---|---|---|---|---|---|
| providers.list_providers | 列出供应商 | read | automatic | response | GET /api/providers |
| providers.create_provider | 创建供应商 | configuration | interface | not_verified | 供应商凭据请在模型配置界面填写。 |
| providers.update_provider | 修改供应商 | configuration | interface | not_verified | 供应商凭据请在模型配置界面填写。 |
| providers.delete_provider | 删除供应商 | configuration | confirm | record | DELETE /api/providers/{provider_id} |
| providers.test_provider | 连接测试（规格 26.1、25.1.1 第 4 条）。 | configuration | confirm | record | POST /api/providers/{provider_id}/test |
| providers.discover_models | 拉取该 Provider 上游真实可用的模型 ID 列表。 | configuration | confirm | record | POST /api/providers/{provider_id}/models/discover |
| providers.list_discovered_models | 读上次拉取的模型列表缓存。纯读库，不发网络请求。 | read | automatic | response | GET /api/providers/{provider_id}/models/discovered |
| models.list_models | 列出模型 | read | automatic | response | GET /api/models |
| models.create_model | 创建模型 | configuration | confirm | record | POST /api/models |
| models.update_model | 改模型配置。 | configuration | confirm | record | PATCH /api/models/{model_config_id} |
| models.delete_model | 删模型配置。 | configuration | confirm | record | DELETE /api/models/{model_config_id} |
| capability_bindings.list_capability_bindings | 列出能力绑定 | read | automatic | response | GET /api/capability-bindings |
| capability_bindings.bind_capability | 绑定能力模型 | configuration | confirm | record | PUT /api/capability-bindings/{slot} |
| capability_bindings.list_slot_fallbacks | 某槽位的备用候选。 | read | automatic | response | GET /api/capability-bindings/{slot}/fallbacks |
| capability_bindings.add_slot_fallback | 添加备用模型 | configuration | confirm | record | POST /api/capability-bindings/{slot}/fallbacks |
| fallbacks.move_slot_fallback | 改优先级。路径不带 slot：fallback_id 已唯一确定它属于哪个槽位。 | configuration | confirm | record | PATCH /api/fallbacks/{fallback_id} |
| fallbacks.remove_slot_fallback | 移除备用模型 | configuration | confirm | record | DELETE /api/fallbacks/{fallback_id} |
| agents.list_agents | 列出全部 Agent 及其模型解析结果（规格 26.1）。 | read | automatic | response | GET /api/agents |
| agents.bind_agent | 绑定职责模型 | configuration | confirm | record | PUT /api/agents/{agent_id}/binding |
| agents.update_agent_limits | 改单个 Agent 的成本上限与总尝试次数（规格 3.3）。 | configuration | confirm | record | PATCH /api/agents/{agent_id}/limits |
| agents.resolve_agent | 解析单个 Agent 实际会用的模型，以及是哪一级定的。 | read | automatic | response | GET /api/agents/{agent_id}/resolution |
| readiness.operation_readiness | 检查功能就绪状态 | read | automatic | response | GET /api/readiness/operations/{operation} |
| readiness.readiness | 哪些功能因未绑定模型而不可用（规格 26.1、18.5）。 | read | automatic | response | GET /api/readiness |
| projects.list_lorebook | 条目列表，按 weight 降序（规格 11.2 的注入顺序）。 | read | automatic | response | GET /api/projects/{project_id}/lorebook |
| projects.create_lorebook | 新建条目（规格 26.3）。 | create | confirm | record | POST /api/projects/{project_id}/lorebook |
| lorebook.get_lorebook | 读取知识条目 | read | automatic | response | GET /api/lorebook/{entry_id} |
| lorebook.update_lorebook | 修改条目（规格 26.3）。 | update | confirm | record | PUT /api/lorebook/{entry_id} |
| lorebook.delete_lorebook | 删除条目。 | delete | confirm | record | DELETE /api/lorebook/{entry_id} |
| projects.list_lorebook_tags | Lorebook 标签及使用次数。 | read | automatic | response | GET /api/projects/{project_id}/lorebook-tags |
| projects.explain_lorebook_match | 给定标签，逐条解释哪些条目会命中、为什么。 | read | automatic | response | POST /api/projects/{project_id}/lorebook-match |
| chapters.build_context | 组装并预览上下文（规格 18.1 右栏「上下文来源清单」）。 | update | automatic | record | POST /api/chapters/{chapter_id}/context |
| chapters.get_chapter_context | 本章周边的一次性聚合（规格 18.1 左栏资料区、7.1 伏笔到期告警）。 | read | automatic | response | GET /api/chapters/{chapter_id}/context |
| chapters.list_chapter_packets | 某章历史上组装过的 packet，最新在前。 | read | automatic | response | GET /api/chapters/{chapter_id}/context-packets |
| context_packets.get_packet | packet 详情，含全部 sections（规格 11.3：用于溯源与复现）。 | read | automatic | response | GET /api/context-packets/{packet_id} |
| context_packets.get_breakdown | 按来源类型的用量分解。 | read | automatic | response | GET /api/context-packets/{packet_id}/breakdown |
| context_budget.get_budget | 某 Agent 的上下文预算及其来源（规格 11.4）。 | read | automatic | response | GET /api/context-budget |
| context_estimator_calibration.get_calibration | 估算器与上游真实 token 数的偏差（诊断用）。 | read | automatic | response | GET /api/context-estimator-calibration |
| projects.list_projects | 项目列表，含卷数、章节数与已提交字数概览。 | read | automatic | response | GET /api/projects |
| projects.create_project | 新建项目（规格 26.2、29.2 创作参数）。 | create | confirm | project | POST /api/projects |
| projects.set_project_visibility | 设置作品可见性 | update | confirm | record | PUT /api/projects/{project_id}/visibility |
| chapters.move_chapter | 移动章节 | update | confirm | chapter | POST /api/chapters/{chapter_id}/move |
| projects.get_project | 读取作品 | read | automatic | response | GET /api/projects/{project_id} |
| projects.update_project | 修改项目与创作参数（规格 26.2）。 | update | confirm | project | PUT /api/projects/{project_id} |
| projects.list_volumes | 列出卷 | read | automatic | response | GET /api/projects/{project_id}/volumes |
| projects.create_volume | 新建卷。`volume_number` 留空时自动取下一个可用卷号。 | create | automatic | volume | POST /api/projects/{project_id}/volumes |
| volumes.get_volume | 读取卷 | read | automatic | response | GET /api/volumes/{volume_id} |
| volumes.update_volume | 修改卷 | update | confirm | volume | PUT /api/volumes/{volume_id} |
| volumes.list_chapters | 章节列表。不含正文——几百章 × 几千字会让响应体到几 MB。 | read | automatic | response | GET /api/volumes/{volume_id}/chapters |
| volumes.create_chapter | 新建章节。 | create | automatic | chapter | POST /api/volumes/{volume_id}/chapters |
| chapters.get_chapter | 章节详情，含正文、草稿与字数对照（规格 29.3）。 | read | automatic | response | GET /api/chapters/{chapter_id} |
| chapters.update_chapter | 保存章节，用户手动编辑（规格 26.2）。 | update | confirm | chapter | PUT /api/chapters/{chapter_id} |
| chapters.delete_chapter | 删除章节（规格 26.2）。 | delete | confirm | record | DELETE /api/chapters/{chapter_id} |
| chapters.recycle_chapter | 把章节移进回收站（K-3，软删除）。 | update | confirm | record | POST /api/chapters/{chapter_id}/recycle |
| chapters.restore_chapter | 从回收站恢复章节（K-3）。 | update | confirm | record | POST /api/chapters/{chapter_id}/restore |
| projects.list_recycle_bin | 回收站列表（K-3）。按删除时间倒序——最近删的最可能是误删。 | read | automatic | response | GET /api/projects/{project_id}/recycle-bin |
| chapters.get_chapter_target_words | 读取章节目标字数 | read | automatic | response | GET /api/chapters/{chapter_id}/target-words |
| chapters.set_chapter_target_words | 设定本章写多少字；`target_words: null` 回到跟随作品默认。 | update | confirm | record | PUT /api/chapters/{chapter_id}/target-words |
| chapters.get_chapter_goal | 章节目标：自由文本 + 勾选清单。 | read | automatic | response | GET /api/chapters/{chapter_id}/goal |
| chapters.add_goal_item | 追加一条目标。返回整份清单，省掉前端再取一次。 | update | automatic | record | POST /api/chapters/{chapter_id}/goal/items |
| goal_items.update_goal_item | 改一条目标：内容、勾选、位置。三者可单独改。 | update | confirm | record | PATCH /api/goal-items/{item_id} |
| goal_items.delete_goal_item | 删除目标项 | delete | confirm | record | DELETE /api/goal-items/{item_id} |
| chapters.split_goal_text | 把自由文本目标按行拆成清单项。由用户显式触发。 | update | automatic | record | POST /api/chapters/{chapter_id}/goal/split |
| chapters.list_versions | 章节历史版本（规格 26.2）。不含正文，正文由详情接口单独取。 | read | automatic | response | GET /api/chapters/{chapter_id}/versions |
| chapters.diff_versions | 两版正文比对（规格 25.1「所有 AI 修改先显示 diff」）。 | read | automatic | response | POST /api/chapters/{chapter_id}/versions/diff |
| chapters.get_version | 单条历史版本，含完整正文。 | read | automatic | response | GET /api/chapters/{chapter_id}/versions/{version_id} |
| chapters.restore_version | 回滚到某个历史版本（规格 30.5：重写正文前必须先确认）。 | update | confirm | record | POST /api/chapters/{chapter_id}/versions/{version_id}/restore |
| search.search | FTS5 全文检索（规格 26.2、21.1 第 4 项）。 | read | automatic | response | POST /api/search |
| projects.export_project | 导出作品 | update | automatic | export | POST /api/projects/{project_id}/export |
| exports.download_export | 把导出件作为文件下载下来。 | read | automatic | response | GET /api/exports/{archive_id}/download |
| projects.upload_project_archive | 流式暂存浏览器选择的 ZIP，校验成功后才签发暂存编号。 | update | confirm | record | POST /api/projects/import/upload |
| projects.inspect_project_archive | 检查项目归档 | update | confirm | record | POST /api/projects/import/inspect |
| projects.import_project_archive | 导入项目归档 | update | confirm | record | POST /api/projects/import |
| projects.create_restore_point | 创建还原点 | create | automatic | record | 此入口创建整个工作台数据库的还原点，包含其他作品；不是单本项目归档。 |
| backups.list_restore_points | 列出还原点 | read | automatic | response | GET /api/backups |
| backups.create_workspace_restore_point | 没有当前作品时也能为整个工作台保留恢复前快照。 | create | automatic | record | POST /api/backups |
| backups.restore_backup | 在应用生命周期内安全恢复全库还原点。 | update | interface | not_verified | 全库恢复需暂停任务并等待在途操作结束，再到设置中的备份恢复入口确认；活动助手不能替换自己的数据库。 |
| backups.verify_restore_point | 校验还原点 | read | automatic | record | POST /api/backups/{backup_id}/verify |
| projects.summarize_bible | 16 类资产的数量总览。UI 左栏的设定树用它显示计数。 | read | automatic | response | GET /api/projects/{project_id}/bible |
| projects.search_bible | 在当前作品全部类型中检索，保留正式、计划、待确认的原始状态。 | read | automatic | response | GET /api/projects/{project_id}/bible-search |
| projects.search_by_tags | 跨类型的标签检索（规格 11.2 的主检索路径）。 | read | automatic | response | POST /api/projects/{project_id}/bible-search |
| projects.list_tags | 项目内全部标签及使用次数（规格 11.2 标签命中检索的入口）。 | read | automatic | response | GET /api/projects/{project_id}/bible-tags |
| projects.list_archive | 回收站：已拒绝与已删除的设定。 | read | automatic | response | GET /api/projects/{project_id}/bible-archive |
| projects.list_proposals | 待确认提案列表（规格 26.3）。 | read | automatic | response | GET /api/projects/{project_id}/proposals |
| proposals.accept_proposal | 接受提案，转为 Canon 或 Plan（规格 26.3）。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| proposals.reject_proposal | 拒绝提案（规格 26.3）。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| projects.list_assets | 列出某类资产（规格 26.3）。 | read | automatic | response | GET /api/projects/{project_id}/bible/{asset_type} |
| projects.create_asset | 新建资产（规格 26.3）。 | create | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| projects.extract_assets | 从一章的已确认正文提取设定提案。 | create | confirm | record | POST /api/projects/{project_id}/chapters/{chapter_id}/extract-assets |
| bible.get_asset | 取单个资产详情。 | read | automatic | response | GET /api/bible/{asset_type}/{asset_id} |
| bible.update_asset | 修改资产（规格 26.3）。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| bible.delete_asset | 删除资产（规格 26.3）。 | delete | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| bible.restore_asset | 恢复被拒绝或已删除的资产。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| bible.set_tags | 整体替换标签（规格 11.2 标签命中检索的数据来源）。 | update | confirm | record | PUT /api/bible/{asset_type}/{asset_id}/tags |
| bible.get_history | 变更历史（规格 26.3）。 | read | automatic | response | GET /api/bible/{asset_type}/{asset_id}/history |
| projects.list_foreshadows | 伏笔清单（规格 26.3 `GET /api/projects/{id}/foreshadows`）。 | read | automatic | response | GET /api/projects/{project_id}/foreshadows |
| projects.list_narrative_lines | 叙事线清单（规格 26.3 `GET /api/projects/{id}/narrative-lines`）。 | read | automatic | response | GET /api/projects/{project_id}/narrative-lines |
| characters.get_character_knowledge | 角色知识状态（规格 26.3 `GET /api/characters/{id}/knowledge`）。 | read | automatic | response | GET /api/characters/{asset_id}/knowledge |
| characters.get_character_facts | 角色当前 FactAssertion（规格 26.3 `GET /api/characters/{id}/facts`）。 | read | automatic | response | GET /api/characters/{asset_id}/facts |
| projects.get_craft_reference | 读取写作参考 | read | automatic | response | GET /api/projects/{project_id}/craft-reference |
| projects.save_craft_reference | 保存写作参考 | update | confirm | record | PUT /api/projects/{project_id}/craft-reference |
| style_diagnosis.diagnosis_readiness | 检查文风诊断就绪状态 | read | automatic | response | GET /api/style-diagnosis/readiness |
| chapters.diagnosis | 诊断文风 | update | automatic | record | POST /api/chapters/{chapter_id}/style-diagnosis |
| projects.current | 读取当前文风档案 | read | automatic | response | GET /api/projects/{project_id}/style-profile |
| projects.distill | 提炼文风档案 | update | confirm | record | POST /api/projects/{project_id}/style-profile/distill |
| projects.preview | 预览文风效果 | read | automatic | record | POST /api/projects/{project_id}/style-profile/preview |
| projects.versions | 列出文风版本 | read | automatic | response | GET /api/projects/{project_id}/style-profile/versions |
| revision_patches.get_patch | 读取修订补丁 | read | automatic | response | GET /api/revision-patches/{patch_id} |
| chapters.list_patches | 列出修订补丁 | read | automatic | response | GET /api/chapters/{chapter_id}/revision-patches |
| chapters.create_patch | 创建修订补丁 | create | automatic | record | POST /api/chapters/{chapter_id}/revision-patches |
| revision_patches.confirm_patch | 确认修订补丁 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| revision_patches.reject_patch | 拒绝修订补丁 | update | confirm | record | POST /api/revision-patches/{patch_id}/reject |
| chat.create_session | 新建会话（规格 26.4 接口 1）。 | create | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.list_sessions | 列出会话（规格 26.4 接口 2）。 | read | excluded | response | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.delete_session | 删除某个会话（规格 26.4 接口 3）。 | delete | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.list_messages | 取消息历史（规格 26.4 接口 4）。 | read | excluded | response | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.send_message | 发送消息（规格 26.4 接口 5）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.send_message_agentic | 发送消息，让模型自己用工具查、问、提交（规格 4.2、4.3）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.workspace_steps | 读取执行步骤 | read | excluded | response | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.workspace_attachment | 上传会话附件 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.read_workspace_attachment | 读取当前会话附件正文。按 next_offset 继续读取，直到为空；不写入设定库。 | read | automatic | response | GET /api/chat/sessions/{session_id}/attachments/{attachment_id}/text |
| chat.workspace_decision | 批准或拒绝操作 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.cancel_agentic | 停止对话执行 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.stream_response | 发送消息并以 SSE 流式接收回复（规格 26.4 接口 6）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.structure_message | 把某条 AI 回复整理成设定提案卡。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.debug_intent | 单独跑意图分类（规格 26.4 接口 7）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.execute_action | 执行 Action Card（规格 26.4 接口 8）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.confirm_action | 确认操作请求（前端点「确认」按钮时调用）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.edit_action | 编辑待确认操作 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.reject_action | 拒绝操作请求（前端点「拒绝」按钮时调用）。 | update | excluded | not_verified | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| chat.check_coldstart | 冷启动 8 步检测与引导（规格 29.1）。 | read | excluded | response | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| prompts.list_prompts | 列出提示词 | read | automatic | response | GET /api/prompts |
| prompts.get_prompt_meta | 读取提示词信息 | read | automatic | response | GET /api/prompts/{agent_id} |
| prompts.get_prompt_version | 读取提示词版本 | read | automatic | response | GET /api/prompts/{agent_id}/versions/{version} |
| prompts.create_prompt_version | 创建提示词版本 | configuration | confirm | record | POST /api/prompts/{agent_id}/versions |
| prompts.update_current_version | 切换提示词版本 | configuration | confirm | record | PUT /api/prompts/{agent_id}/current-version |
| agent_customizations.get | 读取职责自定义 | read | automatic | response | GET /api/agent-customizations/{agent_id} |
| agent_customizations.put | 保存职责自定义 | configuration | confirm | record | PUT /api/agent-customizations/{agent_id} |
| agent_customizations.import_skill | 导入技能 | configuration | confirm | record | POST /api/agent-customizations/skills/import |
| agent_customizations.edit_skill | 编辑技能 | configuration | confirm | record | PUT /api/agent-customizations/skills/{skill_id} |
| projects.list_outline | 按层级、分层与章节范围查询三级大纲（规格 26.3）。 | read | automatic | response | GET /api/projects/{project_id}/outline |
| projects.list_stalled_lines | 停滞叙事线告警（规格 12.3）。 | read | automatic | response | GET /api/projects/{project_id}/narrative-lines/stalled |
| projects.check_consistency | 只读校验大纲投影与叙事线投影。**不修复任何东西。** | read | automatic | response | GET /api/projects/{project_id}/outline/consistency |
| projects.rebuild_line_projections | 按权威资产重建叙事线投影。**只有显式调用才会重建。** | update | confirm | record | POST /api/projects/{project_id}/narrative-lines/rebuild |
| projects.propose_first_volume | 第 5 步：生成第一卷卷纲提案，等用户确认（规格 29.1 第 5 步）。 | create | automatic | proposal | POST /api/projects/{project_id}/outline/coldstart/volume |
| projects.propose_first_near_term | 第 6 步：生成前 5 章近纲提案，等用户确认（规格 29.1 第 6 步）。 | create | automatic | proposal | POST /api/projects/{project_id}/outline/coldstart/near-term |
| projects.propose_rolling_near_term | 按已提交章节滚动更新未写近纲，仍只创建 pending 提案。 | create | automatic | proposal | POST /api/projects/{project_id}/outline/near-term/roll |
| projects.propose_volume_revision | 由大纲导演对既有 Plan 卷纲提出修订建议，产出待确认提案。 | create | automatic | proposal | POST /api/projects/{project_id}/outline/volume/revise |
| outline.propose_manual_outline_edit | 把用户手工编辑转成 pending 变更单据，**不会立即生效**。 | update | confirm | proposal | PUT /api/outline/{outline_reference} |
| outline.apply_proposal | 应用已确认的大纲 Patch。 | update | confirm | record | POST /api/outline/proposals/{request_id}/apply |
| jobs.list_jobs | 列出任务 | read | automatic | response | GET /api/jobs |
| jobs.unfinished | 列出未完成任务 | read | automatic | response | GET /api/jobs/unfinished |
| jobs.get_job | 读取任务 | read | automatic | response | GET /api/jobs/{job_id} |
| jobs.stream_job | 订阅任务事件 | read | excluded | response | 会话与审批控制由作者入口处理；助手不得递归调用或订阅无限事件流。 |
| jobs.workflow_state | 读取任务产物 | read | automatic | response | GET /api/jobs/{job_id}/workflow-state |
| jobs.pause | 暂停任务 | update | confirm | record | POST /api/jobs/{job_id}/pause |
| jobs.resume | 继续任务 | update | confirm | record | POST /api/jobs/{job_id}/resume |
| jobs.cancel | 取消任务 | update | confirm | record | POST /api/jobs/{job_id}/cancel |
| jobs.dismiss | 把一条已结束的任务从首页待办里划掉。 | update | confirm | record | POST /api/jobs/{job_id}/dismiss |
| jobs.rerun_node | 重跑节点 | update | confirm | record | POST /api/jobs/{job_id}/rerun-node |
| jobs.resolve_interrupt | 处理人审中断 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| jobs.candidates | 列出候选稿 | read | automatic | response | GET /api/jobs/{job_id}/candidates |
| jobs.select_candidate | 选择候选稿 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| jobs.findings | 读取审稿意见 | read | automatic | response | GET /api/jobs/{job_id}/findings |
| jobs.blueprint | 读取章节蓝图 | read | automatic | response | GET /api/jobs/{job_id}/blueprint |
| jobs.context_packet | 读取任务上下文 | read | automatic | response | GET /api/jobs/{job_id}/context-packet |
| jobs.chapter_summary | 一次总结任务的结果。 | read | automatic | response | GET /api/jobs/{job_id}/summary |
| jobs.fallback_offer | 这个任务失败了，可以换哪些模型重试。 | read | automatic | response | GET /api/jobs/{job_id}/fallback-offer |
| jobs.retry_with_fallback | 用户选定候选后，改用它重试失败的那个节点。 | update | confirm | record | POST /api/jobs/{job_id}/retry-with-fallback |
| jobs.resume_from_checkpoint | 从检查点继续 | update | confirm | record | POST /api/jobs/{job_id}/resume-from-checkpoint |
| chapters.generate_chapter | 生成章节 | start_job | automatic | job | POST /api/chapters/{chapter_id}/generate |
| chapters.generate_blueprint | 生成章节蓝图 | start_job | automatic | job | POST /api/chapters/{chapter_id}/blueprint |
| chapters.update_blueprint | 修改章节蓝图 | update | confirm | record | PUT /api/chapters/{chapter_id}/blueprint |
| chapters.review_chapter | 审阅章节 | start_job | automatic | job | POST /api/chapters/{chapter_id}/review |
| chapters.get_three_perspective_review | 按当前稿件真实完成的流程展示综合审稿或历史三视角。 | read | automatic | response | GET /api/chapters/{chapter_id}/review |
| chapters.revise_chapter | 修订章节 | start_job | automatic | job | POST /api/chapters/{chapter_id}/revise |
| selection.polish | 润色选区 | start_job | automatic | job | POST /api/selection/polish |
| selection.rewrite | 重写选区 | start_job | automatic | job | POST /api/selection/rewrite |
| selection.expand | 扩写选区 | start_job | automatic | job | POST /api/selection/expand |
| selection.continue_prose | 从光标处续写。 | start_job | automatic | job | POST /api/selection/continue |
| selection.summarize | 总结整章或一段选区。不给选区就总结整章。 | start_job | automatic | job | POST /api/selection/summarize |
| chapters.extract_chapter_memory | 提取章节记忆 | start_job | automatic | job | POST /api/chapters/{chapter_id}/extract-memory |
| chapters.prepare_commit | 准备章节定稿 | update | automatic | record | POST /api/chapters/{chapter_id}/prepare-commit |
| projects.summary_health | 查看摘要状态 | read | automatic | response | GET /api/projects/{project_id}/summary-health |
| chapters.rebuild_summary | 重建章节摘要 | update | confirm | record | POST /api/chapters/{chapter_id}/summary/rebuild |
| chapters.commit_chapter | 提交 Canon，并默认在同一请求里跑完本章的提交后闭环。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| chapters.apply_memory_updates | 已提交章节：把用户勾选的记忆更新写入 Canon。 | update | interface | not_verified | 通过现有提案/审核界面处理，通用工具不得替代作者确认正式内容。 |
| projects.list_unapplied_memory_updates | 全项目未应用的 MemoryPatch 更新，按实体聚合。 | read | automatic | response | GET /api/projects/{project_id}/unapplied-memory-updates |
| conflicts.mark_intentional | 标记有意冲突 | update | confirm | record | POST /api/conflicts/{conflict_id}/mark-intentional |
| postcommit_tasks.list_postcommit_tasks | 列出定稿后任务 | read | automatic | response | GET /api/postcommit-tasks |
| postcommit_tasks.run_postcommit_tasks | 受控的前台批量执行入口（规格第 16 章）。 | update | confirm | record | POST /api/postcommit-tasks/run |
| postcommit_tasks.list_postcommit_audits | 查询后处理执行审计（迁移 012）。 | read | automatic | response | GET /api/postcommit-tasks/audits |
| postcommit_tasks.retry_postcommit_task | 重试定稿后任务 | update | confirm | record | POST /api/postcommit-tasks/{task_id}/retry |
| projects.agent_center | 读取职责中心 | read | automatic | response | GET /api/projects/{project_id}/agent-center |
| chapters.list_chapter_findings | 某章的审校意见（右栏 Findings 面板）。 | read | automatic | response | GET /api/chapters/{chapter_id}/findings |
| chapters.get_review_report | 章节审核报告（设计稿图 1 右下角）。 | read | automatic | response | GET /api/chapters/{chapter_id}/review-report |
| chapters.get_finding_matrix | 章节维度状态矩阵：严重度 × 类别。 | read | automatic | response | GET /api/chapters/{chapter_id}/finding-matrix |
| chapters.get_ai_style_findings | AI 味整改项（`category = 'ai_style'`）。 | read | automatic | response | GET /api/chapters/{chapter_id}/ai-style |
| projects.get_foreshadow_reminders | 伏笔到期提醒（规格 7.1 到期告警、11.2 第 7 项）。 | read | automatic | response | GET /api/projects/{project_id}/foreshadow-reminders |
| projects.get_story_health | 故事健康报告：确定性计数快照（规格第 16 章第 8 项）。 | read | automatic | response | GET /api/projects/{project_id}/story-health |
| projects.get_naming_consistency | 设定库内部的命名冲突：重名、同人异名、别名冲突（规格 24.3 第 9 项）。 | read | automatic | response | GET /api/projects/{project_id}/naming-consistency |
| chapters.get_activity_log | 某一章的创作日志，倒序（规格 18.1 底部控制台运行日志）。 | read | automatic | response | GET /api/chapters/{chapter_id}/activity-log |
| jobs.get_job_node_events | 一次任务的节点执行时间线（Agent 中心「当前工作流」）。 | read | automatic | response | GET /api/jobs/{job_id}/node-events |
| usage.get_usage_summary | token 与费用统计（规格 18.1 底部控制台 token 用量）。 | read | automatic | response | GET /api/usage/summary |
| dashboard.get_dashboard | 驾驶舱数据。 | read | automatic | response | GET /api/dashboard |
| projects.get_project_stats | 读取作品统计 | read | automatic | response | GET /api/projects/{project_id}/stats |
| memory.get_status | 记忆系统状态。 | read | automatic | response | GET /api/memory/status |
| memory.bind_embedding | 绑定或解绑 embedding 槽位。`model_config_id` 为 null 表示解绑。 | update | confirm | record | PUT /api/memory/embedding |
| memory.test_embedding | 实测一次 embedding 调用。 | update | confirm | record | POST /api/memory/embedding/test |
| memory.rebuild_index | 重建这个项目的向量索引。 | update | confirm | record | POST /api/memory/projects/{project_id}/rebuild |
| knowledge.overview | 知识库一页的全部状态。 | derived_write | automatic | record | 现有查询会补建内置知识库，只有执行模式可调用。 |
| knowledge.import_document | 导入一份资料。 | update | confirm | document | POST /api/knowledge/{project_id}/documents |
| knowledge.import_from_url | 从一个网址导入资料。 | update | confirm | document | POST /api/knowledge/{project_id}/documents/from-url |
| knowledge.search | 检索测试：拿一句查询词真发一次语义检索。 | derived_write | automatic | response | 当前检索会补建内置知识库并可能发起 embedding 调用；请在执行模式下使用。 |
| knowledge.document_content | 单份原文按需加载，按作品校验，避免列表带回所有正文。 | read | automatic | response | GET /api/knowledge/{project_id}/documents/{document_id}/content |
| knowledge.list_libraries | 这个项目的知识库清单。内置库在这里被懒补出来，所以首次调用会写库。 | derived_write | automatic | record | 现有查询会补建内置知识库，只有执行模式可调用。 |
| knowledge.create_library | 新建一个知识库。重名返回 400 加中文说明。 | create | automatic | library | POST /api/knowledge/{project_id}/libraries |
| knowledge.update_library | 改名、改说明、开关检索。只改传进来的字段。 | update | confirm | record | PATCH /api/knowledge/{project_id}/libraries/{library_id} |
| knowledge.delete_library | 删掉一个知识库。里面的资料迁到「外部资料」，不删（见服务层文档）。 | delete | confirm | record | DELETE /api/knowledge/{project_id}/libraries/{library_id} |
| knowledge.list_embedding_options | 能给知识库绑的模型配置。 | read | automatic | response | GET /api/knowledge/{project_id}/embedding-options |
| knowledge.set_library_embedding | 给这个库指定 embedding 模型，`model_config_id: null` = 改回跟随全局。 | update | confirm | record | PUT /api/knowledge/{project_id}/libraries/{library_id}/embedding |
| knowledge.list_chunks | 一份资料的切块状态。不返回正文（规格 19.3）。 | read | automatic | response | GET /api/knowledge/documents/{document_id}/chunks |
| knowledge.reindex | 重建这份资料还没索引的块。 | update | confirm | record | POST /api/knowledge/documents/{document_id}/reindex |
| knowledge.delete_document | 删掉一份资料：向量、切块、库记录、原始文件。 | delete | confirm | record | DELETE /api/knowledge/documents/{document_id} |
| projects.list_references | 读取章节引用 | read | automatic | response | GET /api/projects/{project_id}/chapters/{chapter_id}/references |
| projects.add_reference | 添加章节引用 | update | confirm | record | POST /api/projects/{project_id}/chapters/{chapter_id}/references |
| projects.remove_reference | 移除章节引用 | delete | confirm | record | DELETE /api/projects/{project_id}/chapters/{chapter_id}/references/{reference_id} |
| projects.create_session | 建一次导入会话并算好切块计划。**不调用任何模型。** | create | confirm | record | POST /api/projects/{project_id}/setting-imports |
| projects.list_sessions | 这个项目的导入历史。空列表不是错误。 | read | automatic | response | GET /api/projects/{project_id}/setting-imports |
| setting_imports.get_session | 读取导入会话 | read | automatic | response | GET /api/setting-imports/{session_id} |
| setting_imports.delete_session | 删导入记录。**已抽出的提案不删**——那些是用户的东西。 | delete | confirm | record | DELETE /api/setting-imports/{session_id} |
| setting_imports.run_chunk | 跑一块。不给 `chunk_id` 时取序号最小的待办块。 | update | confirm | record | POST /api/setting-imports/{session_id}/run |
| setting_imports.chunk_source | 看某一块的原文。 | read | automatic | response | GET /api/setting-imports/{session_id}/chunks/{chunk_id}/source |
| setting_imports.cancel | 停下这次导入。已抽出的提案不动，剩下的块留着可以继续。 | update | confirm | record | POST /api/setting-imports/{session_id}/cancel |
| setting_imports.retry_failed | 把失败的块放回待办。`skipped` 的块不动——那些确实没有设定。 | update | confirm | record | POST /api/setting-imports/{session_id}/retry-failed |
| projects.preview_manuscript_imports | 预览分章结果。**不写库，不调模型。** | read | automatic | record | POST /api/projects/{project_id}/manuscript-imports/preview |
| projects.commit | 确认导入。整次导入在一个事务里，任何一章失败都不写。 | update | confirm | record | POST /api/projects/{project_id}/manuscript-imports |
| editorial.get_status | 编辑部状态。 | read | automatic | response | GET /api/editorial/status |
| assistant_tasks.create | 创建后台助手任务 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.list | 读取助手任务列表 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.get | 读取助手任务状态 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.resume | 继续原助手任务 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.pause | 暂停助手任务 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.revise | 追加助手任务要求 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.command_receipt | 界面设置保存回执 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| projects.read_evidence | 调查章节与设定证据 | read | automatic | response | GET /api/projects/{project_id}/evidence |
| assistant_tasks.command_claim | 派发界面命令 | control | excluded | not_verified | 任务控制只接受作者从界面发起，模型不能递归启动或自行继续任务。 |
| assistant_tasks.history | 分页读取助手历史 | control | excluded | not_verified | 任务历史供作者界面使用，助手通过 read_task_record 查询本任务记录。 |
| assistant_tasks.steps | 分页读取原任务执行记录 | control | excluded | not_verified | 任务历史供作者界面使用，助手通过 read_task_record 查询本任务记录。 |
| assistant_tasks.cancel | 停止助手及所属子任务 | control | excluded | not_verified | 停止范围必须由作者从任务面板选择，模型不能停止自己的授权控制面。 |
| assistant_tasks.proposal_decision | 确认助手大纲提案 | control | excluded | not_verified | 审批由作者在助手界面完成；模型不能批准自己的提案。 |

## 前端主要操作

| 命令 | 功能 | 接入状态 | 源文件 |
|---|---|---|---|
| preferences.theme | 切换深浅主题 | 已接入设备落盘、回读与持久化回执 | frontend/src/hooks/useTheme.ts |
| preferences.prose | 正文字号、字体与排版 | 已接入字号、字体、行距、页面宽度及幂等回执 | frontend/src/hooks/useProsePreferences.ts |
| preferences.editor | 编辑器显示选项 | 已接入目标、字数、AI 标记、行号开关及落盘回执 | frontend/src/hooks/useEditorDisplay.ts |
| workspace.navigate | 切换章节与功能页面 | 已接入当前作品的章节定位、离开保护和持久化回执；跨作品先由作者切换 | frontend/src/layouts/DesktopShell.tsx |
| workspace.overlay | 打开设定、大纲及任务结果 | 按真实资产、资料与任务 ID 定位成果；支持大纲正文、原文与原任务人审，沿用离开保护和回执 | frontend/src/layouts/OverlayRouter.tsx |
| attachment.select | 选择本机附件 | 需要作者选择文件 | frontend/src/features/dock/AiDock.tsx |
| archive.download | 下载导出文件 | 需要浏览器下载交互 | frontend/src/features/dock/WorkspaceSteps.tsx |
