"""数据统计（作者视角）聚合测试。

规格依据：18.1（首屏与统计）、23.1（空态要说明发生了什么）、
17.2（门禁只看 blocker，不用百分制总分）、最高原则 13（草稿不是事实）。

## 这组测试主要防什么

统计屏最容易出的错不是崩，而是**数字看着合理但含义不对**。逐条钉住：

- 草稿被算进字数（草稿不进版本表，原则 13）；
- 「还没有目标总字数」显示成进度 0%；
- 「还没有任何审校」显示成通过率 0%；
- 相邻版本差分在窗口边界上把整章算成当天新增；
- 「部分接受」被当成拒绝，接受率偏低；
- 还没处置的改写进了接受率的分母。

另外钉住 9a 的那个决定本身：补丁应用**不**在 `chapter_versions` 留版本，
所以生产代码永不写 `source='agent'`。这条不是实现细节而是承诺——
它决定了「AI 生成字数」为什么永远算不出来，所以用测试守住，
免得以后有人顺手加一条写入把版本表语义弄脏。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.state_manager import StateManager, new_id, utcnow_iso
from main import create_app, generate_launch_token
from services.stats_service import UNAVAILABLE_METRICS, WINDOW_DAYS
from tests.conftest_db import make_chapter, make_job, make_project, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def token() -> str:
    return generate_launch_token()


@pytest.fixture
def client(token: str, temp_data_dir: Path):
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def db(client: TestClient) -> Database:
    return client.app.state.db


@pytest.fixture
def project_id(db: Database) -> str:
    return make_project(db, title="黑焰纪")


def fetch(client: TestClient, project_id: str) -> dict:
    response = client.get(f"/api/projects/{project_id}/stats")
    assert response.status_code == 200, response.text
    return response.json()


def add_version(
    db: Database,
    chapter_id: str,
    *,
    version_number: int,
    word_count: int,
    source: str = "commit",
    days_ago: int = 0,
) -> None:
    """直接种一条版本记录。

    `days_ago` 按**本地时区**回退再转 UTC 存——统计按本地日界分组，
    用 UTC 的午夜种数据会在非零时区把记录落到隔一天去，让断言随时区飘。
    """
    stamp = (datetime.now().astimezone() - timedelta(days=days_ago)).replace(
        hour=12, minute=0, second=0, microsecond=0
    )
    db.execute(
        """
        INSERT INTO chapter_versions
            (version_id, chapter_id, version_number, content, word_count,
             source, source_detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_id(), chapter_id, version_number, "正文" * max(1, word_count // 2),
         word_count, source, "测试种入", stamp.astimezone(tz=None).isoformat()),
    )


