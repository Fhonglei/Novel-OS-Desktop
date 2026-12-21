"""端到端实测：从建项目到生成一章，全走真实 HTTP 接口。

用法：
    python scripts/e2e/write_chapter.py

跑完退出码 0 表示这条链走到了 `completed`；2 表示跑完了但没到终态成功；
1 表示后端没起来。全程只碰临时数据目录。

## 这个脚本验什么

「章节生成」这条链能不能真的从头跑到尾：模型配置 → 九个槽位绑定 →
建项目 / 卷 / 章 → 触发生成 → 规划、写作、综合审稿与按需修订 → 落库 →
读回正文与审稿结论。上游是本地桩（`stub_upstream.py`），所以验的是
**管线**，不是文笔。

## 为什么需要它：单测看不见这一类缺陷

不是「单测写得还不够好」，是结构性看不见：

- `httpx.MockTransport` 只能注进连接测试端点（`models_router` 的
  `_http_transport`），生产调用路径 `build_provider()` 走真 socket。
  litellm 的请求构造、Base URL 拼接、重试层、超时归类全在 MockTransport
  之外，而它们恰恰最容易出问题。
- 节点单测断言的是节点返回的 state 更新，而 state 更新一般是对的。
  「state 之外的世界有没有变」没人问——生成完成却没有任何地方存住正文
  这个缺陷，就是在 3731 条绿测试下活下来的。

## 走的是浏览器模式的真实入口

被测应用优先由 `web_main.build_web_app()` 组装，也就是浏览器模式用户实际
打开的那个 app，而不是它内层的 `main.create_app()`。因此外层 Starlette
分派也一起被验到了：路由顺序、lifespan 转发、以及「静态资源免令牌但
/api/* 仍需令牌」这条边界（见 `check_web_layer`）。

`frontend/dist` 没构建时会退回 `create_app()`，并在启动行里明确打印退回原因——
纯后端工作照样能用，但不会让人误以为外层分派已经被验过。
`NOVEL_OS_E2E_WEB=0` 可强制退回。

## 为什么不用 TestClient 而起真 uvicorn

TestClient 在同一个线程里跑 ASGI，而章节生成是丢进线程池的后台任务
（`executor.start_operation`）。用 TestClient 会把「提交任务」与「任务真的
在跑」这两件事混在一起，看不出后台链路的问题。

## 数据目录

用 `NOVEL_OS_DATA_DIR` 指到 `.tmp/e2e-run`——**绝不碰
D:\\Novel-OS-Desktop-Data**，那里是用户的真实数据，而且它的 schema 可能
比当前代码旧，被当前后端打开会触发迁移改写。

## 过期风险

这个脚本硬编了十几条 API 路径。路由改名之后它拿到 404、非零退出，读起来
像「管线坏了」而不是「脚本旧了」——最坏的情况是有人照着一份过期脚本去改
生产代码。所以 `backend/tests/test_e2e_driver_not_stale.py` 在常规 pytest
里静态断言这些路径仍在 FastAPI 路由表里：那条测试红了就是这个文件该更新。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

#: 仓库根从本文件位置推出来（scripts/e2e/ 往上两级）。
#:
#: 不写死 `D:/Novel-OS-Desktop`：规格 25.2 那条 D 盘规矩管的是**数据落哪**，
#: 不是脚本怎么找到自己。写死只会让仓库换个位置就跑不了，换不来任何好处。
REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
#: 只允许换 `.tmp` 下的子目录名，不允许换到别处：`fresh_data_dir` 会递归删它。
#: 用途是真实长跑占着默认目录时，另开一个目录跑桩模式验证。
WORK = REPO / ".tmp" / (os.environ.get("NOVEL_OS_E2E_WORK_NAME") or "e2e-run").replace("/", "").replace("\\", "").replace("..", "")
#: 后端端口。0 = 让内核挑空闲口，理由同 `stub_upstream.serve`。
API_PORT = 0
#: 本次进程内的启动令牌。不是密钥：它只对这个临时实例有效，
#: 进程一退就没有任何东西认它。每次随机生成，避免被当成可复用的常量抄走。
TOKEN = f"e2e-throwaway-{os.urandom(8).hex()}"

#: 真实上游模式。默认关闭——**这个开关会花用户的钱**。
#:
#: 桩模式验管线：设定有没有进 prompt、正文有没有落库、状态机有没有走到终态。
#: 那些桩答得了。桩答不了的是「写出来的东西能不能看」：桩每次返回同一段占位
#: 文本，所以文笔、长程一致性、审校意见的质量它一概不体现。
#:
#: 开这个模式要三个环境变量（都不写死在仓库里，规格最高原则 15、16）：
#:   NOVEL_OS_E2E_LIVE=1
#:   NOVEL_OS_E2E_BASE_URL   例如 https://example-relay.invalid
#:   NOVEL_OS_E2E_API_KEY    该站点的 key
#:   NOVEL_OS_E2E_MODEL      wire model ID，必须是该站点 /v1/models 里真有的那个
#:                           （不是显示名——见 AGENTS.md「wire ID 与显示名必须分开」）
#:   NOVEL_OS_E2E_PROTOCOL   anthropic | openai_compatible，默认 anthropic
#:
#: 嵌入槽位始终留给桩：中转站一般不转发嵌入接口，而嵌入是可选槽位，
#: 为它去找第二个真上游会把这个脚本的前置条件变复杂，收益却与写作质量无关。
LIVE = os.environ.get("NOVEL_OS_E2E_LIVE") == "1"

# 配置入口只传非敏感配置与按需取 Key 的函数，明文不经环境变量或日志。
CORE_ONLY = False
LIVE_CONFIGURATION: dict | None = None
LIVE_KEY_LOADER = None
CURRENT_CHAPTER = 1
CURRENT_PHASE = "generation"
COMPACT_CHECKS: list[bool] = []
CHAPTER_RESULTS: list[dict] = []
BEFORE_STOP = None
PENDING_SUMMARY: dict | None = None


class DriverResources:
    """持有隔离进程内的资源，等待正常退出，绝不强杀工作流线程。"""

    def __init__(self) -> None:
        self.client = None
        self.listener = None
        self.server = None
        self.server_thread = None
        self.stub_server = None
        self.app = None
        self.drained = False

    def stop(self) -> None:
        if self.drained:
            return
        # Uvicorn 停止接受新请求后会等待在途请求，并在 lifespan 中收敛工作流。
        if self.server is not None:
            self.server.should_exit = True
        if self.client is not None:
            self.client.close()
            self.client = None
        if self.server_thread is not None and self.server_thread.ident is not None:
            last_notice = time.monotonic()
            while self.server_thread.is_alive():
                self.server_thread.join(timeout=1)
                if time.monotonic() - last_notice >= 30:
                    print("正在等待隔离服务、在途请求与工作流正常退出；模型调用闸门保持关闭。")
                    last_notice = time.monotonic()
        # lifespan 会记录并吞掉服务关闭异常；再显式等待执行器，不能仅凭服务线程退出判断。
        if self.app is not None:
            api_app = getattr(self.app.state, "api_app", self.app)
            executor = getattr(api_app.state, "job_executor", None)
            if executor is not None:
                executor.shutdown()
        if self.listener is not None:
            self.listener.close()
            self.listener = None
        # 嵌入桩保留到所有工作流退出之后，shutdown 等待 serve_forever 返回，
        # server_close 再等待 ThreadingHTTPServer 的在途处理线程结束。
        if self.stub_server is not None:
            self.stub_server.shutdown()
            self.stub_server.server_close()
            self.stub_server = None
        self.drained = True


RESOURCES = DriverResources()


def stop_resources() -> bool:
    RESOURCES.stop()
    return RESOURCES.drained

sys.path.insert(0, str(BACKEND))
# 桩是同目录的兄弟模块。
sys.path.insert(0, str(Path(__file__).resolve().parent))


def fresh_data_dir() -> Path:
    """清空并重建临时数据目录。

    删除前先确认目标真的在 `.tmp` 下面。这一步不是防手滑，是防改错：
    这个函数递归删目录，而 `D:\\Novel-OS-Desktop-Data` 是用户全部小说数据
    的所在。将来若有人把 `WORK` 改成别的路径，宁可在这里停下。
    """
    scratch = (REPO / ".tmp").resolve()
    target = WORK.resolve()
    if scratch not in target.parents:
        raise SystemExit(
            f"拒绝删除 {target}：端到端实测的数据目录必须在 {scratch} 之内。"
            "请检查 WORK 的取值。"
        )
    if CORE_ONLY:
        # 有边界的真实验收永不清理或复用已有目录。
        target.mkdir(parents=True, exist_ok=False)
        return target
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    return target


def build_app_under_test(paths, port: int) -> tuple[object, str]:  # noqa: ANN001 - RuntimePaths
    """搭起被测的 ASGI 应用，优先走浏览器模式的真实入口。

    ## 为什么不直接用 create_app()

    浏览器模式的入口是 `web_main.build_web_app()`，它在 `create_app()` 外面
    还套了一层 Starlette 分派：`Mount("/assets")` → `Route("/")` →
    兜底 `Mount("/")`，并且要靠 `lifespan=` 把内层 FastAPI 的 lifespan 接过来。

    直接用 `create_app()` 就把这一整层跳过了，于是这条链上最容易出错、
    也最难从单测里看见的几件事一个都没被验到：

    - 路由顺序。`Mount("/")` 是包含一切的兜底，放错位置会把 `/assets` 一起
      吃掉——现象是「页面能开但所有 js 请求都 401」。
    - lifespan 转发。漏了 `lifespan=` 这一行，所有接口都会因为 `app.state`
      是空的而 500，而每个单独的路由测试都照旧通过。
    - 令牌边界。静态资源靠「压根不进 FastAPI」拿到免令牌访问，而不是靠放松
      `PUBLIC_PATHS`。跳过外层就等于没验这个边界。

    这些恰恰是 `docs/history/web-mode-handoff.md` 列为硬约束的部分。

    ## 为什么还留 create_app() 这条退路

    `build_web_app()` 会先检查 `frontend/dist`，没构建就抛错。而这个脚本的
    主要用途是查后端管线，要求先跑一次前端构建会让它在纯后端工作时用不了。
    所以：dist 在就走真入口，不在就退回 `create_app()` 并**明确打印**退回了，
    避免有人以为自己验过了外层分派。

    `NOVEL_OS_E2E_WEB=0` 可以强制退回，用于把外层排除出可疑范围。
    """
    from main import create_app

    if os.environ.get("NOVEL_OS_E2E_WEB") == "0":
        return create_app(launch_token=TOKEN, paths=paths), "main.create_app（环境变量强制）"

    try:
        import web_main
    except Exception as exc:  # noqa: BLE001 - 退回原因要原样告诉用户
        return (
            create_app(launch_token=TOKEN, paths=paths),
            f"main.create_app（web_main 导入失败：{exc!r}）",
        )

    try:
        # port 只用于把访问地址渲进 index.html，不参与实际监听——
        # 监听 socket 由调用方先 bind 好，这里收到的就是它的真实端口。
        app = web_main.build_web_app(launch_token=TOKEN, paths=paths, port=port)
    except web_main.WebModeError as exc:
        return (
            create_app(launch_token=TOKEN, paths=paths),
            f"main.create_app（未走浏览器模式外层，因为：{exc}）",
        )
    return app, "web_main.build_web_app（浏览器模式真实入口）"


def check_web_layer(client, entry: str, port: int = 0) -> list[str]:  # noqa: ANN001 - httpx.Client
    """验证浏览器模式外层分派的硬约束。

    只在真的走了 `build_web_app` 时有意义；退回 `create_app` 时跳过。
    返回问题描述列表，空列表表示都对。

    这些对应 `docs/history/web-mode-handoff.md` 的验收项，且都是「单测全绿也可能
    坏掉」的那类——它们的正确性取决于外层路由的**顺序**与 lifespan 转发，
    而不是任何单个路由的实现。
    """
    if not entry.startswith("web_main"):
        return []

    problems: list[str] = []

    # 1. 首页免令牌，且必须注入了令牌、必须禁缓存。
    #    禁缓存不是洁癖：页面里带着本次启动的令牌，被缓存后下次启动会拿旧
    #    令牌吃 403，且刷新也不管用。
    bare = client.get("/", headers={"X-Novel-OS-Token": ""})
    if bare.status_code != 200:
        problems.append(f"GET / 应免令牌返回 200，实际 {bare.status_code}")
    else:
        if TOKEN not in bare.text:
            problems.append("首页 HTML 里没有注入启动令牌，前端会连不上后端")
        if "no-store" not in bare.headers.get("cache-control", ""):
            problems.append(
                "首页缺 Cache-Control: no-store，令牌会被浏览器缓存到下次启动"
            )
        # 端口也一起验：注入的端口错了，页面能打开但前端连不上后端，
        # 现象是「白屏 + 控制台一堆连接失败」，看起来像后端没起。
        if port and f'"port": {port}' not in bare.text and f'"port":{port}' not in bare.text:
            problems.append(
                f"首页注入的端口不是实际监听的 {port}，前端会连到错误的地址"
            )

    # 2. 静态资源免令牌（靠不进 FastAPI 实现，不是靠放松 PUBLIC_PATHS）。
    assets = client.get("/assets/", headers={"X-Novel-OS-Token": ""})
    if assets.status_code == 401:
        problems.append(
            "/assets/ 吃了 401，说明外层路由顺序错了（Mount(\"/\") 必须放最后）"
        )

    # 3. /api/* 仍然要令牌。这一条最重要：外层分派不得放松鉴权边界。
    unauth = client.get("/api/projects", headers={"X-Novel-OS-Token": ""})
    if unauth.status_code not in (401, 403):
        problems.append(
            f"无令牌访问 /api/projects 得到 {unauth.status_code}，"
            "应为 401/403——鉴权边界被外层分派放松了"
        )

    # 4. 未注册路径必须先过令牌校验，不能被 SPA 兜底改成 200 HTML。
    #
    #    为什么连「无令牌时应是 401 而非 404」都要锁：先暴露 404 就等于
    #    在无凭据的情况下告诉对方哪些路径存在。`test_cors_preflight.py`
    #    已经锁了这条边界，这里在真 HTTP 上再确认一次外层分派没绕过它。
    unknown = client.get("/definitely-not-a-route", headers={"X-Novel-OS-Token": ""})
    if unknown.status_code == 200:
        problems.append(
            "未注册路径返回了 200，说明加了 SPA 兜底——"
            "那会让拼错的接口路径返回 HTML，前端报「Unexpected token '<'」"
        )
    elif unknown.status_code not in (401, 403):
        problems.append(
            f"无令牌访问未注册路径得到 {unknown.status_code}，应为 401/403："
            "未注册路径必须先过令牌校验，不能先暴露「这个路径不存在」"
        )

    return problems


def _await_job(client, job_id: str, *, label: str, budget: int) -> dict:  # noqa: ANN001
    """等一个任务跑到终态，途中代替用户回 approved。

    与主流程里那段等待逻辑同形。抽出来是因为第 2 章要再等一次，而复制一遍
    会让两处的人审应答上限、超时口径慢慢分叉——那种分叉的表现是「第 2 章
    偶发超时」，查起来会怀疑工作流而不是驱动脚本。
    """
    terminal = {"completed", "failed", "cancelled"}
    started = time.time()
    last_node = None
    answered = 0
    resumed = 0
    job: dict = {}
    while time.time() - started < budget:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("current_node") != last_node:
            last_node = job.get("current_node")
            print(f"      {label} 节点：{last_node}（{job['status']}，"
                  f"{time.time() - started:.0f}s）")
        # 网络类失败照用户的做法从检查点续跑：已完成的节点跳过，不重花前面的钱。
        # 本地断网刻意不在 Provider 层重试（见 providers/retrying.py），恢复靠续跑——
        # 长跑里本机 DNS 抖了一下就让第 2 章整章失败，正好顺带验这条恢复路径。
        detail = str(job.get("error_detail") or "")
        if (not CORE_ONLY and job["status"] == "failed" and resumed < 2
                and any(key in detail for key in ("无法连接到上游", "超时", "限流", "上游暂时"))):
            resumed += 1
            print(f"      {label} 网络类失败，30 秒后从检查点续跑（第 {resumed} 次）：{detail[:120]}")
            time.sleep(30)
            client.post(f"/api/jobs/{job_id}/resume-from-checkpoint", json={})
            time.sleep(2)
            continue
        if job["status"] in terminal:
            if resumed:
                print(f"      {label} 续跑 {resumed} 次后终态：{job['status']}")
            break
        if job["status"] == "awaiting_user":
            if answered >= 3:
                print(f"      {label} 人审网关反复要人表态，停止应答")
                break
            answered += 1
            client.post(
                f"/api/jobs/{job_id}/resolve-interrupt",
                json={"decision": "approved"},
            )
        time.sleep(1.0)
    return job


def _prompt_corpus(dump_dir: Path, *, exclude: set[str]) -> dict[str, str]:
    """读落盘 prompt，跳过 `exclude` 里已存在的文件名。

    `exclude` 是这个函数存在的全部理由。第 1 章的 prompt 也在同一个目录里，
    不排除的话「第 2 章看见了第 1 章的设定」会被第 1 章自己的 prompt 假阳性
    满足——那样断言永远通过，而记忆链断了也照样绿。
    """
    corpus: dict[str, str] = {}
    if not dump_dir.is_dir():
        return corpus
    for path in sorted(dump_dir.glob("*.json")):
        if path.name in exclude:
            continue
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        corpus[path.name] = " ".join(
            str(m.get("content", "")) for m in body.get("messages", [])
        )
    return corpus


def _stub_generation_params() -> dict:
    """桩与小规模真实验收固定候选和修订次数，避免验收自行扩增费用。"""
    return {"generation_params": {
        "candidate_count": 1, "revision_max_rounds": 0,
        "chapter_target_words": 3000, "chapter_word_tolerance": 0.2,
    }} if not LIVE or CORE_ONLY else {}


def _compact_calls_ok(client, job_id: str, calls: list[dict], *, planning: int, writing: int = 1) -> bool:  # noqa: ANN001
    """同时检查实际 HTTP 请求与 Agent 审计，防止旧 Crew 或专项调用悄悄留下。"""
    events = client.get(f"/api/jobs/{job_id}/node-events?limit=500").json().get("entries", [])
    if LIVE:
        expected = {"plot_planner": planning, "prose_writer": writing, "reviewer_editor": writing}
        counts = {name: sum(entry.get("agent_id") == name for entry in events) for name in expected}
        ok = counts == expected and all(
            entry.get("succeeded") and not entry.get("retry_count")
            for entry in events if entry.get("agent_id") in expected
        )
    else:
        completions = [call for call in calls if call["path"].rstrip("/").endswith("/chat/completions")]
        expected = {"ChapterPlanBundle": planning, "ProseDraft": writing, "ComprehensiveReviewReport": writing}
        counts: dict[str, int] = {}
        for call in completions:
            # 写手 v2 不带 Schema，由桩按模板的输出要求认出（`plain_prose`），仍按
            # 写手的输出契约计数；其余无 Schema 的请求照旧算作意外调用。
            title = (call.get("schema_title")
                     or ("ProseDraft" if call.get("plain_prose") else "无结构契约（可能来自旧 Crew）"))
            counts[title] = counts.get(title, 0) + 1
        ok = all(counts.get(title, 0) == count for title, count in expected.items())
        ok = ok and set(counts).issubset(expected)
    forbidden = {"outline_director", "pacing_controller", "foreshadow_tracker", "character_keeper",
                 "worldbuilding_keeper", "reviewer_reader", "reviewer_professional", "continuity_checker",
                 "redline_checker", "reviser"}
    unexpected = [entry.get("agent_id") for entry in events if entry.get("agent_id") in forbidden]
    if unexpected:
        ok = False
        print(f"      [x] 普通章节意外调用了额外角色：{unexpected}")
    print(f"      [{'ok' if ok else 'x'}] 精简流程调用数 {counts}，预期 {expected}")
    COMPACT_CHECKS.append(ok)
    return ok


def _postcommit_report(client, chapter_id: str, label: str) -> dict:  # noqa: ANN001
    """回读提交后任务；HTTP 200 只代表 Canon 提交成功。"""
    response = client.get("/api/postcommit-tasks", params={"chapter_id": chapter_id})
    if response.status_code != 200:
        error = f"读取后处理任务失败 {response.status_code}：{response.text[:300]}"
        print(f"{label} {error}")
        return {"ok": False, "errors": [error]}
    payload = response.json()
    items = payload.get("items") or []
    statuses = {item["task_type"]: item["status"] for item in items}
    required = {"summary", "memory_patch", "near_term_outline"}
    errors = [f"缺少关键任务：{name}" for name in sorted(required - statuses.keys())]
    errors.extend(
        f"{item['task_type']}={item['status']}：{item.get('last_error') or '尚未完成'}"
        for item in items if item["status"] != "completed"
    )
    if payload.get("pending_count"):
        errors.append(f"仍有 {payload['pending_count']} 项后处理未完成")
    for error in errors:
        print(f"{label} 后处理失败：{error}")
    if not errors:
        print(f"{label} 提交后任务 {len(items)} 项全部完成")
    return {"ok": not errors, "statuses": statuses, "errors": errors}


def commit_and_write_second_chapter(  # noqa: ANN001
    *, client, post, project_id: str, volume_id: str, chapter_id: str,
    data_dir: Path, stub,
) -> bool:
    """提交第 1 章 → 建第 2 章 → 生成 → 断言第 2 章看得见第 1 章的 Canon。

    验收点只有一个：**第 2 章的 prompt 里确实含有第 1 章的 Canon 内容**。
    其余步骤都是为了把这个断言变得可问。

    ## 为什么从落盘 prompt 断言，而不是查库

    查库只能证明「Canon 写进去了」，证明不了「它到了模型眼前」。这两者之间
    隔着 ContextBuilder 的分档、截断与预算裁剪，而缺陷恰恰爱藏在那里：
    库里有、包里没有，任何数据库断言都照不出来。桩上游把每次请求的完整
    messages 落盘（`stub_upstream.DUMP_DIR_ENV`），那是模型真正收到的东西。

    ## needle 为什么从 Canon 回读，而不是写死

    写死桩产出的字符串会让这条断言变成「桩有没有改过输出」的测试。这里改成
    提交后回读 Canon（章节摘要、被提升的资产名），从真实内容里取 needle——
    桩换了输出，断言跟着变，验的始终是「第 2 章看不看得见第 1 章」。
    """
    global CURRENT_CHAPTER, CURRENT_PHASE
    CURRENT_PHASE = "postcommit"
    dump_dir = data_dir / "prompts"
    print("\n[2章] ---------- 第 1 章入 Canon，再写第 2 章 ----------")

    prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit")
    if prepared.status_code != 200:
        print(f"[2章] 提交前置检查失败 {prepared.status_code}"
              f" {prepared.text[:300]}，无法继续")
        return False
    pre = prepared.json()
    proposal_ids = [p["proposal_id"] for p in (pre.get("proposals") or [])]
    if pre.get("blocker_count"):
        print(f"[2章] 存在 {pre['blocker_count']} 条冲突，先不提交")
        return False

    committed = client.post(
        f"/api/chapters/{chapter_id}/commit",
        json={
            "base_draft_hash": pre["draft_hash"],
            "selected_proposal_ids": proposal_ids,
            "explicit_confirmation": True,
        },
    )
    if committed.status_code != 200:
        print(f"[2章] 提交失败 {committed.status_code} {committed.text[:400]}")
        return False
    print(f"[2章] 第 1 章已提交：接受提案 {len(proposal_ids)} 条")
    if not _postcommit_report(client, chapter_id, "[2章]")["ok"]:
        return False

    # 回读 Canon，取 needle。这一步顺带验了「提交真的改了库」——
    # 状态没变成 committed 说明提交只是返回了 200。
    first = client.get(f"/api/chapters/{chapter_id}").json()
    if first.get("status") != "committed":
        print(f"[2章] 提交后章节状态仍是 {first.get('status')}，Canon 没落库")
        return False
    summary = (first.get("summary") or "").strip()
    print(f"[2章] 第 1 章 Canon：状态={first.get('status')} 摘要 {len(summary)} 字")

    # needle 里**不要**用摘要正文。
    #
    # 第一版用的是「摘要里最长的一段连续中文」，跑出来 23/24 命中、看着很好，
    # 其实是假绿：桩产出的摘要是「桩内容：这是本地桩上游生成的占位文本……」，
    # 而桩给每个 Agent 的回答都是同一句。于是第 2 章任何一份 prompt 只要夹了
    # 任何桩产物就会命中，与第 1 章的 Canon 有没有传过来毫无关系。
    #
    # 章节标题才是干净的 needle：它只存在于第 1 章的记录里，第 2 章的指令
    # 刻意没提它，桩也不会自己造出这五个字。
    needles: list[tuple[str, str]] = []
    first_title = (first.get("title") or "").strip()
    if first_title:
        # 去掉「第一章 」这类前缀，只留真正独特的那部分。
        distinctive = first_title.split()[-1]
        needles.append((f"第1章标题「{distinctive}」", distinctive))
    # 按 asset_type 查：`/bible/{asset_type}` 是真实路由，没有「列出全部资产」
    # 那一条（`test_e2e_driver_not_stale` 拦下过我写错的 `/bible/assets`）。
    #
    # 类型走变量而不是字面量：那条守卫把 f-string 的占位符归一成 `{}` 再比对
    # 注册路由，字面量 `character` 会被当成一段真实路径而匹配不上 `{asset_type}`。
    asset_type = "character"
    canon_assets = client.get(
        f"/api/projects/{project_id}/bible/{asset_type}?status=canon"
    )
    if canon_assets.status_code == 200:
        items = canon_assets.json()
        print(f"[2章] Canon 角色 {len(items)} 条")
        for item in items[:2]:
            if item.get("name"):
                needles.append((f"Canon资产「{item['name']}」", item["name"]))
    else:
        print(f"[2章] 读 Canon 角色失败 {canon_assets.status_code}")

    if not needles:
        print("[2章] 提交后没有任何可用于断言的 Canon 内容"
              "（摘要为空且无 canon 资产）——这本身就是缺口")
        return False

    # 快照已有的 prompt 文件名。第 2 章的断言只看这之后新增的那些。
    before = {p.name for p in dump_dir.glob("*.json")} if dump_dir.is_dir() else set()
    print(f"[2章] 第 1 章留下 {len(before)} 份 prompt，后续只看新增的")

    second = post(f"/api/volumes/{volume_id}/chapters", {
        "chapter_number": 2, "title": "第二章 印上的字",
    })
    second_id = second["chapter_id"]
    CURRENT_CHAPTER = 2
    CURRENT_PHASE = "generation"
    blueprint_fields: dict = {}
    if not LIVE:
        # 第 2 章模拟向导：先确认完整规划，再写正文，生成阶段不重复规划。
        planning_start = len(stub.CALLS)
        planned = post(f"/api/chapters/{second_id}/blueprint", {
            "project_id": project_id, "instruction": "接着写。沈砚离开渡口之后的第一件事。",
        })
        planning_job_id = planned["job"]["job_id"]
        planned_job = _await_job(client, planning_job_id, label="[2章蓝图]", budget=600)
        if planned_job.get("status") != "completed" or not _compact_calls_ok(
            client, planning_job_id, stub.CALLS[planning_start:], planning=1, writing=0,
        ):
            print("[2章] 蓝图规划未完成或调用数不符")
            return False
        snapshot = client.get(f"/api/jobs/{planning_job_id}/workflow-state").json()
        if not snapshot.get("blueprint") or not snapshot.get("blueprint_hash"):
            print("[2章] 缺少可确认的蓝图或版本指纹")
            return False
        blueprint_fields = {"blueprint_job_id": planning_job_id, "blueprint_hash": snapshot["blueprint_hash"]}
    generation_start = len(stub.CALLS)
    accepted = post(f"/api/chapters/{second_id}/generate", {
        "project_id": project_id,
        # 刻意不在指令里重复第 1 章的任何内容：模型若知道第 1 章发生过什么，
        # 只能来自 Canon。指令里带一遍就把这条断言变成同义反复了。
        "instruction": "接着写。沈砚离开渡口之后的第一件事。",
        **_stub_generation_params(),
        **blueprint_fields,
    })
    job_id = accepted["job"]["job_id"]
    print(f"[2章] 第 2 章生成任务 {job_id}")
    second_started = time.monotonic()
    job = _await_job(client, job_id, label="[2章]",
                     budget=3600 if LIVE else 600)
    CHAPTER_RESULTS.append({"chapter_number": 2, "chapter_id": second_id, "job_id": job_id,
                            "status": job.get("status"), "elapsed_seconds": time.monotonic() - second_started})
    print(f"[2章] 第 2 章任务结束：status={job.get('status')}")
    if job.get("error_type"):
        print(f"      error_type={job['error_type']}")
        print(f"      detail={str(job.get('error_detail'))[:1000]}")

    ok = job.get("status") == "completed"
    if not LIVE:
        ok = _compact_calls_ok(client, job_id, stub.CALLS[generation_start:], planning=0) and ok
        generated_snapshot = client.get(f"/api/jobs/{job_id}/workflow-state").json()
        if generated_snapshot.get("blueprint_hash") != blueprint_fields["blueprint_hash"]:
            ok = False
            print("[2章] 生成时的蓝图指纹改变，未正确复用已确认蓝图")
    else:
        ok = _compact_calls_ok(client, job_id, [], planning=1) and ok
    if LIVE:
        # 真实模式下写作请求直接发往真实上游，桩只收到嵌入请求，拿不到 prompt
        # 全文，于是下面那段「从落盘 prompt 断言」永远是 0 份、永远误报失败
        # （第 6 轮就是这样：第 2 章整章跑通，脚本却以记忆链断了退出）。
        #
        # 这里退到只查上下文包分档。它弱一档：证明 ContextBuilder 组装出来了，
        # 证明不了渲染进了 prompt。渲染那段代码与模型无关，由桩模式那一轮负责，
        # 所以两种模式要各跑一次，不能拿真实模式的通过代替桩模式。
        print("[2章] 真实模式：拿不到 prompt 全文，只查上下文包分档"
              "（渲染进 prompt 那一段由桩模式负责）")
    else:
        corpus = _prompt_corpus(dump_dir, exclude=before)
        print(f"[2章] 第 2 章新增 prompt {len(corpus)} 份")
        if not corpus:
            print("[2章] 第 2 章没有落下任何 prompt，无法断言（任务可能没跑到写手）")
            ok = False

        for label, needle in needles:
            hits = [name for name, text in corpus.items() if needle in text]
            if hits:
                print(f"        命中 {label}（{len(hits)}/{len(corpus)} 份 prompt）")
            else:
                ok = False
                print(f"        缺失 {label}——第 2 章的 prompt 里没有第 1 章的痕迹")

        # 结构断言（查包的分档）+ 落盘 prompt 断言 + 反向对照，三者都要。
        #
        # 光有标题命中不够：标题也可能是从卷内章节清单里带过来的，与提交无关。
        # 所以还要看 `rolling_summary` 这一档。最近章节给已提交正文，
        # 更早章节给核对后的原文证据；自由摘要不作为已验证记忆注入。
        #
        # 两条断言查的是同一件事的两端，缺一不可：
        #   - 分档在不在（`/api/jobs/{job_id}/context-packet` 的 sections）
        #     —— 证明 ContextBuilder 组装出来了；
        #   - 标记有没有进 prompt（桩落盘的 messages）
        #     —— 证明它真到了模型眼前。组装对了而 prompt 里没有，是渲染或预算
        #     裁剪的问题，只查前者照不出来。
        #
        # 反向对照是这段的关键：同一个标记在第 1 章的 prompt 里必须是 0 次。
        # 第 1 章生成时还没有任何已提交章节，所以它出现即说明标记不专属于
        # 「上一章的 Canon」，那这条断言就不成立。有了这个 0，命中才有意义。
        marker = f"### 第 1 章 {first_title}（正文"
        before_corpus = _prompt_corpus(dump_dir, exclude=set()) if before else {}
        baseline = [
            name for name, text in before_corpus.items()
            if name in before and marker in text
        ]
        hits = [name for name, text in corpus.items() if marker in text]
        print(f"        rolling_summary 标记「{marker}」："
              f"第 1 章 {len(baseline)}/{len(before)} 份，"
              f"第 2 章 {len(hits)}/{len(corpus)} 份")
        if baseline:
            ok = False
            print("        反向对照失效：第 1 章的 prompt 里就有这个标记，"
                  "它不专属于「上一章的 Canon」，本断言不成立")
        if not hits:
            ok = False
            print("        缺失 rolling_summary——第 2 章的 prompt 里没有"
                  "「前面章节讲了什么」，记忆链在 ContextBuilder 这一层断了")
        elif first_title:
            # 那一档不能是空壳：必须真带着第 1 章的内容。
            distinctive = first_title.split()[-1]
            carried = [name for name in hits if distinctive in corpus[name]]
            if not carried:
                ok = False
                print(f"        rolling_summary 在场但不含第 1 章内容"
                      f"（找不到「{distinctive}」），可能是空壳")

    # 分档侧：直接问接口要 sections。这条比数 prompt 里的字符串更直接——
    # 它给出 `source_type` / `source_id`，能说出「是哪一章」，而不是
    # 「某处出现了某个词」。
    packet = client.get(f"/api/jobs/{job_id}/context-packet")
    sections = []
    if packet.status_code == 200:
        sections = ((packet.json().get("packet") or {}).get("sections")) or []
    if not sections:
        ok = False
        print(f"        接口没给出 sections（HTTP {packet.status_code}）——"
              "拿不到分档就分不清「设定没注入」与「注入了但模型不行」")
    else:
        kinds = sorted({s.get("source_type") for s in sections})
        rolling_ids = [
            s.get("source_id") for s in sections
            if s.get("source_type") == "rolling_summary"
        ]
        print(f"        包内分档 {len(sections)} 段，类型 {kinds}")
        if "chapter:1" not in rolling_ids:
            ok = False
            print(f"        rolling_summary 里没有 chapter:1（实际 {rolling_ids}）——"
                  "第 1 章虽已提交，却没进第 2 章的上下文")
        else:
            body = next(
                s.get("content") or "" for s in sections
                if s.get("source_type") == "rolling_summary"
                and s.get("source_id") == "chapter:1"
            )
            print(f"        chapter:1 分档 {len(body)} 字符")
            if first_title and first_title.split()[-1] not in body:
                ok = False
                print("        chapter:1 那一段里没有第 1 章的内容，可能是空壳")

    print(f"[2章] 上一章 Canon 是否传到下一章：{'通' if ok else '有缺口'}")
    return ok


#: 连续写到第几章（含）。默认 2 = 只跑上面那段第 1→2 章的断言。
#:
#: 大于 2 时进入「长跑」：第 1→2 章只证明记忆链接上了，证明不了它**撑得住**。
#: 这个项目的核心承诺是几十章后设定不崩，而会崩的地方只有写多了才出现——
#: 滚动摘要一路压缩后还准不准、上下文预算会不会把早期关键设定裁掉、事实冲突
#: 检查在章节多了以后会不会误报一片。桩给不出这些，必须真实模型连写。
TOTAL_CHAPTERS = int(os.environ.get("NOVEL_OS_E2E_CHAPTERS", "2") or 2)

#: 续跑：保留 `.tmp/e2e-run`，从第一个没写完的章接着写（NOVEL_OS_E2E_RESUME=1）。
#:
#: 长跑撞到问题、修好之后，此前的做法是从第 1 章重写——一晚上重启六次，白写了四十
#: 多分钟。续跑只需要库里已有的项目、卷与已提交章节，模型配置与密钥都在库里。
RESUME = os.environ.get("NOVEL_OS_E2E_RESUME") == "1"


def _write_progress(rows: list[dict], *, started: float) -> None:
    """进度落 `progress.json`：写到第几章、每章用时、预计还剩多久。

    长跑一跑一个多小时，被问「到哪了」时不该去翻几万行日志。
    """
    done = [row for row in rows if row.get("job_status") == "completed"]
    seconds = [row["seconds"] for row in done if row.get("seconds")]
    average = sum(seconds) / len(seconds) if seconds else None
    last = max((row["chapter"] for row in done), default=2)
    remaining = max(TOTAL_CHAPTERS - last, 0)
    progress = {
        "target_chapters": TOTAL_CHAPTERS,
        "last_completed_chapter": last,
        "remaining_chapters": remaining,
        "average_seconds_per_chapter": round(average) if average else None,
        "eta_minutes": round(remaining * average / 60) if average else None,
        "elapsed_minutes": round((time.time() - started) / 60),
        "failed": next((row for row in rows if row.get("job_status") not in (None, "completed")
                        or row.get("error") or (row.get("commit_previous") or {}).get("blocked")), None),
        "updated_at": time.strftime("%H:%M:%S"),
        "chapters": [
            {"chapter": row["chapter"], "status": row.get("job_status"), "seconds": row.get("seconds"),
             "words": row.get("words"), "rolling": row.get("rolling_chapters"),
             "truncated": len(row.get("truncated") or [])}
            for row in rows
        ],
    }
    (WORK / "progress.json").write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding="utf-8")


def _commit_like_a_user(client, chapter_id: str, label: str) -> dict:  # noqa: ANN001
    """照界面默认勾选提交，再把没有冲突的记忆更新应用进 Canon。

    记忆更新（角色状态、关系变化）由提交后闭环提取为待确认，要作者应用才进
    Canon。长跑里不应用，测的就不是真实的记忆链——后续章节会永远看不到角色
    变化。冲突项照界面默认不勾，由作者裁决，这里只记下来。
    """
    record: dict = {"committed": False}
    pre = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
    record["proposals"] = len(pre.get("proposals") or [])
    record["conflicts"] = [
        {"type": c.get("conflict_type"), "severity": c.get("severity"),
         "description": (c.get("description") or "")[:200]}
        for c in (pre.get("conflicts") or [])
    ]
    if pre.get("blocker_count"):
        print(f"      {label} 有 {pre['blocker_count']} 条阻断级事实冲突，停在这里等作者裁决")
        record["blocked"] = True
        return record
    selected = [p["proposal_id"] for p in (pre.get("proposals") or []) if p.get("selected_by_default")]
    response = client.post(f"/api/chapters/{chapter_id}/commit", json={
        "base_draft_hash": pre["draft_hash"],
        "selected_proposal_ids": selected,
        "explicit_confirmation": True,
    })
    if response.status_code != 200:
        print(f"      {label} 提交失败 {response.status_code} {response.text[:300]}")
        record["commit_error"] = response.text[:500]
        return record
    record["committed"] = True
    record["accepted_proposals"] = len(selected)
    postcommit = (response.json().get("postcommit") or {})
    record["postcommit"] = {
        key: postcommit.get(key)
        for key in ("completed", "failed", "pending_remaining") if key in postcommit
    }
    record["postcommit_check"] = _postcommit_report(client, chapter_id, label)
    if not record["postcommit_check"]["ok"]:
        return record

    after = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
    memory = [
        p["proposal_id"] for p in (after.get("proposals") or [])
        if p.get("kind") == "memory_patch" and p.get("status") == "candidate"
        and p.get("conflict_status") in (None, "none")
    ]
    record["memory_candidates"] = len(memory)
    if memory:
        applied = client.post(f"/api/chapters/{chapter_id}/memory-updates/apply", json={
            "selected_proposal_ids": memory, "explicit_confirmation": True,
        })
        record["memory_applied"] = len(memory) if applied.status_code == 200 else 0
        if applied.status_code != 200:
            record["memory_error"] = applied.text[:300]
    chapter = client.get(f"/api/chapters/{chapter_id}").json()
    record["summary_chars"] = len((chapter.get("summary") or "").strip())
    return record


def _chapter_metrics(client, job_id: str, chapter_id: str) -> dict:  # noqa: ANN001
    """一章生成完后值得横向比较的数：篇幅、审校、上下文包里带了哪些前文。"""
    detail = client.get(f"/api/chapters/{chapter_id}").json()
    report = detail.get("word_count_report") or {}
    findings = client.get(f"/api/jobs/{job_id}/findings").json()
    items = findings.get("items", findings) if isinstance(findings, dict) else findings
    by_severity: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for item in items or []:
        by_severity[item.get("severity")] = by_severity.get(item.get("severity"), 0) + 1
        by_category[item.get("category")] = by_category.get(item.get("category"), 0) + 1
    packet = (client.get(f"/api/jobs/{job_id}/context-packet").json().get("packet") or {})
    sections = packet.get("sections") or []
    kinds: dict[str, int] = {}
    for section in sections:
        kinds[section.get("source_type")] = kinds.get(section.get("source_type"), 0) + 1
    # 详情接口的字数对照只算已提交正文；这一章此刻还是草稿，按草稿用同一个
    # 计数函数算（规格 29.3 的口径），不然长跑表里一整列都是空。
    from database.state_manager import count_chinese_words
    from services.project_service import build_word_count_report

    draft = detail.get("draft_content") or ""
    project = client.get(f"/api/projects/{detail['project_id']}").json()
    target = client.get(f"/api/chapters/{chapter_id}/target-words").json().get("effective_target_words")
    draft_report = build_word_count_report(
        word_count=count_chinese_words(draft),
        target_words=int(target or project["chapter_target_words"]),
        tolerance=float(project["chapter_word_tolerance"]),
    ) if draft else None
    return {
        "words": draft_report.word_count if draft_report else report.get("word_count"),
        "verdict": draft_report.verdict if draft_report else report.get("verdict"),
        "findings_by_severity": by_severity,
        "findings_by_category": by_category,
        "packet_sections": kinds,
        "packet_tokens": sum(int(s.get("token_count") or 0) for s in sections),
        "packet_budget": packet.get("budget_limit"),
        # 滚动摘要里带着哪几章：记忆链撑不撑得住，第一眼看这个。
        "rolling_chapters": sorted(
            s.get("source_id") for s in sections if s.get("source_type") == "rolling_summary"
        ),
        "truncated": [
            {"type": t.get("source_type"), "label": t.get("label"), "reason": t.get("reason"),
             "dropped_entirely": t.get("dropped_entirely")}
            for t in (packet.get("truncated_sources") or [])
        ],
    }


def write_many_chapters(client, post, *, project_id: str, volume_id: str) -> list[dict]:  # noqa: ANN001
    """从第 2 章起逐章「提交上一章 → 写下一章」，写到 TOTAL_CHAPTERS。

    指令刻意只有「接着写。」：不给剧情提示，下一章写什么全靠近纲与前文——
    那正是要验的东西。给了具体情节，模型照指令写，记忆断了也看不出来。

    每章正文落盘 `chapters/chNN.md`，指标落 `many.json`。连续性要人读：
    数字能说明「前文在不在包里」，说明不了「模型有没有用对」。
    """
    out_dir = WORK / "chapters"
    out_dir.mkdir(parents=True, exist_ok=True)
    started_at = time.time()
    rows: list[dict] = []
    many_file = WORK / "many.json"
    if RESUME and many_file.exists():
        # 只留写完的那些：失败的那一章要重写，它的旧记录会误导进度。
        rows = [row for row in json.loads(many_file.read_text(encoding="utf-8"))
                if row.get("job_status") == "completed"]
    finished = {row["chapter"] for row in rows}
    listed = client.get(f"/api/volumes/{volume_id}/chapters").json()
    by_number = {c["chapter_number"]: c["chapter_id"] for c in listed}
    first = client.get(f"/api/chapters/{by_number[1]}").json() if 1 in by_number else {}
    (out_dir / "ch01.md").write_text(first.get("content") or first.get("draft_content") or "", encoding="utf-8")
    for number in range(2, TOTAL_CHAPTERS):
        previous = by_number.get(number)
        if number + 1 in finished:
            continue
        if number == 2 and previous is not None:
            second = client.get(f"/api/chapters/{previous}").json()
            (out_dir / "ch02.md").write_text(second.get("draft_content") or second.get("content") or "", encoding="utf-8")
        label = f"[长跑 {number + 1}/{TOTAL_CHAPTERS}]"
        print(f"\n{label} ---------- 提交第 {number} 章，写第 {number + 1} 章 ----------")
        row: dict = {"chapter": number + 1}
        if previous is None:
            print(f"{label} 找不到第 {number} 章，停止")
            break
        row["commit_previous"] = _commit_like_a_user(client, previous, label)
        if (not row["commit_previous"].get("committed")
                or not row["commit_previous"].get("postcommit_check", {}).get("ok")):
            row["error"] = "上一章提交或后处理未完成，不能继续验收记忆链。"
            rows.append(row)
            break
        if number + 1 in by_number:
            # 续跑：上一轮建过这一章但没写完，就地重写，不再新建（章号唯一）。
            chapter_id = by_number[number + 1]
        else:
            created = post(f"/api/volumes/{volume_id}/chapters", {
                "chapter_number": number + 1, "title": f"第{number + 1}章",
            })
            chapter_id = created["chapter_id"]
            by_number[number + 1] = chapter_id
        started = time.time()
        accepted = post(f"/api/chapters/{chapter_id}/generate", {
            "project_id": project_id, "instruction": "接着写。",
        })
        job_id = accepted["job"]["job_id"]
        job = _await_job(client, job_id, label=label, budget=3600)
        row["job_status"] = job.get("status")
        row["seconds"] = round(time.time() - started)
        if job.get("error_type"):
            row["error"] = f"{job.get('error_type')}: {str(job.get('error_detail'))[:500]}"
            print(f"{label} 任务失败：{row['error']}")
            rows.append(row)
            _write_progress(rows, started=started_at)
            (WORK / "many.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            break
        row.update(_chapter_metrics(client, job_id, chapter_id))
        draft = client.get(f"/api/chapters/{chapter_id}").json().get("draft_content") or ""
        (out_dir / f"ch{number + 1:02d}.md").write_text(draft, encoding="utf-8")
        print(f"{label} {row['job_status']} {row['seconds']}s {row.get('words')} 字 "
              f"前文 {row['rolling_chapters']} 截断 {len(row['truncated'])} 处")
        rows.append(row)
        (WORK / "many.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_progress(rows, started=started_at)
    # 最后一章也提交，让它的摘要与记忆更新也落库，便于事后检查整条链。
    last = by_number.get(TOTAL_CHAPTERS)
    if last is not None and rows and rows[-1].get("job_status") == "completed":
        rows[-1]["commit_self"] = _commit_like_a_user(client, last, f"[长跑 收尾]")
        if (not rows[-1]["commit_self"].get("committed")
                or not rows[-1]["commit_self"].get("postcommit_check", {}).get("ok")):
            rows[-1]["error"] = "最后一章提交或后处理未完成。"
    (WORK / "many.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


def resume_long_run(client, post, stub_port: int) -> int:  # noqa: ANN001
    """续跑：沿用库里的项目与卷，从第一个没写完的章接着写。

    嵌入走本地桩，而桩每次起在新端口上：库里那个 Provider 的 Base URL 还指着
    上一轮的端口，不改的话每次嵌入都连不上。
    """
    for provider in client.get("/api/providers").json():
        if provider.get("display_name") == "本地桩":
            client.put(f"/api/providers/{provider['provider_id']}",
                       json={"base_url": f"http://127.0.0.1:{stub_port}"})
    project = client.get("/api/projects").json()[0]
    volume = client.get(f"/api/projects/{project['project_id']}/volumes").json()[0]
    print(f"[续跑] 项目 {project['title']}，从已写完的章接着写到第 {TOTAL_CHAPTERS} 章")
    rows = write_many_chapters(client, post, project_id=project["project_id"], volume_id=volume["volume_id"])
    written = sum(1 for row in rows if row.get("job_status") == "completed")
    print(f"[续跑] 结束：已写完到第 {2 + written} 章")
    return 0 if 2 + written >= TOTAL_CHAPTERS and not any(row.get("error") for row in rows) else 6


def _run() -> int:
    import stub_upstream as stub

    COMPACT_CHECKS.clear()
    CHAPTER_RESULTS.clear()
    if CORE_ONLY and (not LIVE or TOTAL_CHAPTERS != 2 or RESUME):
        raise SystemExit("小规模真实验收仅允许全新两章，不能续跑或改用桩模式。")

    if RESUME and (WORK / "novel_os.db").exists():
        data_dir = WORK
    else:
        data_dir = fresh_data_dir()
    os.environ["NOVEL_OS_DATA_DIR"] = str(data_dir)
    os.environ["CREWAI_STORAGE_DIR"] = str(data_dir / "crewai")
    # 把每次上游请求的完整 messages 落盘。看「上下文组装到底喂了什么」
    # 只能靠全文——正文质量首先取决于设定/近纲/前文有没有真进 prompt。
    os.environ[stub.DUMP_DIR_ENV] = str(data_dir / "prompts")
    if LIVE:
        # 真实模式下写作请求根本不经过桩，落盘目录只会收到嵌入请求；
        # 保留也没用，去掉可以少一处存放正文的地方。
        os.environ.pop(stub.DUMP_DIR_ENV, None)

    stub_server = stub.serve()
    RESOURCES.stub_server = stub_server
    stub_port = stub_server.server_address[1]
    print(f"[1/9] 桩上游已起：http://127.0.0.1:{stub_port}")

    import threading

    import httpx
    import uvicorn

    from main import RuntimePaths

    paths = RuntimePaths.resolve(str(data_dir))

    # 自己 bind 再把 socket 交给 uvicorn，而不是让它按 port=0 自己挑：
    # 这样端口在启动**之前**就已知，不必等服务起来再回读，也没有
    # 「先探一个空闲口、关掉、再让 uvicorn 去 bind」那个竞态窗口。
    #
    # 这一步必须在建 app 之前：浏览器模式会把端口号注入首页 HTML，
    # 传 0 进去会让页面里的连接信息指向 0 端口。桩式脚本自己不读那个值，
    # 但注入内容错了就等于没在验真实入口。
    import socket

    listen = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    RESOURCES.listener = listen
    listen.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listen.bind(("127.0.0.1", API_PORT))
    api_port = listen.getsockname()[1]

    app, entry = build_app_under_test(paths, api_port)
    RESOURCES.app = app
    config = uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="info")
    server = uvicorn.Server(config)
    RESOURCES.server = server
    # 信号处理只能装在主线程；uvicorn 在别的线程里跑 run() 会因此抛错。
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    def _serve() -> None:
        try:
            server.run(sockets=[listen])
        except BaseException as exc:  # noqa: BLE001 - 这是诊断脚本，要看到全部原因
            import traceback

            print("后端启动失败：", repr(exc))
            traceback.print_exc()

    RESOURCES.server_thread = threading.Thread(target=_serve, daemon=True)
    RESOURCES.server_thread.start()

    # 头名是 `X-Novel-OS-Token`（`utils/auth.py`），不是 Authorization。
    client = httpx.Client(
        base_url=f"http://127.0.0.1:{api_port}",
        headers={"X-Novel-OS-Token": TOKEN},
        timeout=120.0,
    )
    RESOURCES.client = client
    for _ in range(80):
        try:
            # 规格 26.1 的健康检查在根路径，不在 /api 下。
            if client.get("/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    else:
        print("后端没起来")
        return 1
    print(
        f"[2/9] 后端已起：http://127.0.0.1:{api_port}"
        f"（入口 {entry}，数据目录 {data_dir}）"
    )

    # 外层分派的问题只报警不中止：它跟下面的章节生成管线是两件独立的事，
    # 因为外层坏了就不去验管线，会白丢一次十几分钟的真实生成。
    web_problems = check_web_layer(client, entry, api_port)
    if web_problems:
        print("      浏览器模式外层有问题：")
        for problem in web_problems:
            print(f"      - {problem}")
    elif entry.startswith("web_main"):
        print("      浏览器模式外层分派检查通过（首页免令牌 / 令牌已注入 / "
              "禁缓存 / 静态资源免令牌 / /api 仍需令牌 / 未知路径不兜底）")

    def post(path: str, payload: dict) -> dict:
        response = client.post(path, json=payload)
        if response.status_code >= 400:
            raise SystemExit(f"POST {path} -> {response.status_code}\n{response.text}")
        return response.json()

    if RESUME and (WORK / "novel_os.db").exists():
        return resume_long_run(client, post, stub_port)

    # ---------- Provider 与模型 ----------
    stub_provider = post("/api/providers", {
        "display_name": "本地桩",
        "provider_type": "openai_compatible",
        "base_url": f"http://127.0.0.1:{stub_port}",
        # 桩不校验鉴权头，这里只是为了让 Provider 创建通过必填校验。
        # 名字写成一眼看得出是假的：仓库里躺一个形似真 key 的字符串会养坏
        # 习惯，也可能触发密钥扫描告警。
        "api_key": "not-a-real-key-local-stub-only",
    })
    provider = stub_provider
    if LIVE:
        # 真上游只在这里出现一次，且 key 从环境读、立刻被后端 DPAPI 加密落盘，
        # 之后全链只用 api_key_ref（规格 19.1）。脚本自己不留副本、不打印。
        if LIVE_CONFIGURATION is not None:
            if LIVE_KEY_LOADER is None:
                raise SystemExit("配置了真实模型，但未提供进程内密钥读取入口。")
            response = client.post("/api/providers", json={
                **LIVE_CONFIGURATION["provider"], "api_key": LIVE_KEY_LOADER(),
            })
            # 不把失败响应原文或请求体写日志，避免校验错误回显凭据。
            if response.status_code >= 400:
                raise SystemExit(f"创建隔离 Provider 失败：HTTP {response.status_code}")
            provider = response.json()
            del response
        else:
            missing = [k for k in ("NOVEL_OS_E2E_BASE_URL", "NOVEL_OS_E2E_API_KEY",
                                   "NOVEL_OS_E2E_MODEL") if not os.environ.get(k)]
            if missing:
                raise SystemExit(f"NOVEL_OS_E2E_LIVE=1 但缺少：{'、'.join(missing)}")
            provider = post("/api/providers", {
                "display_name": "真实上游",
                "provider_type": os.environ.get("NOVEL_OS_E2E_PROTOCOL", "anthropic"),
                "base_url": os.environ["NOVEL_OS_E2E_BASE_URL"],
                "api_key": os.environ["NOVEL_OS_E2E_API_KEY"],
            })
    print(f"[3/9] Provider 已建：{provider['display_name']}（不回显密钥）")

    chat_model = post("/api/models", {
        "provider_id": provider["provider_id"],
        # wire model ID 原样进上游请求体，所以真实模式必须用站点真有的那个 ID。
        "wire_model_id": (LIVE_CONFIGURATION["model"]["wire_model_id"] if LIVE_CONFIGURATION
                          else os.environ["NOVEL_OS_E2E_MODEL"] if LIVE else "stub-writer"),
        "display_name": "实测写手" if LIVE else "桩写手",
        "context_window": 200000,
        # 两种模式都给 16384。写手按目标字数申请额度（utils/prose_budget.py）：
        # 3000 字、容差 20% 约需正文 5400 + 思考预留 8192，这一档是模型天花板，
        # 夹取逻辑取两者的 min（agents/base.py `_output_tokens`）。桩模式原先填 4096，
        # 2026-10-26 起生成前预检会判它「放不下正文」直接拒绝——那正是预检该做的，
        # 但这里要验的是整条管线，不是预检。
        "max_output_tokens": 16384,
        "supports_structured": True,
        "supports_streaming": True,
        "price_input_per_1m": None if LIVE else 3.0,
        "price_output_per_1m": None if LIVE else 15.0,
        # 服务商私有的请求体字段（迁移 026），例如关掉默认思考：
        # NOVEL_OS_E2E_EXTRA_BODY='{"thinking": {"type": "disabled"}}'。
        # 只在真实模式生效：桩不认识这些字段。
        **({"extra_body": json.loads(os.environ["NOVEL_OS_E2E_EXTRA_BODY"])}
            if LIVE and not LIVE_CONFIGURATION and os.environ.get("NOVEL_OS_E2E_EXTRA_BODY") else {}),
        **(LIVE_CONFIGURATION["model"] if LIVE_CONFIGURATION else {}),
    })
    embed_model = post("/api/models", {
        # 嵌入始终走桩：真实模式下 `provider` 指向中转站，而中转站一般不转发
        # 嵌入接口，指过去只会让向量索引整条链报错，与写作质量无关。
        "provider_id": stub_provider["provider_id"],
        "wire_model_id": "stub-embed",
        "display_name": "桩嵌入",
        "context_window": 8192,
        "supports_embedding": True,
        "embedding_dimensions": 8,
    })
    print("[4/9] 两个模型配置已建（对话 + 嵌入）")

    bindings = client.get("/api/capability-bindings").json()
    for binding in bindings:
        slot = binding["capability_slot"]
        target = embed_model if slot == "embedding" else chat_model
        response = client.put(
            f"/api/capability-bindings/{slot}",
            json={"model_config_id": target["model_config_id"]},
        )
        if response.status_code >= 400:
            raise SystemExit(f"绑定 {slot} 失败：{response.text}")
    readiness = client.get("/api/readiness").json()
    print(f"[5/9] 九个槽位已绑定，readiness.ready={readiness['ready']}")
    if not readiness["ready"]:
        print("     未就绪：", readiness["unbound_required_slots"], readiness["provider_issues"])

    if CORE_ONLY:
        # 小规模实测失败即停；禁止 Agent 自行增加结构化重试。
        for agent in client.get("/api/agents").json():
            agent_id = agent["agent_id"]
            response = client.patch(f"/api/agents/{agent_id}/limits", json={"max_retries": 1})
            if response.status_code >= 400:
                raise SystemExit(f"限制 Agent 尝试次数失败：HTTP {response.status_code}")

    # ---------- 项目 / 卷 / 章 ----------
    project = post("/api/projects", {
        "title": "雾河渡口",
        "genre": "悬疑",
        "chapter_target_words": 3000,
    })
    project_id = project["project_id"]
    volume = post(f"/api/projects/{project_id}/volumes", {
        "volume_number": 1, "title": "第一卷 铜印",
    })
    chapter = post(f"/api/volumes/{volume['volume_id']}/chapters", {
        "chapter_number": 1, "title": "第一章 雾里的人",
    })
    chapter_id = chapter["chapter_id"]
    print(f"[6/9] 项目 / 卷 / 章已建：{project['title']} → {chapter['title']}")

    # ---------- 设定库 ----------
    # 为什么要录设定：不录的话 ContextPacket 里角色、红线、世界规则全是空的，
    # 于是「上下文组装有没有把设定喂进 prompt」这个问题**问不出来**——
    # prompt 里查不到任何设定痕迹，既可能是组装漏了，也可能是本来就没东西可组。
    # 两种情况在输出上一模一样，所以必须先让库里有料。
    seeded = 0

    def seed(asset_type: str, payload: dict) -> str | None:
        """录一条 Canon，返回 asset_id。

        `status=canon`：手动表单录入即用户确认（规格 5.1），这样它才是 Canon
        而不是待确认候选，才会进写作上下文。
        """
        nonlocal seeded
        response = client.post(
            f"/api/projects/{project_id}/bible/{asset_type}",
            json={**payload, "status": "canon", "canon_since_chapter": 1},
        )
        if response.status_code >= 400:
            print(f"      录入 {asset_type} 失败 {response.status_code}："
                  f"{response.text[:300]}")
            return None
        seeded += 1
        return response.json().get("asset_id")

    protagonist_id = seed("character", {
        "name": "沈砚",
        "summary": "七年前把铜印埋进祠堂砖缝的人，如今被迫交出它。",
        "payload": {
            "role_type": "protagonist",
            "identity": "雾河渡口的摆渡人，真实身份是青岚宗前任少主",
            "appearance": "左手虎口有一道旧疤，握桨时会发白",
            "motivation": "查清七年前那桩交接为什么会死人",
            "abilities": ["水性极好", "会一点青岚宗的听风术"],
            "power_level": "筑基三层，多年未进",
        },
    })

    # 红线没有 severity 字段：红线就是不可违反，「可以违反的红线」概念上
    # 不成立（见 `RedlinePayload` 类文档）。`scope=character` 必须带
    # `scope_ref_id`——不然无法判断这条红线约束的是谁，校验会直接拒。
    seed("redline", {
        "name": "沈砚不得使用青岚宗禁术",
        "summary": "他为此被放逐，用了就等于自认罪名。",
        "payload": {
            "statement": "沈砚不得动用青岚宗禁术「焚魂」",
            "scope": "character" if protagonist_id else "global",
            **({"scope_ref_id": protagonist_id} if protagonist_id else {}),
            "rationale": "他被放逐的罪名就是私习禁术，用了等于自证。",
        },
    })

    seed("world_rule", {
        "name": "听风术只在水面上生效",
        "summary": "离水三丈即失效，这是雾河一带的常识。",
        "payload": {
            "description": "听风术需以流水为介质，离水面三丈即完全失效。",
            "constraints": ["离水面三丈以上时听风术完全失效"],
            "exceptions": ["大雾天水汽弥漫，有效范围可略微延长"],
            "applies_to": "雾河流域",
        },
    })
    print(f"[6.5/9] 设定库已录入 {seeded}/3 条 Canon（角色 / 红线 / 世界规则）")

    chat_ok = None
    tools_ok = None
    if not CORE_ONLY:
        # ---------- 对话 → 向导这条链 ----------
        #
        # ## 为什么要在这里验
        #
        # 「生成第 5 章」里的章号要穿过四层才能到向导：意图 Agent 的结构化输出 →
        # `IntentResult.chapter_number` → 服务层按章号查章 → 卡片 payload 的
        # `chapter_id`。单测把 provider 换掉了，验的是各层自己；这一步是唯一一次
        # 让它跑在真 HTTP、真服务、真库上。
        #
        # ## 它证明什么、不证明什么
        #
        # 证明：**管线**接得住章号，而且解析不到目标时不会发一张点不开的卡。
        # 不证明：真模型在这段 prompt 下会不会给出 `chapter_number`——桩是靠正则
        # 取数的（见 `stub_upstream._plausible` 的说明）。那件事只有真上游能答，
        # 所以下面的措辞一律是「管线」。
        chat_ok = True

        def chat_says(message: str) -> tuple[dict, str]:
            """开一个会话、发一句话，返回 (响应体, session_id)。

            要 session_id 是为了随后再拉一次历史：卡片有三条出口（非流式响应、
            流式 done 帧、历史读取），而形状不一致的表现是「刚发的卡能点、刷新
            一下变死钮」。只验发送响应查不出这一类。
            """
            session = post("/api/chat/sessions", {"project_id": project_id, "mode": "chat"})
            body = post(
                f"/api/chat/sessions/{session['session_id']}/messages",
                {"content": message, "tags": [], "chapter_id": chapter_id},
            )
            return body, session["session_id"]

        def wizard_card_of(cards: list) -> dict | None:
            for card in cards or []:
                if card.get("card_type") == "open_chapter_wizard":
                    return card
            return None

        # 第 1 章是上面刚建的那一章，所以这句话有一个真实存在的目标。
        said, said_session = chat_says("生成第 1 章")
        wizard_cards = [
            card for card in said.get("cards", [])
            if card.get("card_type") == "open_chapter_wizard"
        ]
        if said.get("intent") != "start_chapter_creation":
            # 记号一律用 ASCII：Windows 控制台默认 GBK，`✓`/`✗`（U+2713/2717）
            # 会让 print 抛 UnicodeEncodeError，把脚本在这里整条打断——
            # 于是「断言不成立」表现成「脚本崩了」，方向完全错。
            print(f"      [x] 意图判成了 {said.get('intent')}，期望 start_chapter_creation")
            chat_ok = False
        elif not wizard_cards:
            print("      [x] 判成创作意图却没有下发向导卡")
            chat_ok = False
        elif wizard_cards[0].get("chapter_id") != chapter_id:
            # 这正是本轮修的那个洞：卡片 payload 原先是空的，用户到向导里还得
            # 把同一句话再说一遍。
            print(f"      [x] 向导卡没带上目标章：{wizard_cards[0].get('chapter_id')!r}"
                  f" ≠ {chapter_id!r}")
            chat_ok = False
        else:
            print(f"      [ok] 「生成第 1 章」-> 向导卡带着 chapter_id={chapter_id[:8]}")

        # 历史读取那条出口。
        #
        # 卡片参数存在 `payload` TEXT 列里，而契约里它们是顶层字段，所以三条出口
        # （非流式响应、流式 done 帧、历史读取）各自都要展开。不一致的表现是
        # 「刚发出来的卡能点，刷新一下变死钮」——复现要求先刷新，只验发送响应
        # 永远看不到。这条洞真的发生过（见 test_seam_guards.py::TestCardShapeSeam）。
        history = client.get(f"/api/chat/sessions/{said_session}/messages")
        if history.status_code >= 400:
            print(f"      [x] 拉历史失败 {history.status_code}")
            chat_ok = False
        else:
            replayed = None
            for msg in history.json():
                found = wizard_card_of(msg.get("cards", []))
                if found:
                    replayed = found
                    break
            if replayed is None:
                print("      [x] 历史里读不回那张向导卡")
                chat_ok = False
            elif replayed.get("chapter_id") != chapter_id:
                print(f"      [x] 历史里的向导卡形状不同："
                      f"chapter_id={replayed.get('chapter_id')!r}")
                chat_ok = False
            elif "payload" in replayed:
                # `payload` 是存储列，契约里没有这个字段。外露它就说明这条出口
                # 没走展开，前端读顶层会拿到 undefined。
                print("      [x] 历史里的卡外露了 payload，说明没走展开")
                chat_ok = False
            else:
                print("      [ok] 历史读回的卡与发送响应同形（刷新后仍可点）")

        # 不存在的章：**不该发卡**。发一张点不开的卡比不发更糟——向导自己不能建章，
        # 而第 1 步的确认文案不会提醒用户章号是回落猜的。
        missing, _ = chat_says("生成第 998 章")
        if wizard_card_of(missing.get("cards", [])) is not None:
            print("      [x] 第 998 章不存在，却仍下发了向导卡")
            chat_ok = False
        else:
            print("      [ok] 不存在的章不发卡，改在正文里说明")

        print(f"[6.8/9] 对话 → 向导管线：{'通' if chat_ok else '有缺口'}")

        # ------------------------------------------------------------------
        # [6.9/9] 工具循环：AI 自己查设定、提问、提交提案
        #
        # ## 为什么这一步必须在 e2e 里跑
        #
        # 工具调用的整条链只有走真 socket 才成立：
        #
        #   1. `tools` 要真的进请求体。`drop_params=True` 会静默丢掉上游不接受的
        #      参数，丢掉 tools 的表现是「AI 光说不做」——它收不到工具，只能用
        #      自然语言描述意图，而调用方在等 tool_calls。没有任何报错。
        #   2. 只发工具调用时 `content` 是 null，而本项目的适配器原先会把它判成
        #      EMPTY_RESPONSE。那一行判断在 MockTransport 之外。
        #   3. 工具结果要以 `role="tool"` 回到下一轮，且 `tool_call_id` 要对得上。
        #      对不上不报错，只让模型读到错位的数据。
        #
        # 三条都是「单测两侧都绿、功能是坏的」那一类。
        # ------------------------------------------------------------------
        tools_ok = True
        calls_before = len(stub.CALLS)

        agentic_session = client.post(
            "/api/chat/sessions", json={"project_id": project_id, "mode": "chat"},
        )
        if agentic_session.status_code >= 400:
            print(f"      [x] 建工具对话会话失败 {agentic_session.status_code}")
            tools_ok = False
            agentic_sid = ""
        else:
            agentic_sid = agentic_session.json()["session_id"]

        if agentic_sid and LIVE:
            # 真实模式：上游是真模型，没有剧本可对。「几个选项」「第几轮提交设定」
            # 都是模型自己的决定，按桩剧本判失败只会制造误报（2026-09-29 实测：
            # 真模型给了 4 个选项，被判成「选项数不对」）。这里只验两件与模型无关的事：
            # 请求链路通、工具调用被解析执行；以及确认之前提案一条都不许多出来。
            proposals_before = client.get(f"/api/projects/{project_id}/proposals")
            count_before = len(proposals_before.json()) if proposals_before.status_code < 400 else None
            live_turn = client.post(
                f"/api/chat/sessions/{agentic_sid}/agentic",
                json={"content": "帮我开一本新书，东方玄幻，宗门与灵气那一套。"},
                timeout=180,
            )
            if live_turn.status_code >= 400:
                print(f"      [x] 工具对话请求失败 {live_turn.status_code}：{live_turn.text[:200]}")
                tools_ok = False
            else:
                said = live_turn.json()
                print(f"      [..] 真实模型：stop_reason={said.get('stop_reason')!r} "
                      f"tools_used={said.get('tools_used')} 选项 {len(said.get('pending_options') or [])} 个 "
                      f"卡片 {len(said.get('cards') or [])} 张（{said.get('rounds')} 轮）")
                if not said.get("tools_used") and not said.get("pending_options") and not said.get("cards"):
                    print("      [x] 一次工具都没用、也没有反问或卡片：工具可能没进请求体（AI 光说不做）")
                    tools_ok = False
                after = client.get(f"/api/projects/{project_id}/proposals")
                if count_before is not None and after.status_code < 400 and len(after.json()) > count_before:
                    print("      [x] 用户还没确认，提案已经多出来了（违反最高原则 13、17）")
                    tools_ok = False
                elif tools_ok:
                    print("      [ok] 工具调用链路通，确认之前没有任何设定落库")
        elif agentic_sid:
            first = client.post(
                f"/api/chat/sessions/{agentic_sid}/agentic",
                json={"content": "帮我开一本新书"},
                timeout=120,
            )
            if first.status_code >= 400:
                print(f"      [x] 工具对话请求失败 {first.status_code}：{first.text[:200]}")
                tools_ok = False
            else:
                said = first.json()
                # 桩的剧本第 0 轮是 read_settings、第 1 轮是 ask_user，所以这次
                # 应当停在「等你回答」并带回两个选项。
                if said.get("stop_reason") != "awaiting_answer":
                    print(f"      [x] 期望停在 awaiting_answer，实际 {said.get('stop_reason')!r}")
                    tools_ok = False
                elif len(said.get("pending_options") or []) != 2:
                    print(f"      [x] 选项数不对：{said.get('pending_options')}")
                    tools_ok = False
                elif "read_settings" not in (said.get("tools_used") or []):
                    # 这一条是最要紧的：它证明工具调用真的被解析出来并执行了。
                    print(f"      [x] 没有执行 read_settings：{said.get('tools_used')}")
                    tools_ok = False
                else:
                    fills = said["pending_options"][0].get("fills", "")
                    if len(fills) < 8 or fills == said["pending_options"][0].get("label"):
                        print(f"      [x] 选项的回填话术不成句：{fills!r}")
                        tools_ok = False
                    else:
                        print(f"      [ok] AI 查了设定并反问，带 2 个选项"
                              f"（{said.get('rounds')} 轮）")

                # tools 有没有真的进请求体 —— 看桩记下的 tool_count。
                new_calls = stub.CALLS[calls_before:]
                with_tools = [c for c in new_calls if int(c.get("tool_count") or 0) > 0]
                if not with_tools:
                    print("      [x] 桩没有在任何一次请求里看到 tools："
                          "工具定义被丢掉了，模型收不到工具（表现为「AI 光说不做」）")
                    tools_ok = False
                else:
                    print(f"      [ok] tools 真的进了请求体（{with_tools[0]['tool_count']} 个）")

        # 点选项 → 回填话术当成下一句话发出去 → 桩剧本走到 propose_settings。
        if agentic_sid and tools_ok and not LIVE:
            second = client.post(
                f"/api/chat/sessions/{agentic_sid}/agentic",
                json={"content": "我想写东方玄幻，宗门与灵气那一套，主角一路突破境界。"},
                timeout=120,
            )
            if second.status_code >= 400:
                print(f"      [x] 第二轮工具对话失败 {second.status_code}")
                tools_ok = False
            else:
                said2 = second.json()
                cards = said2.get("cards") or []
                if said2.get("stop_reason") != "awaiting_confirmation":
                    print(f"      [x] 期望停在 awaiting_confirmation，"
                          f"实际 {said2.get('stop_reason')!r}")
                    tools_ok = False
                elif not cards:
                    print("      [x] 说是等确认却没有卡片")
                    tools_ok = False
                elif not cards[0].get("request_id"):
                    # 没有 request_id 就是死钮 —— 本仓库修过一次的形状
                    # （`append_chat_message` 的文档记着）。
                    print(f"      [x] 确认卡没有 request_id，审批钮是死的：{cards[0]}")
                    tools_ok = False
                elif "payload" in cards[0]:
                    print("      [x] 卡外露了 payload，说明这条出口没走展开")
                    tools_ok = False
                else:
                    print(f"      [ok] 提交设定产出待确认卡（request_id="
                          f"{str(cards[0]['request_id'])[:8]}）")

                # 最要紧的一条：确认之前，设定**不得**已经出现在提案里。
                #
                # 查 proposals 而不是 canon：如果闸门失效，桩造的设定会以 candidate
                # 身份出现在这里 —— 那比直接进 canon 更可能是实际的失效形态
                # （执行逻辑本身只造 candidate）。
                pending = client.get(f"/api/projects/{project_id}/proposals")
                if pending.status_code < 400:
                    leaked = [
                        a.get("name") for a in pending.json()
                        if "桩造的" in str(a.get("name") or "")
                    ]
                    if leaked:
                        print(f"      [x] 用户还没确认，设定已经落成提案了：{leaked}"
                              "（违反最高原则 13、17）")
                        tools_ok = False
                    else:
                        print("      [ok] 确认之前设定没有落库（闸门生效）")

                # 确认之后才落 candidate。
                if tools_ok and cards and cards[0].get("request_id"):
                    rid = cards[0]["request_id"]
                    confirmed = client.post(f"/api/chat/actions/{rid}/confirm")
                    executed = client.post(
                        "/api/chat/actions/execute", json={"request_id": rid},
                    )
                    if confirmed.status_code >= 400 or executed.status_code >= 400:
                        print(f"      [x] 确认或执行失败："
                              f"{confirmed.status_code}/{executed.status_code}")
                        tools_ok = False
                    else:
                        after = client.get(f"/api/projects/{project_id}/proposals")
                        landed = [
                            a for a in (after.json() if after.status_code < 400 else [])
                            if "桩造的" in str(a.get("name") or "")
                        ]
                        if not landed:
                            print("      [x] 确认之后设定仍然没落成提案")
                            tools_ok = False
                        elif any(a.get("status") == "canon" for a in landed):
                            # 一道确认不该直接进 Canon —— 还要在设定库里再批一次。
                            print("      [x] 一次确认就进了 Canon，跳过了第二道闸门")
                            tools_ok = False
                        else:
                            statuses = {a.get("status") for a in landed}
                            print(f"      [ok] 确认后落成 candidate（{len(landed)} 条，"
                                  f"状态 {statuses}），仍需在设定库再批一次")

        print(f"[6.9/9] 工具循环（AI 自己查设定/提问/提案）：{'通' if tools_ok else '有缺口'}")

    # ---------- 生成 ----------
    started = time.time()
    generation_start = len(stub.CALLS)
    accepted = post(f"/api/chapters/{chapter_id}/generate", {
        "project_id": project_id,
        "instruction": "开篇。沈砚夜里在渡口等人，交出七年前埋下的铜印。留一个钩子。",
        **_stub_generation_params(),
    })
    job_id = accepted["job"]["job_id"]
    print(f"[7/9] 已提交生成任务 {job_id}，等待完成……")

    # `JobStatus.terminal` 只含前三个。awaiting_user 不是终态：人审网关
    # （规格最高原则 13：草稿不是事实）在这里停下等用户表态，脚本代替用户
    # 回一个 approved 让流程继续——这正是要实测的那一段。
    terminal = {"completed", "failed", "cancelled"}
    last_node = None
    answered = 0
    job: dict = {}
    # 等待上限。桩模式整章 25 秒，真实模型一次调用就可能 20 秒以上，
    # 23 次调用加六个 Crew 成员轮转，十分钟根本不够。
    #
    # 这个数字曾经写死 600，代价是：循环到点退出、脚本继续走收尾、后端被关，
    # 而 LangGraph 还在 `plan_chapter` 里，于是抛
    # `RuntimeError: cannot schedule new futures after shutdown`。
    # 那个报错看起来像 CrewAI 或 LangGraph 的并发缺陷，实际是驱动脚本
    # 提前拔了电源——**诊断工具谎报病因**比它不工作更糟，所以留这段注释。
    budget_seconds = 3600 if LIVE else 600
    while time.time() - started < budget_seconds:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job.get("current_node") != last_node:
            last_node = job.get("current_node")
            print(f"      节点：{last_node}（{job['status']}，"
                  f"{time.time() - started:.0f}s）")
        if job["status"] in terminal:
            break
        if job["status"] == "awaiting_user":
            if answered >= 3:
                print("      人审网关反复要人表态，停止应答")
                break
            answered += 1
            response = client.post(
                f"/api/jobs/{job_id}/resolve-interrupt",
                json={"decision": "approved"},
            )
            print(f"      人审网关：回 approved（第 {answered} 次）"
                  f" -> {response.status_code}")
            if response.status_code >= 400:
                print("      ", response.text[:500])
                break
        time.sleep(1.0)

    elapsed = time.time() - started
    CHAPTER_RESULTS.append({"chapter_number": 1, "chapter_id": chapter_id, "job_id": job_id,
                            "status": job.get("status"), "elapsed_seconds": elapsed})
    if job.get("status") not in terminal:
        # 说出「是我不等了」，而不是让读者以为任务失败。这两件事的处置不同：
        # 前者该调 budget_seconds，后者该查 error_detail。
        print(f"[8/9] 等待超时：已等 {elapsed:.0f}s（上限 {budget_seconds}s），"
              f"任务仍是 {job.get('status')}，停在节点 {job.get('current_node')}。"
              "后端即将关闭，工作流会在中途被打断——这不是工作流的缺陷。")
    print(f"[8/9] 任务结束：status={job['status']} 用时 {elapsed:.0f}s")
    if job.get("error_type"):
        print(f"      error_type={job['error_type']}")
        print(f"      detail={str(job.get('error_detail'))[:2000]}")
    compact_ok = _compact_calls_ok(client, job_id, stub.CALLS[generation_start:], planning=1)

    # ---------- 读回结果 ----------
    print("[9/9] 读回结果：")
    events = client.get(f"/api/jobs/{job_id}/node-events?limit=500").json()
    entries = events.get("entries", [])
    print(f"      调用记录 {len(entries)} 条（总 {events.get('total_count')}）")
    for entry in entries:
        flag = "ok" if entry.get("succeeded") else "FAIL"
        price_known = not LIVE or (LIVE_CONFIGURATION is not None and all(
            LIVE_CONFIGURATION["model"].get(name) is not None
            for name in ("price_input_per_1m", "price_output_per_1m")
        ))
        print(f"        {flag:4} {entry.get('agent_id'):24} "
              f"{entry.get('latency_ms')}ms "
              f"in={entry.get('input_tokens')} out={entry.get('output_tokens')} "
              f"cost={entry.get('cost') if price_known else '未知'}")
        if not entry.get("succeeded"):
            print(f"             {str(entry.get('error_detail'))[:400]}")

    detail = client.get(f"/api/chapters/{chapter_id}")
    if detail.status_code == 200:
        body = detail.json()
        text = body.get("draft_content") or body.get("content") or ""
        print(f"      章节状态={body.get('status')} 草稿 {len(text)} 字")
        if text:
            print("      开头：", text[:160].replace("\n", " "))
            Path(WORK / "chapter.txt").write_text(text, encoding="utf-8")

    for name, path in (
        ("候选", f"/api/jobs/{job_id}/candidates"),
        ("审稿意见", f"/api/jobs/{job_id}/findings"),
    ):
        response = client.get(path)
        if response.status_code == 200:
            items = response.json().get("items", [])
            print(f"      {name} {len(items)} 条")
        else:
            print(f"      {name} 读取失败 {response.status_code} {response.text[:200]}")

    packet = client.get(f"/api/jobs/{job_id}/context-packet")
    if packet.status_code == 200 and packet.json().get("packet"):
        blob = json.dumps(packet.json()["packet"], ensure_ascii=False)
        print(f"      上下文包 {len(blob)} 字符")

    # 「生成完成」不等于「这一章能提交」——真去问一次前置检查。
    prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit")
    if prepared.status_code == 200:
        body = prepared.json()
        print(f"      可提交={body.get('awaiting_explicit_commit')} "
              f"提案 {len(body.get('proposals') or [])} 条 "
              f"冲突 {body.get('blocker_count')} 条")
        if body.get("message"):
            print(f"      提交前置提示：{body['message']}")
    else:
        print(f"      提交前置检查失败 {prepared.status_code} {prepared.text[:300]}")

    # ---------- 上下文组装：录进去的设定有没有真到 prompt 里 ----------
    #
    # 这是正文质量的**上限**所在。桩不产出好文笔，所以这条链能不能写好小说，
    # 在桩跑法下唯一可查的就是「模型拿到的信息够不够」：设定漏了，再强的
    # 上游也只能编。所以逐项在全量 prompt 里找关键词。
    dump_dir = data_dir / "prompts"
    if dump_dir.is_dir():
        corpus: dict[str, str] = {}
        for path in sorted(dump_dir.glob("*.json")):
            try:
                body = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            corpus[path.name] = " ".join(
                str(m.get("content", "")) for m in body.get("messages", [])
            )
        print(f"      落盘 prompt {len(corpus)} 份（{dump_dir}）")
        probes = (
            ("角色名", "沈砚"),
            ("角色外貌细节", "虎口"),
            ("角色能力", "听风术"),
            ("红线条目", "焚魂"),
            ("世界规则细节", "三丈"),
            ("本次指令", "铜印"),
        )
        for label, needle in probes:
            hits = [name for name, text in corpus.items() if needle in text]
            mark = "命中" if hits else "缺失"
            where = f"（{len(hits)}/{len(corpus)} 份）" if hits else ""
            print(f"        {mark} {label:8}「{needle}」{where}")

    # ---------- 第 1 章真入 Canon，再写第 2 章 ----------
    #
    # 这一段是整个脚本存在的理由里最关键的一条，也是它此前**没有**验的：
    # 上一章提交后的 Canon 有没有真的传给下一章。
    #
    # 停在 prepare-commit 时，这个问题问不出来——那一步只算提案，什么都没写。
    # 而「记忆链断了」不会报错：第 2 章照样生成、照样通过审校，只是模型没看见
    # 第 1 章发生过什么。要到几十章后表现为「设定莫名其妙变了」，届时无从追查。
    chapter2_ok = job.get("status") == "completed" and compact_ok and commit_and_write_second_chapter(
        client=client,
        post=post,
        project_id=project_id,
        volume_id=volume["volume_id"],
        chapter_id=chapter_id,
        data_dir=data_dir,
        stub=stub,
    )

    many_rows: list[dict] = []
    if TOTAL_CHAPTERS > 2 and chapter2_ok:
        many_rows = write_many_chapters(
            client, post, project_id=project_id, volume_id=volume["volume_id"],
        )

    # 桩侧统计：真正发出去多少次请求、每次带了多大的 prompt
    print(f"      桩上游收到 {len(stub.CALLS)} 次请求")
    for call in stub.CALLS[:40]:
        print(f"        {call['model']:14} max_tokens={call['max_tokens']} "
              f"temp={call['temperature']} schema={call['has_schema']} "
              f"prompt={call['prompt_chars']}字")

    Path(WORK / "calls.json").write_text(
        json.dumps(stub.CALLS, ensure_ascii=False, indent=2), encoding="utf-8")

    if LIVE:
        # 真实模式的产出要看得见：这个脚本此前只回答「链路通不通」，
        # 而「写出来的东西能不能看」必须把正文摊到眼前才判得了。
        # 落一份文件而不是只打印：终端会截断，而正文要逐段读。
        detail = client.get(f"/api/chapters/{chapter_id}").json()
        # 第 1 章此时已提交：提交把正文从 draft_content 移进 content、草稿列置空。
        # 只读 draft_content 会落出一份 0 字的 draft.md，看着像正文丢了（第 6 轮）。
        draft = detail.get("draft_content") or detail.get("content") or ""
        out = WORK / "draft.md"
        out.write_text(draft, encoding="utf-8")
        print(f"\n[9/9] 正文已写出：{out}（{len(draft)} 字符）")
        report = detail.get("word_count_report") or {}
        if report:
            print(f"      字数判定：{report.get('verdict')} —— {report.get('message')}")
        print("      —— 正文开头 ——")
        for line in draft.splitlines()[:12]:
            print("      " + line)

    # 退出码要分得开：生成链和对话链是两条独立的链，一个笼统的「失败」
    # 会让人从错误的那头开始查。
    # 除了终端输出，落一份机器可读的验收摘要，便于 CI、人工复核和多模型横向比较。
    # 不写入密钥、正文或完整 prompt；详细请求仍由 calls.json / draft.md 单独保存。
    exit_code = 0
    if job.get("status") != "completed":
        exit_code = 2
    elif chat_ok is False:
        exit_code = 3
    # 记忆链断了必须让脚本失败，否则这段验证等于只是打印。退出码单独一个：
    # 「第 1 章的 Canon 没传给第 2 章」与「生成链跑不通」的处置完全不同。
    elif not chapter2_ok:
        exit_code = 4
    # 工具循环单独一个码：它的失败面与上面三条都不同（工具没进请求体、
    # 闸门失效、卡片形状不对），处置也不同。
    elif tools_ok is False:
        exit_code = 5
    # 长跑没写到目标章数：记忆链撑不住的第一现场，单独一个码。
    elif TOTAL_CHAPTERS > 2 and (
        sum(1 for row in many_rows if row.get("job_status") == "completed") < TOTAL_CHAPTERS - 2
        or any(row.get("error") for row in many_rows)
    ):
        exit_code = 6
    elif not compact_ok or not all(COMPACT_CHECKS):
        exit_code = 7
    summary = {
        "live": LIVE,
        "exit_code": exit_code,
        "job_id": job_id,
        "chapter_id": chapter_id,
        "job_status": job.get("status"),
        "chat_ok": chat_ok,
        "chapter2_ok": chapter2_ok,
        "chapters_target": TOTAL_CHAPTERS,
        "chapters_written": sum(row["status"] == "completed" for row in CHAPTER_RESULTS)
                            + sum(1 for row in many_rows if row.get("job_status") == "completed"),
        "chapters": CHAPTER_RESULTS,
        "tools_ok": tools_ok,
        "compact_workflow_ok": bool(COMPACT_CHECKS) and all(COMPACT_CHECKS),
        "node_event_count": len(entries),
        "prompt_call_count": None if LIVE else len(stub.CALLS),
        "scope": "two_chapter_core" if CORE_ONLY else "full",
    }
    global PENDING_SUMMARY
    PENDING_SUMMARY = summary
    return exit_code


def main() -> int:
    global RESOURCES, PENDING_SUMMARY
    RESOURCES = DriverResources()
    PENDING_SUMMARY = None
    try:
        result = _run()
    finally:
        if BEFORE_STOP is not None:
            BEFORE_STOP()
        stop_resources()
    if PENDING_SUMMARY is not None:
        PENDING_SUMMARY["resources_drained"] = True
        (WORK / "summary.json").write_text(
            json.dumps(PENDING_SUMMARY, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"      验收摘要：{WORK / 'summary.json'}（exit_code={result}）")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
