"""握手顺序守卫：「就绪」必须名副其实。

规格依据：第 19.2 节（回环 + 随机端口）、第 30.3 节（sidecar 生命周期）、
第 23.1 节（错误信息要说明发生了什么）。

## 守的是一个真实缺陷

`main()` 里握手行原先发在 `create_app()` **之前**、端口进入 listen 之前。
握手的契约是「就绪」——父进程读到它就去发健康检查——而那时 uvicorn 还没绑定
端口，请求直接吃「连接被拒」。窗口里夹着数据库迁移，首次启动最长。

发现过程值得记一笔：这个竞态一直被 `test_pyinstaller_sidecar_isolated.py` 的
`_wait_for_health`（30 秒重试循环）兜着，所以后端测试全绿；而产品侧
`stores/sidecarStore.ts` 的 `checkHealth()` 只试一次。**测试因为重试而通过，
应用不重试所以会失败**——这正是「假绿灯」的形态，测试覆盖到了那条路径，
却恰好覆盖不到它的问题。

所以这里不测「能不能连上」（那个隔离测试已经在测，而且它的重试会继续掩盖
顺序问题），而是直接按源码顺序断言。静态断言在这件事上比行为断言可靠：
行为断言要么需要精确卡在几十毫秒的窗口里（必然 flaky），要么就会被重试掩盖。
"""

from __future__ import annotations

import ast
import socket
from pathlib import Path

import pytest

import main


def _main_function_ast() -> ast.FunctionDef:
    """从 `main.py` 里定位 `main()` 的 AST 节点。

    解析整个文件而不是 `inspect.getsource(main.main)`：后者取出来的片段还要
    再做一次缩进处理，而 `inspect.cleandoc` 会把函数体的缩进一起削掉、
    于是解析直接失败（实测 IndentationError）。整文件解析没有这个问题。
    """
    text = Path(main.__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node
    raise AssertionError("main.py 里找不到 main() 函数定义")


def _called_name(node: ast.Call) -> str | None:
    """取一次调用的名字：`f()` 取 `f`，`a.b()` 取 `b`。"""
    target = node.func
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _statement_order(function: ast.FunctionDef) -> list[str]:
    """把 `main()` 里我们关心的三件事按源码行号顺序列出来。

    用 AST 而不是搜字符串：本文件与 `main.py` 的注释里都会提到
    「握手」「create_app」这些词，按字符串搜会命中注释，于是顺序断言变成
    在给注释排序。
    """
    interesting = {
        "bind_loopback_listener": "listen",
        "create_app": "create_app",
        # sys.stdout.write(...) —— 握手就是这一行。
        "write": "handshake",
    }

    # ast.walk 不保证顺序，所以记下行号再排。只取每件事的第一次出现。
    positions: dict[str, int] = {}
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        key = interesting.get(_called_name(node) or "")
        if key is not None and key not in positions:
            positions[key] = node.lineno

    return [key for key, _ in sorted(positions.items(), key=lambda item: item[1])]


class TestHandshakeOrder:
    def test_handshake_comes_after_listen_and_create_app(self) -> None:
        """握手必须排在「端口已 listen」与「应用已建好」之后。

        顺序反了的表现不是报错，是首次启动偶发一屏「连接后端服务失败」，
        而日志里一切正常——最难查的那类问题。
        """
        order = _statement_order(_main_function_ast())

        assert "listen" in order, "main() 必须用 bind_loopback_listener() 占住端口"
        assert "create_app" in order, "main() 必须调用 create_app()"
        assert "handshake" in order, "main() 必须写出握手行"

        assert order.index("handshake") > order.index("listen"), (
            "握手行发在端口进入 listen 之前：父进程读到「就绪」时 connect() 会被拒。"
        )
        assert order.index("handshake") > order.index("create_app"), (
            "握手行发在 create_app() 之前：那段窗口里夹着数据库迁移，"
            "首次启动最长，父进程的健康检查会打在还没起来的服务上。"
        )

    def test_listener_socket_is_handed_to_uvicorn(self) -> None:
        """监听 socket 要交给 uvicorn，不能让它自己再绑一次。

        自己再绑的话，「已经 listen」这个前提就没有意义了：uvicorn 会用
        另一个 socket，而我们占住的那个从未服务过任何请求。
        """
        function = _main_function_ast()

        found = False
        for node in ast.walk(function):
            if not isinstance(node, ast.Call) or _called_name(node) != "run":
                continue
            # server.run(sockets=[listener])
            if any(keyword.arg == "sockets" for keyword in node.keywords):
                found = True
        assert found, "server.run() 必须带 sockets=[...]，把已 listen 的 socket 交进去"


class TestBindLoopbackListener:
    def test_binds_loopback_only(self) -> None:
        """只绑回环（规格 19.2）。绑 0.0.0.0 会把后端暴露到局域网。"""
        sock = main.bind_loopback_listener()
        try:
            host, port = sock.getsockname()[:2]
            assert host == "127.0.0.1"
            assert port > 0
        finally:
            sock.close()

    def test_socket_is_already_listening(self) -> None:
        """返回时必须已经在 listen：这是「握手即可连」的全部依据。

        判据是「另一个 socket 能 connect 上」。直接查 SO_ACCEPTCONN 在 Windows
        上不可靠，而 connect 成功与否正是调用方真正关心的那件事。
        """
        sock = main.bind_loopback_listener()
        try:
            port = sock.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                assert client.fileno() != -1
        finally:
            sock.close()

    def test_each_call_gets_a_distinct_port(self) -> None:
        """端口随机分配，不使用固定端口（规格 19.2）。"""
        first = main.bind_loopback_listener()
        second = main.bind_loopback_listener()
        try:
            assert first.getsockname()[1] != second.getsockname()[1]
        finally:
            first.close()
            second.close()

    def test_port_stays_held_until_closed(self) -> None:
        """端口一直握在手里——这是它与 `pick_free_port()` 的关键差别。

        `pick_free_port()` 绑完就释放，中间存在「被别的进程抢走」的窗口
        （它自己的 docstring 承认了这一点）。生产启动路径不该有这个窗口。
        """
        sock = main.bind_loopback_listener()
        try:
            port = sock.getsockname()[1]
            other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # 同一个端口不该能被再绑一次。
                with pytest.raises(OSError):
                    other.bind(("127.0.0.1", port))
            finally:
                other.close()
        finally:
            sock.close()


def test_module_defines_both_helpers() -> None:
    """两个函数都要在：`pick_free_port` 仍被若干测试用作「一个空闲端口号」。

    删掉它会让那些测试红，而它们测的是别的东西——留着，但在 docstring 里
    写明生产路径不用它。
    """
    assert callable(main.pick_free_port)
    assert callable(main.bind_loopback_listener)
    assert "生产启动路径不用这个函数" in (main.pick_free_port.__doc__ or ""), (
        "pick_free_port 的 docstring 要说明生产路径不用它，"
        "否则下一个人会照着它写启动代码，把竞态又引回来。"
    )


def test_source_file_has_no_stale_ordering_comment() -> None:
    """`main.py` 里要留下解释这个顺序的注释。

    这条守的不是代码而是**理由**：顺序看起来可以随便调整，只有注释能说明
    为什么不能。注释掉了，下一次重构就会把握手挪回最前面。
    """
    text = Path(main.__file__).read_text(encoding="utf-8")
    assert "位置要紧" in text, "main.py 应保留解释握手位置的注释"
    assert "_wait_for_health" in text, (
        "注释里要点出那个用重试掩盖了这个竞态的测试，"
        "否则下一个人看到后端测试全绿会以为顺序无关紧要。"
    )