def add_finding(
    db: Database,
    *,
    job_id: str,
    chapter_id: str,
    severity: str = "major",
    category: str = "logic",
    resolved: int = 0,
    revision_round: int = 0,
) -> None:
    db.execute(
        """
        INSERT INTO findings
            (finding_id, job_id, chapter_id, source_agent, category, severity,
             description, auto_fixable, resolved, revision_round, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (new_id(), job_id, chapter_id, "reviewer_reader", category, severity,
         "这里的动机没有交代", resolved, revision_round, utcnow_iso()),
    )


def add_patch(db: Database, chapter_id: str, *, decision: str) -> None:
    db.execute(
        """
        INSERT INTO revision_patches
            (patch_id, job_id, chapter_id, based_on_findings, edits,
             unresolved_findings, user_decision, accepted_edit_ids, created_at)
        VALUES (?, NULL, ?, '[]', '[]', '[]', ?, '[]', ?)
        """,
        (new_id(), chapter_id, decision, utcnow_iso()),
    )


# ============================================================================
# 令牌门禁（规格 19.2）与不存在的项目
# ============================================================================


def test_stats_requires_launch_token(token: str, temp_data_dir: Path) -> None:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as bare:
        assert bare.get("/api/projects/whatever/stats").status_code == 401


def test_missing_project_is_404_with_chinese_message(client: TestClient) -> None:
    response = client.get("/api/projects/nope/stats")
    assert response.status_code == 404
    # 规格 23.1：错误要说明发生了什么，不能只给状态码。
    assert "不存在" in response.json()["detail"]["message"]


# ============================================================================
# 空态：算不出来与「是 0」必须分开
# ============================================================================


def test_project_without_chapters_explains_why_empty(
    client: TestClient, project_id: str
) -> None:
    data = fetch(client, project_id)

    assert data["writing"]["chapter_count"] == 0
    assert data["writing"]["committed_words"] == 0
    # 一章都没有时完成率不是 0%，是「算不出」。
    assert data["writing"]["chapter_completion_ratio"] is None
    assert data["writing"]["avg_chapter_words"] is None
    assert data["writing"]["avg_daily_words"] is None
    assert "还没有章节" in data["message"]


def test_chapters_without_commit_says_so(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, status="drafting")
    make_chapter(db, project_id, volume_id, number=2, status="drafting")

    data = fetch(client, project_id)
    assert data["writing"]["chapter_count"] == 2
    assert data["writing"]["committed_chapter_count"] == 0
    assert data["writing"]["chapter_completion_ratio"] == 0.0
    # 有章节但没入库：要说清「统计只算落到正文的」，不能让用户以为白写了。
    assert "还没有任何一章提交入库" in data["message"]


def test_no_target_total_words_means_no_progress_ratio(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, content="一" * 500, status="committed")

    data = fetch(client, project_id)
    # 没填目标总字数 → 不显示进度条，而不是假装 0%（与驾驶舱同口径）。
    assert data["writing"]["target_total_words"] is None
    assert data["writing"]["progress_ratio"] is None


def test_progress_ratio_uses_user_supplied_target(
    client: TestClient, db: Database
) -> None:
    project_id = make_project(db, title="有目标的书", target_total_words=1000)
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, content="一" * 250, status="committed")

    data = fetch(client, project_id)
    assert data["writing"]["target_total_words"] == 1000
    assert data["writing"]["progress_ratio"] == pytest.approx(0.25)


# ============================================================================
# 字数与日产出
# ============================================================================


def test_committed_words_and_completion(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, content="一" * 300, status="committed")
    make_chapter(db, project_id, volume_id, number=2, content="一" * 500, status="committed")
    make_chapter(db, project_id, volume_id, number=3, content="一" * 100, status="drafting")

    data = fetch(client, project_id)
    writing = data["writing"]
    # 未提交的那一章不计入字数：统计只算落到正文的。
    assert writing["committed_words"] == 800
    assert writing["committed_chapter_count"] == 2
    assert writing["chapter_count"] == 3
    assert writing["chapter_completion_ratio"] == pytest.approx(2 / 3)
    assert writing["avg_chapter_words"] == 400


def test_daily_output_uses_adjacent_version_diff(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="committed")

    add_version(db, chapter_id, version_number=1, word_count=1000, days_ago=2)
    add_version(db, chapter_id, version_number=2, word_count=1800, days_ago=1)
    add_version(db, chapter_id, version_number=3, word_count=1700, days_ago=0)

    daily = {item["day"]: item["words"] for item in fetch(client, project_id)["writing"]["daily_output"]}
    today = datetime.now().astimezone().date()

    # 第一版没有前值，整篇计为新增；之后按差分。
    assert daily[(today - timedelta(days=2)).isoformat()] == 1000
    assert daily[(today - timedelta(days=1)).isoformat()] == 800
    # 净删字的那天给负数，不截成 0——「今天在精简」不该看起来像「今天没写」。
    assert daily[today.isoformat()] == -100


def test_draft_does_not_count_as_output(
    client: TestClient, db: Database, project_id: str
) -> None:
    """草稿不是事实（原则 13）。

    草稿不进版本表，所以在编辑器里敲的字不该出现在统计里。
    这条是整屏字数口径的地基。
    """
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="drafting")
    db.execute(
        "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
        ("一" * 5000, chapter_id),
    )

    writing = fetch(client, project_id)["writing"]
    assert writing["daily_output"] == []
    assert writing["committed_words"] == 0
    # 口径必须随数据下发，不能靠前端自己写一句。
    assert writing["draft_words"] == 5000
    dashboard_card = next(card for card in client.get("/api/dashboard").json()["projects"]
                          if card["project_id"] == project_id)
    assert dashboard_card["draft_words"] == 5000
    assert dashboard_card["committed_words"] == 0
    assert "二者不相加" in writing["note"]


def test_version_outside_window_does_not_inflate_first_day(
    client: TestClient, db: Database, project_id: str
) -> None:
    """窗口边界上不能把整章算成当天新增。

    差分要在该章全部版本上取前值，然后才按窗口筛。倒过来做的话窗口内第一条
    版本会拿不到前值而整篇计为新增——一章几千字凭空算成那天写的。
    """
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="committed")

    # 窗口之外的旧版本：3000 字。
    add_version(db, chapter_id, version_number=1, word_count=3000, days_ago=WINDOW_DAYS + 5)
    # 窗口内只加了 200 字。
    add_version(db, chapter_id, version_number=2, word_count=3200, days_ago=1)

    daily = fetch(client, project_id)["writing"]["daily_output"]
    assert len(daily) == 1
    assert daily[0]["words"] == 200


def test_window_endpoints_span_the_whole_window(
    client: TestClient, db: Database, project_id: str
) -> None:
    """窗口两端要随数据下发，且是闭区间。

    前端拿这两个日期铺格子——一天一格，共 WINDOW_DAYS 格，有产出的天才画柱子。
    没有这两个字段时前端只能 map `daily_output`，于是「只有一天有产出」画出来
    是一根撑满整幅的柱子（实测 1576×80 的通幅紫色块）。

    端点必须由服务端算：窗口按服务端本地日期取，前端自己 `new Date()` 一旦时区
    或跨零点错开一天，柱子就与轴标错位。
    """
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="committed")
    add_version(db, chapter_id, version_number=1, word_count=500, days_ago=1)

    writing = fetch(client, project_id)["writing"]
    start = date.fromisoformat(writing["window_start"])
    end = date.fromisoformat(writing["window_end"])

    assert end == datetime.now().astimezone().date()
    # 闭区间：两端都算在内，所以差值是 WINDOW_DAYS - 1。
    assert (end - start).days == WINDOW_DAYS - 1
    assert writing["window_days"] == WINDOW_DAYS
    # 有产出的天必须落在窗口内，否则前端按日期填格子会丢柱子。
    for item in writing["daily_output"]:
        assert start <= date.fromisoformat(item["day"]) <= end


def test_streak_counts_back_from_today(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="committed")

    for index, days_ago in enumerate([0, 1, 2, 4], start=1):
        add_version(db, chapter_id, version_number=index, word_count=100 * index, days_ago=days_ago)

    writing = fetch(client, project_id)["writing"]
    # 今天、昨天、前天连着；第 4 天前那条被中间的空档隔断。
    assert writing["streak_days"] == 3
    assert writing["active_day_count"] == 4
    assert "从今天往前数" in writing["streak_note"]


def test_streak_not_broken_by_today_without_writing(
    client: TestClient, db: Database, project_id: str
) -> None:
    """今天还没写不算断：一天写作日还没过完。"""
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1, status="committed")

    add_version(db, chapter_id, version_number=1, word_count=500, days_ago=2)
    add_version(db, chapter_id, version_number=2, word_count=900, days_ago=1)

    assert fetch(client, project_id)["writing"]["streak_days"] == 2


# ============================================================================
# 审校链路
# ============================================================================


def test_severity_buckets_always_present(
    client: TestClient, db: Database, project_id: str
) -> None:
    """三档恒在。

    前端不该靠「键不存在」推断「没有 blocker」——那种推断在返回体裁剪过
    一次之后就会变成默默漏报阻断项。
    """
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="minor")

    review = fetch(client, project_id)["review"]
    assert review["by_severity"] == {"blocker": 0, "major": 0, "minor": 1}


def test_no_findings_means_ratio_is_none_not_zero(
    client: TestClient, db: Database, project_id: str
) -> None:
    """「还没审校过」≠「一条都没解决」。"""
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1)

    review = fetch(client, project_id)["review"]
    assert review["finding_total"] == 0
    assert review["resolved_ratio"] is None
    assert review["avg_revision_round"] is None
    assert review["reviewed_chapter_count"] == 0


def test_findings_resolution_and_blockers(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id)

    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="blocker", resolved=1, revision_round=1)
    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="blocker", resolved=0, revision_round=2)
    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="major", resolved=1, revision_round=1)
    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="minor", resolved=0, category="style")

    review = fetch(client, project_id)["review"]
    assert review["finding_total"] == 4
    assert review["by_severity"] == {"blocker": 2, "major": 1, "minor": 1}
    assert review["resolved_count"] == 2
    assert review["unresolved_count"] == 2
    assert review["resolved_ratio"] == pytest.approx(0.5)
    # 未解决的阻断项是要用户处理的那一档，单独给出。
    assert review["unresolved_blocker_count"] == 1
    assert review["max_revision_round"] == 2
    assert review["by_category"] == {"logic": 3, "style": 1}
    assert review["reviewed_chapter_count"] == 1


def test_unresolved_blocker_surfaces_in_message(
    client: TestClient, db: Database, project_id: str
) -> None:
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(
        db, project_id, volume_id, number=1, content="一" * 200, status="committed"
    )
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id)
    add_finding(db, job_id=job_id, chapter_id=chapter_id, severity="blocker")

    assert "阻断级审校意见，请到审阅面板核对当前稿" in fetch(client, project_id)["message"]


def test_other_project_findings_do_not_leak(
    client: TestClient, db: Database, project_id: str
) -> None:
    """别的项目的审校意见不能算进来。

    聚合端点最隐蔽的一类错就是漏了 project_id 条件：数字看着合理，
    但是两本书的数据混在一起。
    """
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1)

    other = make_project(db, title="另一本书")
    other_volume = make_volume(db, other)
    other_chapter = make_chapter(db, other, other_volume, number=1)
    other_job, _ = make_job(db, other, chapter_id=other_chapter)
    add_finding(db, job_id=other_job, chapter_id=other_chapter, severity="blocker")
    add_patch(db, other_chapter, decision="accepted")
    add_version(db, other_chapter, version_number=1, word_count=9999)

    data = fetch(client, project_id)
    assert data["review"]["finding_total"] == 0
    assert data["revision"]["patch_total"] == 0
    assert data["writing"]["daily_output"] == []


# ============================================================================
# 修订接受率（9d）——数据源是补丁表，不是版本表
# ============================================================================


def test_acceptance_ratio_counts_partial_as_accepted(
    client: TestClient, db: Database, project_id: str
) -> None:
    """部分接受算接受：用户留下了其中一些编辑，那次改写起了作用。"""
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)

    add_patch(db, chapter_id, decision="accepted")
    add_patch(db, chapter_id, decision="partial")
    add_patch(db, chapter_id, decision="rejected")

    revision = fetch(client, project_id)["revision"]
    assert revision["accepted_count"] == 1
    assert revision["partial_count"] == 1
    assert revision["rejected_count"] == 1
    assert revision["decided_count"] == 3
    assert revision["acceptance_ratio"] == pytest.approx(2 / 3)


def test_pending_patches_stay_out_of_denominator(
    client: TestClient, db: Database, project_id: str
) -> None:
    """还没处置的改写不进分母，否则接受率会随「有多少待办」上下跳。"""
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)

    add_patch(db, chapter_id, decision="accepted")
    add_patch(db, chapter_id, decision="pending")
    add_patch(db, chapter_id, decision="pending")

    revision = fetch(client, project_id)["revision"]
    assert revision["patch_total"] == 3
    assert revision["pending_count"] == 2
    assert revision["decided_count"] == 1
    assert revision["acceptance_ratio"] == pytest.approx(1.0)


def test_no_patches_means_ratio_is_none(
    client: TestClient, db: Database, project_id: str
) -> None:
    revision = fetch(client, project_id)["revision"]
    assert revision["patch_total"] == 0
    assert revision["acceptance_ratio"] is None


# ============================================================================
# 刻意不提供的指标（9a 的决定）
# ============================================================================


def test_unavailable_metrics_are_explained_not_hidden(
    client: TestClient, project_id: str
) -> None:
    """算不出来的指标要带原因下发，而不是前端写死一句话。

    「为什么没有这个数」是用户会问的问题，答案必须跟着数据走，
    否则界面上的说法与后端的实际口径会各自演化。
    """
    unavailable = fetch(client, project_id)["unavailable"]
    metrics = [item["metric"] for item in unavailable]

    assert len(unavailable) == len(UNAVAILABLE_METRICS)
    assert any("AI 生成字数" in name for name in metrics)
    assert any("审校通过率" in name for name in metrics)
    # token 与费用不在这一屏，但要说清它在哪，不能让用户以为没有这个功能。
    reasons = " ".join(item["reason"] for item in unavailable)
    assert "调用统计" in reasons
    # 「这是一个决定不是遗漏」必须说出来，否则读起来像没做完。
    assert "决定" in reasons


def test_notes_carry_no_markdown_markup(
    client: TestClient, db: Database, project_id: str
) -> None:
    """下发给界面的说明文案里不能有 markdown 标记。

    前端把这些字段当**纯文本**渲染（没有也不该有 markdown 解析器），所以
    `**强调**` 会带着星号原样显示在屏幕上。实测踩过一次：统计屏上写着
    「字数一律指\\*\\*已经落到正文的字数\\*\\*」。

    这类缺陷前端测试抓不到——断言写的是 `/已经落到正文的字数/` 这种子串匹配，
    星号在两侧，正则照样命中。只有把它当后端的输出契约来守才拦得住。

    强调一律用「」，那是这份代码库其余中文文案的写法。
    """
    volume_id = make_volume(db, project_id)
    make_chapter(db, project_id, volume_id, number=1, status="drafting")
    data = fetch(client, project_id)

    notes = [
        data["message"],
        data["writing"]["note"],
        data["writing"]["streak_note"],
        data["review"]["note"],
        data["revision"]["note"],
        *[item["reason"] for item in data["unavailable"]],
    ]
    for note in notes:
        assert "**" not in note, f"说明文案里有 markdown 星号：{note}"
        # 反引号同理：屏幕上会显示成一个孤立的撇号。
        assert "`" not in note, f"说明文案里有 markdown 反引号：{note}"


def test_production_never_writes_agent_source() -> None:
    """9a 的决定，用测试守住。

    补丁应用只改 `draft_content`、不在 `chapter_versions` 留版本，所以生产代码
    永不写 `source='agent'`。这正是「AI 生成字数」算不出来的原因。

    为什么值得一条守卫：往版本表里塞草稿中间态不会立刻报错，但会让
    「回退到某一版」从「回到我确认过的正文」变成「回到某次改写的中途」——
    等到用户真去回退时才发现，那时已经晚了。CHECK 约束里仍保留 `'agent'`
    这个取值（改 CHECK 要重建表，代价大于收益），所以它拦不住误写，
    这条测试才是实际的闸门。

    ## 为什么用 AST 而不是搜字符串

    搜字符串会命中文档与注释——`state_manager.save_chapter_content` 的
    docstring 正是在解释「为什么不用 agent」，一条解释决定的注释被守卫判成
    违规，只会让人把守卫删掉。所以只看真正的传参与 SQL 字面量。
    """
    import ast
    from pathlib import Path as _Path

    backend = _Path(__file__).resolve().parent.parent
    offenders: list[str] = []

    for path in backend.rglob("*.py"):
        parts = set(path.parts)
        if parts & {"tests", ".venv", "__pycache__"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(backend)

        for node in ast.walk(tree):
            # 形态一：save_chapter_content(..., source="agent")
            if isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if (
                        keyword.arg == "source"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value == "agent"
                    ):
                        offenders.append(f"{where}:{node.lineno} 传了 source=\"agent\"")

            # 形态二：绕过上面那个函数，直接拼 SQL 写死 'agent'。
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                sql = node.value.lower()
                if "insert into chapter_versions" in sql and "'agent'" in sql:
                    offenders.append(f"{where}:{node.lineno} SQL 里写死了 'agent'")

    assert offenders == [], (
        "生产代码写了 source='agent'，这会把草稿中间态混进版本表：\n"
        + "\n".join(offenders)
        + "\n\nAI 改写经用户确认后以 source='commit' 落库，不单独留版本。"
        "若确实要改这个决定，先更新 schemas/stats.py 里 StatsUnavailable 的说明"
        "与本测试，别让承诺和实现分叉。"
    )


def test_zero_finding_review_has_run_and_coverage(client, db, project_id):
    """零意见是完成过审稿，不能与从未审稿混淆。"""
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id)
    job_id, _ = make_job(db, project_id, chapter_id=chapter_id, status="completed")
    db.execute(
        "INSERT INTO finding_review_rounds (review_id, job_id, chapter_id, completed_at) VALUES (?, ?, ?, ?)",
        (new_id(), job_id, chapter_id, utcnow_iso()),
    )
    result = fetch(client, project_id)["review"]
    assert result["finding_total"] == 0
    assert result["review_run_count"] == 1
    assert result["reviewed_chapter_count"] == 1
    # 改稿仍保留历史覆盖，返回说明必须明确它不能证明新稿已经审过。
    StateManager(db).save_chapter_draft(chapter_id, "审稿之后的新内容")
    edited = fetch(client, project_id)["review"]
    assert edited["review_run_count"] == 1
    assert "不代表当前稿已经审过" in edited["note"]
