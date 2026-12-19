"""文笔控制链路的守卫测试。

## 这个文件在守什么

写手此前收到的唯一「风格」输入是采样温度：prompt 的规则全是结构合规
（遵蓝图、覆节拍、埋伏笔、别违约束），句子层指导为零，`style_reminder.md`
是没有任何 prompt 引用的死文件，`StyleProfile` / `CraftReference` 只用于
事后检测与阈值判定，生成端看不到。

后果不是「偶尔写得平」，而是**结构必然合规、文笔完全随模型默认分布**，
而后者正是「AI 味」的定义。这类缺陷不会让任何测试变红——它只在读者
弃书时才显形，所以必须由测试钉住接线本身。

下面每个测试对应一处「断了就退回原状」的接缝。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parent.parent
_PROMPTS = _BACKEND / "prompts"


def _prompt_text(agent_id: str, version: str = "v1") -> str:
    return (_PROMPTS / agent_id / f"{version}.md").read_text(encoding="utf-8")


#: 整章写作的两份模板。v2（纯文本，当前默认）与 v1（JSON，作者可固定）的创作规则
#: 相同，文笔守卫两份都要钉：只钉 v1 的话，实际生效的那份退化了也不会红。
_WHOLE_CHAPTER_VERSIONS = ("v1", "v2")


class TestStyleReminderIsReferenced:
    """`shared/style_reminder.md` 必须被写手引用。

    它曾长期无人引用，且 `prompt_registry.py` 自己在注释里承认这件事。
    一个没人引用的文风片段等于没有文风要求。
    """

    @pytest.mark.parametrize("version", _WHOLE_CHAPTER_VERSIONS)
    def test_prose_writer_references_style_reminder(self, version: str) -> None:
        text = _prompt_text("prose_writer", version)
        assert "{{style_reminder}}" in text, (
            "prose_writer 没有引用 {{style_reminder}}。"
            "断了这条引用，写手就回到「只有结构约束、没有句子层要求」的状态。"
        )

    def test_style_reminder_covers_sentence_level_requirements(self) -> None:
        """片段本身必须真的包含句子层要求，不能只是「按风格档案写」。

        原版 5 条全是「跟谁一致」（照档案、沿用语感、别改事实、别模板化、
        别切视角），没有一条讲「怎么写才不平」。模型拿到那 5 条，在没有
        档案时等于没拿到任何指导。
        """
        text = (_PROMPTS / "shared" / "style_reminder.md").read_text(encoding="utf-8")
        # 每一项都是「读起来像不像人写的」的实际落点，缺一项都会留下缺口。
        required = {
            "句长": "句长起伏（连续三句字数接近就是催眠）",
            "总结句": "禁止用总结句代替场景（AI 味的最大来源）",
            "对白": "对白区分度（遮住名字能否认出是谁）",
            "副词": "少用解释性副词",
            "段落": "段落长度变化",
        }
        missing = [why for token, why in required.items() if token not in text]
        assert not missing, f"style_reminder.md 缺少这些句子层要求：{missing}"

    def test_style_reminder_lists_forbidden_connectives(self) -> None:
        """禁用清单必须与 AI 味词表对得上。

        两处各写一份、内容不一致时，写手被要求避免的词与检测器实际扫的词
        会不同——用户看到的现象是「明明按要求写了却还是被报 AI 味」。
        """
        text = (_PROMPTS / "shared" / "style_reminder.md").read_text(encoding="utf-8")
        for word in ("首先", "其次", "然后", "最后", "总之", "综上所述",
                     "值得注意的是", "需要指出的是", "显而易见", "毋庸置疑",
                     "不言而喻", "换句话说"):
            assert word in text, (
                f"style_reminder.md 的禁用清单缺「{word}」，"
                "而 AI 味检测器会扫它——写手不知道要避开，检测器却会报。"
            )


class TestProseWriterPromptHasCraftGuidance:
    """写手 prompt 必须包含文笔指导，不能只有结构合规。"""

    @pytest.mark.parametrize("version", _WHOLE_CHAPTER_VERSIONS)
    def test_declares_style_inputs(self, version: str) -> None:
        text = _prompt_text("prose_writer", version)
        for variable in ("{{style_profile}}", "{{craft_reference}}"):
            assert variable in text, (
                f"prose_writer 的 INPUT 缺 {variable}。"
                "缺了它，用户配的风格档案与创作基线只用于事后检测，"
                "写的时候拿不到——「爽点间隔 2400 字」这类要求只能被审出来，"
                "无法被遵守。"
            )

    @pytest.mark.parametrize("version", _WHOLE_CHAPTER_VERSIONS)
    def test_forbids_summary_sentences_and_connectives(self, version: str) -> None:
        """两条最高频的 AI 味写法必须在禁止事项里点名。"""
        text = _prompt_text("prose_writer", version)
        assert "总结句" in text, "prose_writer 没有禁止用总结句代替场景。"
        assert "论述文连接词" in text, "prose_writer 没有禁止论述文连接词开头。"

    @pytest.mark.parametrize("version", _WHOLE_CHAPTER_VERSIONS)
    def test_has_flat_counterexample(self, version: str) -> None:
        """必须有「蓝图全中但文笔平庸」的反例。

        这是本 prompt 最重要的一个示例：只给「违反蓝图」的反例，等于告诉
        模型「不违反蓝图就算合格」。旧版正例本身是及格线网文，说明文字只
        解释钩子结构、不解释文笔——等于在教模型写平庸。

        v2 输出纯文本，反例围栏是 `text-bad`；v1 是 `json-bad`。
        """
        text = _prompt_text("prose_writer", version)
        marker = "json-bad" if version == "v1" else "text-bad"
        assert marker in text, f"prose_writer/{version} 没有任何反例。"
        # 反例必须明说「没有事实/逻辑错误但仍被退回」，否则模型会以为
        # 只要不出错就行。
        assert "没有任何事实、逻辑或设定错误" in text, (
            "prose_writer 缺少「结构合规但文笔平庸」的反例。"
            "只有「违反蓝图」类反例时，模型会把「不违反蓝图」当成达标线。"
        )

    def test_positive_example_word_count_is_accurate(self) -> None:
        """正例里的 word_count / paragraph_count 必须与正文一致。

        示例里的数字算错，等于在教模型算错——而 `word_count` 会被章节详情
        接口用来判「严重超短 = 写手没写完」（规格 29.3）。
        """
        import re

        text = _prompt_text("prose_writer")
        # 取第一个合规 json 块（正例）。
        match = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
        assert match, "prose_writer 找不到正例的 json 块。"
        payload = json.loads(match.group(1))
        content = payload["content"]

        actual_paragraphs = len([p for p in content.split("\n\n") if p.strip()])
        assert payload["paragraph_count"] == actual_paragraphs, (
            f"正例 paragraph_count 写的是 {payload['paragraph_count']}，"
            f"实际 {actual_paragraphs} 段。"
        )
        # 中文字符数，不含标点与空格 —— 与 prompt 里给的定义一致。
        actual_words = len(re.findall(r"[一-鿿]", content))
        assert payload["word_count"] == actual_words, (
            f"正例 word_count 写的是 {payload['word_count']}，"
            f"实际中文字符 {actual_words} 个。"
        )


class TestReviewersProduceFlat:
    """读者视角与编辑视角必须被要求产出 `flat`（增补文档 4.3）。

    质量网关为平庸设了阈值，但阈值只有在有人产出 flat 时才起作用。
    审校 prompt 不要求报 flat 时，网关那段代码永远不会被触发——
    这是「加了机制但没接上」的典型形态，且不会有任何测试变红。
    """

    @pytest.mark.parametrize("agent_id", ["reviewer_reader", "reviewer_editor"])
    def test_prompt_requires_flat_findings(self, agent_id: str) -> None:
        text = _prompt_text(agent_id)
        assert "flat" in text, f"{agent_id} 完全没提 flat。"
        assert "finding_kind" in text, f"{agent_id} 没说明 finding_kind 怎么填。"
        # 必须解释「无错也要报」，否则模型找不出错就交白卷。
        assert "没有错误" in text or "无错" in text, (
            f"{agent_id} 没有说明「无错但未达到应有效果」也必须报。"
            "缺这句时，模型会把「找不出错」当成「这章合格」。"
        )

    @pytest.mark.parametrize("agent_id", ["reviewer_reader", "reviewer_editor"])
    def test_prompt_explains_flat_severity_semantics(self, agent_id: str) -> None:
        """flat 的 severity 语义与 defect 不同，必须写清。

        不写清的后果：模型会按「错误严重度」给 flat 打分，而 flat/blocker
        的语义是「该段无法完成叙事功能」——两者不是一回事，打错分会让
        网关的阈值失去意义。
        """
        text = _prompt_text(agent_id)
        assert "叙事功能" in text, (
            f"{agent_id} 没有说明 flat/blocker = 无法完成叙事功能。"
        )

    def test_professional_reviewer_stays_defect_only(self) -> None:
        """专业视角保持只报 defect（增补文档 4.3 明确分工）。

        三个视角都报 flat 会让同一处平庸被报三遍，直接冲垮网关阈值。
        """
        text = _prompt_text("reviewer_professional")
        assert "flat" not in text, (
            "reviewer_professional 出现了 flat。增补文档 4.3 规定"
            "只有读者视角与编辑视角产出 flat，专业视角只报 defect——"
            "三个视角都报会让同一处平庸被计三次。"
        )


class TestReviserHandlesFlat:
    """修订 Agent 必须知道 flat 与 defect 的改法不同。"""

    def test_distinguishes_flat_from_defect(self) -> None:
        text = _prompt_text("reviser")
        assert "finding_kind" in text, "reviser 不看 finding_kind，无法区分改法。"
        assert "重写" in text, (
            "reviser 没说明 flat 类要重写这一段。"
            "flat 说的是原文写法不行，微调用词等于没改。"
        )

    def test_minimality_rule_carves_out_flat(self) -> None:
        """「保留原文风格与用词」这条必须为 flat 开口子。

        不开口子会与 flat 类修订直接冲突：flat 指的就是原文写法不行，
        而这条规则要求保留原用词——两条同时生效时模型只能选一条服从，
        实测会选「最小化」（那是更明确的指令），于是 flat 永远改不掉。
        """
        text = _prompt_text("reviser")
        assert "对 `flat` 类不适用" in text, (
            "reviser 的「保留原文风格与用词」没有为 flat 类开例外，"
            "会与 flat 修订要求冲突。"
        )
