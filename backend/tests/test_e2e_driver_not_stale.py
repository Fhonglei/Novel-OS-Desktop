"""`scripts/e2e/write_chapter.py` 里硬编的 API 路径必须仍然存在。

## 为什么需要这条测试

那个驱动脚本是手动执行的端到端实测工具（真起 uvicorn + 本机桩上游），
不进默认测试集：25 秒起步、真 socket、要拉起服务，而本项目的测试必须串行。

代价是它会静默过期。而过期的表现会**伪装成生产故障**：路由改名之后
脚本拿到 404、非零退出，读起来像「管线坏了」而不是「脚本旧了」。
最坏的情况是有人照着一份过期脚本去改生产代码。

所以在常规 pytest 里静态断言一次：脚本调用的每个路径在 FastAPI 路由表里
还在。不起服务、不开 socket，毫秒级。这条红了就是那个脚本该更新。

## 为什么用正则扒源码而不是导入脚本

导入它会执行模块级代码（改 `sys.path`、准备数据目录）。这里要的只是
「它提到了哪些路径」，静态读文本就够，不必让被检查的对象跑起来。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DRIVER = REPO / "scripts" / "e2e" / "write_chapter.py"

#: 脚本里的路径字面量：`"/api/..."` 或 `f"/api/{...}/..."`。
#: 只认以 `/api` 或 `/health` 开头的，避免把别的字符串也当路径。
_PATH_LITERAL = re.compile(r'f?"(/(?:api|health)[^"]*)"')

#: 路径里的 f-string 插值段 → 路由声明里的参数名。
#:
#: 两边名字不必相同（脚本里可能写 `{volume['volume_id']}`，路由声明的是
#: `{volume_id}`），所以统一把插值段替换成一个占位符再比。这样比对的是
#: **路径形状**，而不是变量叫什么——后者本来就不该影响这条测试。
_INTERPOLATION = re.compile(r"\{[^}]*\}")


def _normalize(path: str) -> str:
    """把插值段与查询串抹掉，只留可比对的路径形状。"""
    path = path.split("?", 1)[0]
    return _INTERPOLATION.sub("{}", path)


def _driver_paths() -> list[str]:
    text = DRIVER.read_text(encoding="utf-8")
    found = {_normalize(match) for match in _PATH_LITERAL.findall(text)}
    return sorted(found)


def _app_paths(app_fixture_app) -> set[str]:
    """收集 app 上所有真实端点的路径形状。

    必须顺着 `original_router` 递归：本项目装的 FastAPI 版本把
    `include_router` 的结果包成 `fastapi.routing._IncludedRouter`，
    不摊平进 `app.routes`。只看 `app.routes` 顶层只能拿到一条
    `/internal/shutdown`——那会让这条测试把所有路径都误判为「不存在」。
    """
    collected: set[str] = set()

    def walk(routes) -> None:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes)
                continue
            if hasattr(route, "methods"):
                collected.add(_normalize(route.path))

    walk(app_fixture_app.routes)
    return collected


@pytest.fixture(scope="module")
def app_paths(tmp_path_factory) -> set[str]:
    from main import RuntimePaths, create_app

    data_dir = tmp_path_factory.mktemp("e2e-routes")
    app = create_app(launch_token="t", paths=RuntimePaths.resolve(str(data_dir)))
    return _app_paths(app)


def test_driver_script_exists() -> None:
    """脚本被删或改名时直接说出来，而不是让下面那条扫出 0 条然后通过。"""
    assert DRIVER.is_file(), (
        f"找不到端到端驱动脚本 {DRIVER}。"
        "如果是有意移除，请连带删掉这个测试文件。"
    )


def test_driver_mentions_paths() -> None:
    """扫到的路径数必须像话。

    少了这条，将来有人改了脚本里路径的写法（比如抽成常量拼接），
    正则会静默扫出 0 条，然后这个文件里所有断言「全部通过」——
    比没有这些测试更危险。
    """
    paths = _driver_paths()
    assert len(paths) >= 10, (
        f"只从 {DRIVER.name} 里扫出 {len(paths)} 条 API 路径，太少了。"
        "可能是路径写法变了，导致这里的正则失效——"
        "那会让本文件的过期检查静默失效。"
    )


def test_driver_uses_browser_mode_entry() -> None:
    """驱动脚本必须优先走 `web_main.build_web_app`，不能直接用 `create_app`。

    ## 为什么值得单独锁一条

    这两个入口都能让脚本跑绿，所以「悄悄退回 create_app」是一次不会被任何
    现象暴露的回退：脚本照样从头跑到尾、照样退出码 0，只是外层 Starlette
    分派整层不再被验——而那一层恰恰是浏览器模式独有、且单测最看不见的部分
    （路由顺序、lifespan 转发、静态资源免令牌但 /api/* 仍需令牌）。

    改成只用 `create_app` 是可以的，但那等于放弃浏览器模式的端到端覆盖，
    应该是一个明确的决定；这条测试要求那个决定连带删掉这里，而不是顺手改掉。
    """
    text = DRIVER.read_text(encoding="utf-8")
    assert "build_web_app" in text, (
        f"{DRIVER.name} 不再引用 web_main.build_web_app。"
        "浏览器模式的外层分派（路由顺序、lifespan 转发、令牌边界）"
        "会因此完全脱离端到端覆盖，而脚本仍旧全绿。"
    )
    assert "check_web_layer" in text, (
        f"{DRIVER.name} 里少了 check_web_layer："
        "光用真入口起服务不会自动验到外层分派的那几条约束。"
    )


def test_every_driver_path_still_exists(app_paths: set[str]) -> None:
    """脚本调用的每个路径都必须在路由表里。"""
    missing = [path for path in _driver_paths() if path not in app_paths]
    assert not missing, (
        "端到端驱动脚本调用了已经不存在的 API 路径：\n  "
        + "\n  ".join(missing)
        + f"\n\n请更新 {DRIVER.relative_to(REPO).as_posix()}。"
        "在它跑起来之前先修好这里——否则它会拿到 404，"
        "而 404 读起来像「管线坏了」，不像「脚本旧了」。"
    )
