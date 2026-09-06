"""测试 prompt_loader 模块（规格 28 章）。

覆盖：
- 占位符替换（shared fragments + context variables）
- 替换顺序（先 shared，再 context）
- meta.yaml 解析（temperature_hint）
- 错误处理（文件不存在、未解析的占位符）
"""

import pytest

from agents.prompt_loader import load_prompt, load_prompt_metadata


class TestLoadPrompt:
    """测试 load_prompt() 占位符替换。"""

    def test_replace_shared_fragments(self):
        """shared fragments 替换（{{output_format_json}} 等）。"""
        result = load_prompt(
            agent_id="intent_dispatcher",
            context={
                "user_message": "测试消息",
                "recent_turns": "",
                "context_packet": "",
                #: 迁移 019 之后 intent_dispatcher 的 prompt 多了这个占位符
                #: （界面档位「回答/写正文」作为先验传进去）。加载器对未解析的
                #: 占位符是硬失败，所以这里必须给 —— 生产路径上
                #: `IntentDispatcherAgent.run` 的默认值是空串。
                "requested_action": "",
                "intent_catalog": "- casual_chat: 闲聊",
                "output_schema": "{}",
            },
            version="v1",
        )

        # 检查 {{output_format_json}} 被替换成了 shared/output_format_json.md 的内容
        assert "只输出一个 JSON 对象" in result
        assert "不要加 markdown 代码围栏" in result
        # 原始占位符不应出现
        assert "{{output_format_json}}" not in result

    def test_replace_context_variables(self):
        """context variables 替换（{{user_message}} 等）。"""
        result = load_prompt(
            agent_id="intent_dispatcher",
            context={
                "user_message": "这是用户消息",
                "recent_turns": "历史对话",
                "context_packet": "上下文包",
                #: 迁移 019 之后 intent_dispatcher 的 prompt 多了这个占位符
                #: （界面档位「回答/写正文」作为先验传进去）。加载器对未解析的
                #: 占位符是硬失败，所以这里必须给 —— 生产路径上
                #: `IntentDispatcherAgent.run` 的默认值是空串。
                "requested_action": "",
                "intent_catalog": "意图清单",
                "output_schema": "输出 Schema",
            },
            version="v1",
        )

        # 检查所有 context variables 都被替换
        assert "这是用户消息" in result
        assert "历史对话" in result
        assert "上下文包" in result
        assert "意图清单" in result
        assert "输出 Schema" in result

        # 原始占位符不应出现
        assert "{{user_message}}" not in result
        assert "{{recent_turns}}" not in result

    def test_replacement_order(self):
        """替换顺序：先 shared fragments，再 context variables。

        如果顺序反了，shared fragment 里的内容可能被误替换。
        """
        result = load_prompt(
            agent_id="intent_dispatcher",
            context={
                "user_message": "测试",
                "recent_turns": "",
                "context_packet": "",
                #: 迁移 019 之后 intent_dispatcher 的 prompt 多了这个占位符
                #: （界面档位「回答/写正文」作为先验传进去）。加载器对未解析的
                #: 占位符是硬失败，所以这里必须给 —— 生产路径上
                #: `IntentDispatcherAgent.run` 的默认值是空串。
                "requested_action": "",
                "intent_catalog": "清单",
                "output_schema": "{}",
            },
            version="v1",
        )

        # shared/output_format_json.md 内容应该完整出现，
        # 不应该因为 context 里有同名键而被部分替换
        assert "只输出一个 JSON 对象" in result

    def test_unresolved_placeholder_raises_error(self):
        """未解析的占位符应该抛异常。"""
        with pytest.raises(ValueError, match="未解析的占位符"):
            load_prompt(
                agent_id="intent_dispatcher",
                context={
                    "user_message": "测试",
                    # 故意缺少 recent_turns, context_packet 等
                },
                version="v1",
            )

    def test_prompt_file_not_found(self):
        """prompt 文件不存在应该抛异常。"""
        with pytest.raises(FileNotFoundError, match="Prompt 文件不存在"):
            load_prompt(
                agent_id="nonexistent_agent",
                context={},
                version="v1",
            )

    def test_version_not_found(self):
        """指定的版本不存在应该抛异常。"""
        with pytest.raises(FileNotFoundError, match="Prompt 文件不存在"):
            load_prompt(
                agent_id="intent_dispatcher",
                context={},
                version="v999",
            )

    def test_setting_structurer_prompt(self):
        """测试 setting_structurer 的 prompt 加载。"""
        result = load_prompt(
            agent_id="setting_structurer",
            context={
                "source_text": "设定：角色A",
                "target_asset_type": "character",
                "context_packet": "",
                "asset_type_catalog": "- character: 角色",
                "asset_payload_fields": "### character — 角色\n- 必填：无",
                "output_schema": "{}",
            },
            version="v1",
        )

        # 检查关键内容
        assert "设定整理员" in result
        assert "设定：角色A" in result
        assert "- character: 角色" in result
        # 字段清单必须真的进 prompt：缺了它模型只能凭空造字段名，
        # 落库时 extra="forbid" 逐字拒收（实测一份文档的世界规则全灭）。
        assert "### character — 角色" in result


class TestLoadPromptMetadata:
    """测试 load_prompt_metadata() meta.yaml 解析。"""

    def test_load_intent_dispatcher_metadata(self):
        """加载 intent_dispatcher 的 meta.yaml。"""
        meta = load_prompt_metadata("intent_dispatcher")

        assert meta["agent_id"] == "intent_dispatcher"
        assert meta["current_version"] == "v1"
        assert meta["temperature_hint"] == 0.1
        assert meta["requires_json_output"] is True

    def test_load_setting_structurer_metadata(self):
        """加载 setting_structurer 的 meta.yaml。"""
        meta = load_prompt_metadata("setting_structurer")

        assert meta["agent_id"] == "setting_structurer"
        assert meta["current_version"] == "v1"
        # setting_structurer 也应该有 temperature_hint
        assert "temperature_hint" in meta

    def test_metadata_file_not_found(self):
        """meta.yaml 不存在应该抛异常。"""
        with pytest.raises(FileNotFoundError, match="元数据文件不存在"):
            load_prompt_metadata("nonexistent_agent")
