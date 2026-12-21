"""`create_app()` 的 lifespan 必须把该接的东西都接上。

## 这个文件守的是一类不会报错的退化

本项目反复出现同一种缺陷：**接缝留好了，但没人插进去**。表现是功能在界面上
存在、点了也「成功」，只是什么都没发生。已知的三次：

1. AI 坞的操作卡按钮（前端有卡、后端没接执行器）。
2. 提交后闭环第 9 项近纲滚动更新（编排、Agent、prompt、契约全在，只差装配）。
3. 提交后闭环第 1 项章节摘要（原先写正文前 500 字顶替真摘要）。

这类缺陷的共同点是**它和「用户还没配模型」在界面上长得一模一样**：都显示
「失败，请配置模型」。所以配了模型仍然不工作时，没人会怀疑是接线掉了。

现有测试挡不住它。以 `generation_readiness_gate` 为例：`test_chapters_api.py`
里那几条都是自己 new 一个 gate 注入进去再断言，所以把 `main.py` 里那一行
`generation_readiness_gate=resolver` 删掉，**全库测试没有一条会红**——而后果是
章节生成从此不检查槽位，未绑模型也照样开工（违反规格 18.5、3.2 与 AGENTS.md
「不得静默失败或回退到任何内置模型」）。

## 断言的是「接上了」，不是「工作正常」

这里只查依赖不是 `None`、类型对得上。功能行为由各自的专项测试覆盖
（`test_chapter_summary.py`、`test_near_term_outline_updater.py` 等）。

分工的理由：功能测试都会自己注入替身，因此天然测不到真实装配；而这个文件
起真实 `create_app()` 走完整 lifespan，只看装配结果。两边合起来才完整。

## 为什么用私有属性

`PostcommitService` 把注入的执行器存成 `_summarizer` 这类私有属性，没有公开
访问器。读私有属性是刻意的：这条守卫要问的正是「构造时到底传进去了没有」，
而那个事实只存在于私有属性上。为它专门加一组公开 getter 只为让测试好看，
反而会把实现细节变成对外契约。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def client(temp_data_dir: Path):
    """起一个走完整 lifespan 的真实 app。

    与各功能测试的区别：那些用自己注入替身的服务实例，这里用的是
    `create_app()` 装配出来的那一个。
    """
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


def _fake_request(client: TestClient) -> object:
    """只带 `app` 的最小 Request 替身。

    `chat_router` 里那几个 composition root 只用 `request.app.state`，所以不必
    造真实 Request——造一个真的要拼 ASGI scope，反而让这条守卫依赖 starlette
    的内部结构。
    """

    class _Request:
        app = client.app

    return _Request()


class TestPostcommitExecutorsAreWired:
    """提交后闭环里需要模型的三项都必须接上执行器。

    未接上时任务会失败并说「未配置执行器」，而配了模型的用户看到的是
    「失败」——两种状态在 UI 上无法区分，所以只能靠这里挡。
    """

    @pytest.mark.parametrize(
        ("attribute", "task_name"),
        [
            ("_summarizer", "第 1 项 章节摘要"),
            ("_memory_patch_extractor", "第 2 项 记忆补丁提取"),
            ("_near_term_outline_updater", "第 9 项 近纲滚动更新"),
        ],
    )
    def test_executor_is_injected(
        self, client: TestClient, attribute: str, task_name: str
    ) -> None:
        service = client.app.state.postcommit_service
        assert getattr(service, attribute) is not None, (
            f"提交后闭环{task_name}没有接上执行器。"
            "这一项会在运行时报「未配置」，与用户没绑模型的表现相同，"
            "因此不会有人怀疑是装配掉了。"
        )

    def test_vector_index_is_the_persistent_one_not_in_memory(
        self, client: TestClient
    ) -> None:
        """第 7 项用的必须是落盘索引。

        曾经这里是 `InMemoryVectorIndex`——它接受任何写入，于是未绑
        embedding 也「成功」，而向量并不存在，之后绑了模型也不会补回来。
        """
        index = client.app.state.vector_index
        assert index is not None
        assert type(index).__name__ != "InMemoryVectorIndex", (
            "向量索引接的是内存实现：它接受任何写入，会把「没索引」记成「已完成」。"
        )


class TestGenerationGateIsWired:
    def test_readiness_gate_is_injected(self, client: TestClient) -> None:
        """章节生成的槽位闸门必须接上。

        没接上时 `_assert_generation_ready()` 直接 return，于是未绑模型也能
        开工——而规格 18.5 与 AGENTS.md 要求这种情况下按钮置灰并提示，
        「不得静默失败或回退到任何内置模型」。
        """
        service = client.app.state.chapter_operations_service
        assert service.generation_readiness_gate is not None, (
            "章节生成没有接上 readiness 闸门：未绑模型时会照常开工，"
            "而不是按规格置灰并提示先配置。"
        )


class TestChatActionExecutorsAreWired:
    """AI 坞四张写操作卡的执行链必须接上。

    这是已知三次「接缝空着」中的第一次：前端有卡、点了有反应，但后端没接
    执行器，于是卡片按钮是死的。

    ## 为什么查的是 composition root 而不是 app.state

    `ChatActionService` 不放在 `app.state`，而是每请求由
    `chat_router._chat_action_service()` 构造，构造时**从 `app.state` 取**那两个
    下游服务（`chat_router.py:194`）。所以这里必须调那个函数：查 `app.state`
    只能证明下游服务存在，证明不了它们被接了过去。

    那个函数在取不到时刻意**照样构造**（缺的能力用到时才报错），理由见它的
    docstring——这正是「接缝空着也不会报错」的来源，因此只能靠这条守卫挡。
    """

    @pytest.mark.parametrize(
        ("attribute", "what"),
        [
            ("_ops", "章节操作（续写、润色、重写）"),
            ("_postcommit", "提交后闭环"),
        ],
    )
    def test_action_dependency_is_injected(
        self, client: TestClient, attribute: str, what: str
    ) -> None:
        from api.chat_router import _chat_action_service

        service = _chat_action_service(_fake_request(client))
        assert getattr(service, attribute) is not None, (
            f"对话操作服务没有接上{what}：操作卡点了不会有任何事发生，"
            "而界面上与「模型未配置」无法区分。"
        )


class TestCoreServicesExist:
    """lifespan 必须把这些放进 app.state。

    缺任何一个都会让相关路由在运行时报 503 或 AttributeError，而那时错误
    已经离原因很远了。这条是最粗的一道网，专门挡「装配顺序改动时漏了一项」。
    """

    @pytest.mark.parametrize(
        "name",
        [
            "db",
            "secret_store",
            "job_store",
            "job_executor",
            "job_event_bus",
            "cancellation_registry",
            "postcommit_service",
            "postcommit_store",
            "postcommit_audit_store",
            "chapter_operations_service",
            "backup_service",
            "vector_index",
            "runtime_paths",
        ],
    )
    def test_state_attribute_is_present(self, client: TestClient, name: str) -> None:
        assert getattr(client.app.state, name, None) is not None, (
            f"lifespan 没有把 {name} 放进 app.state。"
        )
