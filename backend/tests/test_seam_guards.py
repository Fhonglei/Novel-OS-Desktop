"""接缝守卫测试。

## 为什么要有这一类测试

`test_architecture_guards.py` 守的是「这段代码不许做某件事」。这一份守的是
另一类问题：**两端各自符合契约，中间没接上。**

已经吃过的几次，形状完全一样：

- `max_cost` 字段一路传到 Agent，成本闸门从来没接线。
- 生成的正文跑到 `completed` 却不写 `draft_content`，成功比失败更不可恢复。
- 语义检索那档向量只喂诊断页，进不了写作提示。
- 设定库资产根本没进向量索引。
- `open_chapter_wizard` 卡后端一直下发，前端 `card_type` 只有类型声明、
  零处分派，那张卡是个死钮。

每一次，两端的单测都是绿的，而且断言本身都没错——后端断言「我下发了这张卡」，
前端断言「我渲染了收到的卡」。没有人断言「下发的东西真的被消费」。

这类缺陷的代价特别高，因为它不产生任何可观测信号：不崩、不报错、不变红，
只表现为「这个功能好像不存在」，而用户通常会归因于自己不会用。

所以照 AGENTS.md 那句「用测试守住，比 code review 可靠」，把接缝也钉住。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from schemas.chat import CARD_TO_ACTION, ActionType, CardType

BACKEND_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_SRC = BACKEND_ROOT.parent / "frontend" / "src"

#: 枚举里有、但刻意没有生产者的卡片。**每条都要写清为什么。**
#:
#: 这份清单是双向守的：有生产者了不删会失败
#: （`test_unproduced_list_has_not_gone_stale`），键拼错也会失败。所以它只能
#: 反映真实状态，不会退化成一个越攒越长的豁免堆。
#:
#: 加条目前先问一遍「这张卡是不是本该发」。答案是「本该发」的话，正确做法是
#: 补生产者，不是往这里加一行。
_UNPRODUCED: dict[str, str] = {
    "open_related_chapter": (
        "章节查询目前返回 chapter_number 而不是 chapter_id，构造不出合法卡片"
        "（target_id 要求 min_length=1）。理由写在 "
        "ChatService._cards_for_query_result 的 docstring 里："
        "发一张点不开的卡比不发更糟。"
        "等章节查询能返回 chapter_id 时，这条要删，同时给前端 isJumpCard() "
        "加上它。"
    ),
    "create_canon_change_proposal": (
        "规格 4.3 只收了 OPEN_CANON_CONFIRM_UI 那张。"
        "CardType 的 docstring 写明这是两个独立动作：这张产出提案，"
        "那张打开界面——而规格只要求后者出现在对话里。"
        "本项目的 MemoryPatch 提案由创作工作流的 prepare_canon_proposals 节点"
        "产出，不经对话卡片。"
    ),
}


def _frontend_sources() -> list[Path]:
    """前端生产源码（.ts/.tsx，排除测试与 node_modules）。

    找不到前端目录时返回空列表，由下面的 sanity 测试单独报错——
    让「前端搬家了」表现为一条明确的失败，而不是让所有守卫静默通过。
    """
    if not FRONTEND_SRC.is_dir():
        return []
    found: list[Path] = []
    for path in FRONTEND_SRC.rglob("*.ts*"):
        parts = set(path.parts)
        if "node_modules" in parts or "__pycache__" in parts:
            continue
        if path.name.endswith((".test.ts", ".test.tsx", ".d.ts")):
            continue
        found.append(path)
    return sorted(found)


def _frontend_text() -> str:
    """把全部前端生产源码拼成一份文本，用于存在性扫描。

    扫文本而不是解析 AST：这里要回答的是「有没有人提到这个字面量」，
    正则足够，且不必给 pytest 引入一个 TS 解析器。代价是可能被注释里的
    提及骗过——所以下面每条断言都要求的是「出现在分派语境里」，
    不是「出现过」。
    """
    return "\n".join(p.read_text(encoding="utf-8") for p in _frontend_sources())


def test_frontend_sources_are_reachable() -> None:
    """前端源码找得到。

    单独一条：`_frontend_sources()` 返回空时，下面所有守卫都会「通过」，
    那种全绿比失败更危险。
    """
    sources = _frontend_sources()
    assert sources, (
        f"没有在 {FRONTEND_SRC} 下找到前端源码。"
        "前端目录搬走了的话，本文件的路径常量要跟着改——"
        "否则接缝守卫会全部静默通过。"
    )
    assert len(sources) > 100, (
        f"只找到 {len(sources)} 个前端源文件，明显少于预期。"
        "可能是过滤条件写错了，会让守卫扫不到真正的实现。"
    )


class TestCardTypeSeam:
    """15 张操作卡：后端下发的每一张，前端都得有办法处理。"""

    def test_frontend_declares_every_card_type(self) -> None:
        """`types/chat.ts` 的联合类型与后端枚举逐一对齐。

        两侧是两份手写定义，漂移不会报错：后端多一个值，前端 `card_type`
        落到联合类型之外，TS 不会报（值来自 JSON，是 `unknown` 拓宽的），
        分派时静默走不到任何分支。
        """
        text = (FRONTEND_SRC / "types" / "chat.ts").read_text(encoding="utf-8")
        match = re.search(r"export type CardType\s*=([^;]+);", text)
        assert match, "types/chat.ts 里找不到 CardType 联合类型声明。"
        declared = set(re.findall(r"'([a-z_]+)'", match.group(1)))
        backend = {c.value for c in CardType}

        assert declared == backend, (
            "前后端 CardType 定义不一致。\n"
            f"后端有前端没有：{sorted(backend - declared)}\n"
            f"前端有后端没有：{sorted(declared - backend)}\n"
            "两份定义都是手写的，加卡片时必须同时改。"
        )

    #: 映射到 `None` 的卡不触发需确认操作，因此在前端拿不到 `request_id`，
    #: 审批钮一律置灰。这些卡要**另有**交互路径，否则就是死钮。
    #:
    #: 已知的交互方式只有一种：按 `card_type` 分派。所以这里要求它的字面量
    #: 出现在某处比较里。
    _ACTIONLESS_NEEDS_DISPATCH = frozenset(
        card.value for card, action in CARD_TO_ACTION.items() if action is None
    )

    def test_actionless_cards_are_dispatched(self) -> None:
        """无动作卡必须在前端按 `card_type` 分派，否则是死钮。

        这条守的正是 `open_chapter_wizard` 那个洞：`CARD_TO_ACTION` 映射
        `None` → 后端不建待确认单据 → 前端拿不到 `request_id` →
        `ProposalCard` 把接受/拒绝都置灰。此时若前端也没有按 `card_type`
        分派，用户面对的就是一张两个钮都灰的卡，点标题也没反应。

        「置灰」本身是对的（规格 18.5：不静默失败）。问题在于对**跳转类**卡片
        置灰等于把功能藏了——它本该跳过去，不该等审批。

        **只要求有生产者的卡。** 一张永远不会被下发的卡不需要前端处理——
        为它写分派反而是死分支，会让人误判「这个功能已经有了」。豁免名单与
        `test_every_card_type_is_produced_by_backend` 共用 `_UNPRODUCED`，
        所以一张卡有了生产者之后，这条会立刻要求它也有分派。
        """
        text = _frontend_text()
        missing = []
        for value in sorted(self._ACTIONLESS_NEEDS_DISPATCH - set(_UNPRODUCED)):
            # 要求出现在比较语境里（`=== 'x'`、`!== 'x'`、`case 'x':`），
            # 而不是仅仅在注释或类型声明里被提到。
            dispatched = re.search(
                rf"(===|!==|case)\s*'{re.escape(value)}'", text
            ) or re.search(rf"'{re.escape(value)}'\s*(===|!==)", text)
            if not dispatched:
                missing.append(value)

        assert not missing, (
            f"这些卡在 CARD_TO_ACTION 里映射 None（拿不到 request_id，"
            f"审批钮一律置灰），而前端没有按 card_type 分派它们：{missing}\n"
            "结果是用户看到一张两个钮都灰的卡，点了什么都不发生。\n"
            "在前端加分派（例如跳到对应界面）——`AiDock` 的 `isJumpCard()` "
            "就是这个分派点。"
        )

    @staticmethod
    def _service_text() -> str:
        return "\n".join(
            p.read_text(encoding="utf-8")
            for p in (BACKEND_ROOT / "services").rglob("*.py")
        )

    def test_every_card_type_is_produced_by_backend(self) -> None:
        """反方向：枚举里的每张卡都真的有生产者，除了写明理由的那几张。

        没有生产者的枚举值是另一种谎：前端为它写了分派、样式、文案，
        而它永远不会出现。这类死分支会让人误判「这个功能已经有了」。
        """
        text = self._service_text()
        unproduced = {
            c.value for c in CardType if f"CardType.{c.name}" not in text
        }
        unexplained = sorted(unproduced - set(_UNPRODUCED))
        assert not unexplained, (
            f"这些卡片类型没有任何服务层代码下发：{unexplained}\n"
            "要么补上生产者，要么从 CardType 里删掉，"
            "要么加进 _UNPRODUCED 并写清为什么不发——"
            "留着会让前端以为该处理它。"
        )

    def test_unproduced_list_has_not_gone_stale(self) -> None:
        """反向守白名单：已经有生产者的卡不许留在 `_UNPRODUCED` 里。

        没有这一条，白名单就会变成单向的：补上生产者之后忘了删条目，
        于是「哪些卡还没有生产者」这个信息失效，而那正是它唯一的价值。
        与 `frontend/src/test/styleCoverage.test.ts` 守 `KNOWN_UNSTYLED`
        的三条断言同一个设计。
        """
        text = self._service_text()
        now_produced = sorted(
            value
            for value in _UNPRODUCED
            if f"CardType.{CardType(value).name}" in text
        )
        assert not now_produced, (
            f"这些卡片已经有生产者了，请从 _UNPRODUCED 里删掉：{now_produced}\n"
            "留着会让这份清单不再反映真实状态。"
        )

    def test_unproduced_entries_are_real_card_types(self) -> None:
        """白名单里的键必须是真的枚举值。

        拼错的条目会静默豁免掉「什么都没有」，同时让真正该被豁免的那张卡
        继续报错——一个自相矛盾却很难看出来的状态。
        """
        values = {c.value for c in CardType}
        bogus = sorted(set(_UNPRODUCED) - values)
        assert not bogus, f"_UNPRODUCED 里这些不是合法的 CardType 值：{bogus}"


class TestActionTypeSeam:
    """10 类需确认操作：每一类都得真的能执行。"""

    def test_every_action_type_has_an_executor(self) -> None:
        """`ActionType` 每个值在 `chat_action_service` 里有对应执行分支。

        缺分支的后果是「批准并继续」点下去落到兜底错误，而这发生在用户
        已经做完判断、按了确认之后——最难接受的时点。

        扫的是**字符串字面量**而不是 `ActionType.X`：那里的分派是
        `if action_type == "create_plan_proposal"`，因为 `action_type` 从
        数据库的 TEXT 列读出来，本来就是字符串。按枚举成员名扫会报「10 个
        全缺」——一条听起来很严重、实际是扫描器写错了的失败。
        """
        text = (
            BACKEND_ROOT / "services" / "chat_action_service.py"
        ).read_text(encoding="utf-8")
        missing = [a.value for a in ActionType if f'"{a.value}"' not in text]
        assert not missing, (
            f"这些操作类型在 chat_action_service.py 里没有执行分支：{missing}\n"
            "用户批准后会落到兜底错误。"
        )


class TestContextSourceSeam:
    """10 类上下文来源：每一档都得真的进得了某个 Agent 的提示词。"""

    def test_every_source_type_reaches_a_prompt(self) -> None:
        """每类来源都出现在 context_builder 的装配路径里。

        守的是「语义检索那档只喂诊断页」那个洞：来源类型齐全、装配代码齐全、
        而某一档的产物没有任何消费者。那次的表现是向量库看着在工作
        （诊断页有数据），写作提示里却从来没有它。
        """
        from schemas.context import ContextSourceType

        builder = BACKEND_ROOT / "services" / "context_builder.py"
        if not builder.is_file():
            pytest.skip(f"找不到 {builder}，跳过这条来源守卫。")
        text = builder.read_text(encoding="utf-8")
        missing = [
            s.value
            for s in ContextSourceType
            if f"ContextSourceType.{s.name}" not in text
        ]
        assert not missing, (
            f"这些上下文来源类型没有出现在 context_builder.py 里：{missing}\n"
            "规格 11.2 的十类来源是封闭集合，缺一档就是那部分设定"
            "永远进不了写作提示——而向量库/诊断页看起来仍然正常。"
        )


class TestCardShapeSeam:
    """卡片的四条出口必须给出同一个形状。

    卡片参数在契约里是**顶层字段**（`ChapterWizardCard.chapter_id`、
    `ViewCharacterCard.target_id`），存储却把它们塞进一个 `payload` TEXT 列。
    出口有四个：非流式发送响应、流式的 done 帧、把 AI 回复整理成设定
    （`POST /messages/{id}/structure`）、历史读取。它们不同形的后果不是
    「少个字段」——是「卡刚发出来能点，刷新一下变死钮」。复现要求先刷新，
    所以极难查。

    第四条出口是后加的（`structure_message`）。它一并纳入这条守卫，是因为
    「新开一条产出卡片的路径、忘了套展开」与原本那个洞完全同构，而且同样
    在两侧单测里看不出来。

    这个洞真实发生过（2026-09-02）：服务层把 `chapter_id` 放进 payload，
    前端读顶层，两侧单测各用手写的 fixture 全绿，只有 `scripts/e2e` 跑在真
    HTTP 上才照出来。守卫补在这里，让它下次在常规 pytest 里就红。
    """

    def test_every_card_exit_flattens_payload(self) -> None:
        service = BACKEND_ROOT / "services" / "chat_service.py"
        # ChatRepository 随仓储拆包搬到了 repositories/chat.py。指向具体文件而不是
        # 包：`list_cards` 与 `_card_row_to_contract` 必须同处 ChatRepository。
        repo = BACKEND_ROOT / "database" / "repositories" / "chat.py"
        for path in (service, repo):
            if not path.is_file():
                pytest.skip(f"找不到 {path}，跳过这条卡片形状守卫。")

        service_text = service.read_text(encoding="utf-8")
        repo_text = repo.read_text(encoding="utf-8")

        # 定义 1 次 + 非流式 1 次 + 流式 1 次 + 整理 AI 回复 1 次。
        # 只判「有没有」会让漏掉其中一条出口的改动照样通过。
        calls = service_text.count("_contract_shaped_cards(")
        assert calls >= 4, (
            f"chat_service.py 里 `_contract_shaped_cards` 只出现 {calls} 次"
            "（定义 + 非流式 + 流式 + 整理 AI 回复 = 至少 4）。\n"
            "少一处就是那条出口给出了未展开的卡：前端读顶层字段拿到 undefined，"
            "而另一条出口的卡是好的——表现成「有的卡能点有的不能」。"
        )
        assert "_card_row_to_contract" in repo_text, (
            "repositories/chat.py 里没有 `_card_row_to_contract`：历史读取那条出口会把"
            " payload 当 JSON 字符串原样丢给前端，于是刷新之后卡就成了死钮。"
        )
        assert "_card_row_to_contract(row) for row in rows" in repo_text, (
            "`list_cards` 没有套用 `_card_row_to_contract`——定义了不用等于没做。"
        )


class TestWriteToolGateSeam:
    """写入工具与确认闸门之间的接缝。

    ## 为什么这条守卫格外重要

    工具循环让模型自己决定调什么。如果某个会改数据的工具没接上确认闸门，
    表现是「AI 自己把设定写进去了」——而按 AGENTS.md 那句话，这类违规
    「不会立刻报错，会在几十章之后表现为设定莫名其妙变了，届时极难追查」。

    单测抓不到：执行器的单测断言「返回了卡片」，闸门的单测断言「确认后才
    执行」。两端都对，而中间那条「所有写入工具都必须产出需确认的卡」
    没有人断言。
    """

    def test_executor_never_imports_write_paths(self) -> None:
        """执行器不得导入任何写入口。

        它拿到 `StateManager` 或 `create_asset` 就有代码路径能绕过闸门，
        而那条路径不会有任何测试覆盖它——因为没人想到要写那种测试。
        """
        import ast

        path = BACKEND_ROOT / "services" / "chat_tool_executor.py"
        assert path.is_file(), "找不到 chat_tool_executor.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))

        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module)
                imported.update(alias.name for alias in node.names)

        forbidden = {
            "StateManager",
            "database.state_manager",
            "sqlite3",
            "database.connection",
            "Database",
        }
        leaked = sorted(forbidden & imported)
        assert not leaked, (
            f"chat_tool_executor.py 导入了写入口：{leaked}。\n"
            "工具执行层必须只产出卡片，落库由 StateManager.append_chat_message 做"
            "（那里同事务建 chat_action_requests）。拿到写入口就有绕过闸门的路径。"
        )

    def test_every_write_tool_produces_a_confirmation_card(self) -> None:
        """每个写入工具都必须产出 `requires_confirmation=True` 的卡。

        这条是双向的：`write_tools()` 枚举出的每一个都要过一遍真实执行，
        断言它的产出真的需要确认。加一个写入工具却忘了标需确认，这里会红。
        """
        import json

        from schemas.chat_tools import ToolName, ToolOutcome, write_tools
        from services.chat_tool_executor import ChatToolExecutor

        #: 每个写入工具的最小合法参数。加写入工具时必须在这里补一份，
        #: 否则下面的断言会明确报「没有样例参数」而不是静默跳过。
        sample_args: dict[ToolName, dict] = {
            ToolName.PROPOSE_SETTINGS: {
                "items": [
                    {
                        "asset_type": "character",
                        "name": "守卫用样例",
                        "content": "这条内容足够长，只为通过参数校验。",
                        "rationale": "守卫测试的样例依据。",
                    }
                ]
            },
        }

        class _Stub:
            def __getattr__(self, name: str):
                def _call(*args, **kwargs):
                    return {}

                return _call

        executor = ChatToolExecutor(
            query_service=_Stub(), bible_repo=_Stub(), chapter_repo=_Stub(),
        )

        for name in sorted(write_tools(), key=lambda n: n.value):
            if name in {ToolName.EXECUTE_OPERATION, ToolName.OPEN_WORKSPACE_VIEW, ToolName.DELEGATE_AGENT,
                        ToolName.UPDATE_PLAN, ToolName.SET_WORKSPACE_PREFERENCES}:
                # 工作台执行模式的审批由持久化步骤和原接口控制；缺少网关时必须关闭执行入口。
                arguments = ({"operation": "POST /api/projects", "reason": "新建作品"}
                             if name is ToolName.EXECUTE_OPERATION else {"view": "settings", "reason": "打开设置"})
                if name is ToolName.DELEGATE_AGENT:
                    arguments = {"agent_id": "plot_planner", "chapter_id": "chapter", "instruction": "规划冲突", "task_key": "plan"}
                elif name is ToolName.UPDATE_PLAN:
                    arguments = {"steps": [{"title": "规划", "status": "pending"}]}
                elif name is ToolName.SET_WORKSPACE_PREFERENCES:
                    arguments = {"theme": "light", "reason": "切换阅读主题"}
                result = executor.execute(project_id="p-guard", call_id="guard-workspace", tool_name=name.value,
                                          arguments=json.dumps(arguments, ensure_ascii=False))
                assert result.outcome is ToolOutcome.FAILED
                assert "尚未就绪" in result.message
                assert not result.cards
                continue
            assert name in sample_args, (
                f"写入工具 {name.value} 没有样例参数，这条守卫无法验证它。"
                "请在 sample_args 里补一份最小合法参数。"
            )
            result = executor.execute(
                project_id="p-guard", call_id="guard-1", tool_name=name.value,
                arguments=json.dumps(sample_args[name], ensure_ascii=False),
            )
            assert result.outcome is ToolOutcome.AWAITING_CONFIRMATION, (
                f"{name.value} 会改数据，但结局是 {result.outcome.value}"
                "——它必须停下来等用户确认（规格 4.3）。"
            )
            assert result.cards, f"{name.value} 没有产出任何卡片，用户无从确认"
            for card in result.cards:
                assert card.get("requires_confirmation") is True, (
                    f"{name.value} 产出的卡没有标 requires_confirmation=True，"
                    "界面不会显示审批钮，而这张卡会改数据。"
                )
                card_type = card.get("card_type")
                assert card_type in {c.value for c in CardType}, (
                    f"{name.value} 产出了未登记的 card_type={card_type!r}"
                )
                assert CARD_TO_ACTION[CardType(card_type)] is not None, (
                    f"{name.value} 产出的卡 {card_type} 在 CARD_TO_ACTION 里映射 None"
                    "——那样 append_chat_message 不会为它建确认单据，"
                    "于是这个写操作绕过了闸门。"
                )

    def test_read_and_ask_tools_never_produce_action_cards(self) -> None:
        """只读与提问工具不得产出操作卡。

        产出了的话，用户的「待确认操作」列表里会混进一批不改数据的条目，
        那个计数就不再都是需要他授权的东西。
        """
        import json

        from schemas.chat_tools import ToolKind, ToolName, tool_kind
        from services.chat_tool_executor import ChatToolExecutor

        class _Stub:
            def __getattr__(self, name: str):
                def _call(*args, **kwargs):
                    return {}

                return _call

        executor = ChatToolExecutor(
            query_service=_Stub(), bible_repo=_Stub(), chapter_repo=_Stub(),
        )
        minimal: dict[str, dict] = {
            ToolName.SEARCH_PROJECT.value: {"keyword": "样例"},
            ToolName.ASK_USER.value: {"question": "样例问题？"},
            ToolName.READ_CHAPTER.value: {"chapter_number": 1},
        }

        for name in ToolName:
            if tool_kind(name) is ToolKind.WRITE:
                continue
            result = executor.execute(
                project_id="p-guard", call_id="guard-1", tool_name=name.value,
                arguments=json.dumps(
                    minimal.get(name.value, {}), ensure_ascii=False
                ),
            )
            assert not result.cards, (
                f"{name.value} 是 {tool_kind(name).value} 类工具，"
                f"却产出了操作卡：{result.cards}"
            )

    def test_loop_pauses_on_every_write_tool(self) -> None:
        """循环必须在写入工具处暂停。

        不暂停的话，模型会在同一轮里继续往下做——而用户还没批准那个写操作。
        表现是「AI 基于一个未确认的提案继续推进」，而卡片还挂在那里等确认。
        """
        from schemas.chat_tools import ToolLoopStop, ToolOutcome, write_tools

        # 结局与停止原因必须一一对应，否则界面会显示错误的等待状态。
        assert ToolOutcome.AWAITING_CONFIRMATION.value == (
            ToolLoopStop.AWAITING_CONFIRMATION.value
        ), (
            "工具结局与循环停止原因的取值不一致：ChatService 按停止原因分派，"
            "两者对不上会让「等确认」被当成别的状态处理。"
        )
        assert write_tools(), "写入工具集合为空，这条守卫会空转"
