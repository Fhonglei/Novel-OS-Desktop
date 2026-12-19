"""写手必须知道目标字数，否则会按一个它没见过的数字被评判。

## 这个缺陷长什么样

用户在项目创作参数里设单章目标字数（`chapter_target_words`，规格 29.2，
数据库默认 3000）。章节详情接口按它判定字数（规格 29.3）：低于目标一半
返回 `severely_short`，文案是「不到目标 N 字的一半。这通常意味着正文没写完，
需要检查而不是直接提交」。

而写手此前收不到这个数：`write_prose()` 的入参里没有，提示词里的
`word_count` 只是**输出**字段（让它报告写了多少）。

于是：用户把目标改成 5000，写手依旧按自己的感觉写，然后被判超短——而那句
判定说的是「写手没写完」，把「配置没传达」说成了「执行失败」。排查方向
完全错，而且 UI 上那个输入框看起来是生效的。

## 为什么这条要跨层断言

节点不查库（架构守卫），所以目标字数只能由服务层算进 payload，再经
state → 节点 → 适配器 → Agent → 提示词。中间任何一环漏掉，症状都是
「写手不知道字数」，但修的位置完全不同。所以这里从两端各钉一次。
"""

from __future__ import annotations

import inspect

import pytest

from agents.prose_writer import ProseWriterAgent, _length_requirement


class TestLengthRequirementText:
    """渲染出来的篇幅要求本身。"""

    def test_states_target_and_acceptable_range(self) -> None:
        """给了目标与容差时，区间要摊开写。

        只给「±20%」要模型自己算，而算错的代价是整章重写。
        """
        text = _length_requirement(3000, 0.20)
        assert "3000" in text
        assert "2400" in text and "3600" in text

    def test_warns_about_blocking_threshold(self) -> None:
        """要说清低于一半会阻断提交。

        这是规格 29.3 的 blocker 档。不告诉模型的话，它无从判断「短一点」
        和「短到不能提交」的区别。
        """
        assert "一半" in _length_requirement(3000, 0.20)

    def test_missing_target_does_not_invent_a_number(self) -> None:
        """没有目标字数时不能编一个。

        写「约 3000 字」会把未配置的项目伪装成已配置：用户改了设置也看不出
        没生效。这与「不得静默回退到内置默认值」是同一条纪律。
        """
        text = _length_requirement(None, None)
        assert "3000" not in text
        assert "没有设定目标字数" in text

    def test_zero_is_treated_as_missing(self) -> None:
        """0 与 None 同等对待：都不是一个可执行的目标。"""
        assert "没有设定目标字数" in _length_requirement(0, 0.2)


class TestWiring:
    """跨层接线：两端各钉一次。"""

    def test_agent_accepts_target_words(self) -> None:
        """Agent 入口要收这个参数。"""
        params = inspect.signature(ProseWriterAgent.write_prose).parameters
        assert "chapter_target_words" in params
        assert "chapter_word_tolerance" in params

    @pytest.mark.parametrize("version", ["v1", "v2"])
    def test_prompt_declares_the_variable(self, version: str) -> None:
        """提示词模板要声明它，否则渲染时这个键会被丢掉。两份整章模板都要。"""
        from pathlib import Path

        prompt = (
            Path(__file__).resolve().parents[1]
            / "prompts" / "prose_writer" / f"{version}.md"
        ).read_text(encoding="utf-8")
        assert "{{length_requirement}}" in prompt

    def test_service_layer_puts_target_into_payload(self) -> None:
        """服务层必须把项目参数算进 payload。

        断言源码里那个键名清单：节点读的是 `intent_request` 顶层的同名键，
        服务层不放，节点就永远读到 None——而那看起来像「用户没设置」。
        """
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[1]
            / "services" / "chapter_operations_service.py"
        ).read_text(encoding="utf-8")
        assert '"chapter_target_words"' in source, (
            "chapter_operations_service 必须把 chapter_target_words 放进 payload："
            "节点不查库，不放就等于用户那个设置从未生效。"
        )
