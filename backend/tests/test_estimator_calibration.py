"""估算器校准报告的取数侧（`ContextBuilder.calibration_report`）。

纯统计那一半在 `test_token_estimation.py::TestCalibration`。这里测的是
「从库里把哪些行凑成样本」——那部分的坑全在 SQL 口径上：

- 一个 job 可能有多次 agent_run（重试、多个 Agent 节点共用一份上下文），
  按 SUM 聚合会把同一份上下文重复计数，真实值被抬高，于是估算显得偏低。
  低估是危险方向，凭空造出来的低估会误导人去下调系数。
- 上游没返回 usage 时 `input_tokens` 是 0，那是「没测到」不是「估高了」。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from database.state_manager import new_id, utcnow_iso
from services.context_builder import ContextBuilder
from tests.conftest_db import (
    make_chapter,
    make_job,
    make_project,
    make_test_db,
    make_volume,
)


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = make_test_db(tmp_path)
    yield database
    database.close()


@pytest.fixture
def builder(db: Database) -> ContextBuilder:
    return ContextBuilder(db)


def _packet(
    db: Database,
    *,
    job_id: str,
    chapter_id: str | None,
    estimated: int,
) -> str:
    packet_id = new_id()
    db.execute(
        """
        INSERT INTO context_packets
            (packet_id, job_id, chapter_id, total_tokens, budget_limit,
             content_hash, builder_version, built_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (packet_id, job_id, chapter_id, estimated, 100_000,
         f"hash-{packet_id}", "heuristic-1", utcnow_iso()),
    )
    return packet_id


def _run(db: Database, *, job_id: str, input_tokens: int) -> None:
    db.execute(
        """
        INSERT INTO agent_runs
            (run_id, job_id, agent_id, contract_version, schema_version,
             prompt_version, provider, model_name, capability_slot, status,
             input_tokens, output_tokens, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_id(), job_id, "prose_writer", "1", "1", "v1",
         "openai_compatible", "fake-model-for-test", "creative_longform",
         "ok", input_tokens, 500, utcnow_iso()),
    )


@pytest.fixture
def novel(db: Database) -> dict:
    project_id = make_project(db, title="校准取数测试")
    volume_id = make_volume(db, project_id)
    chapter_id = make_chapter(db, project_id, volume_id, number=1)
    return {"project_id": project_id, "chapter_id": chapter_id}


class TestPairing:
    def test_estimate_and_truth_are_joined_by_job(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        job_id, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
        _packet(db, job_id=job_id, chapter_id=novel["chapter_id"], estimated=1_200)
        _run(db, job_id=job_id, input_tokens=1_000)

        report = builder.calibration_report()
        assert report.sample_count == 1
        assert report.median_ratio == pytest.approx(1.2)

    def test_retries_do_not_inflate_the_truth(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        """同一个 job 三次调用，真实值取 MAX 而不是 SUM。

        取 SUM 的话真实值变 3000，比值掉到 0.4，报告会宣称「严重低估」——
        而实际上估算是偏高的。这条错报会把人推向下调系数，正是最危险的方向。
        """
        job_id, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
        _packet(db, job_id=job_id, chapter_id=novel["chapter_id"], estimated=1_200)
        for _ in range(3):
            _run(db, job_id=job_id, input_tokens=1_000)

        report = builder.calibration_report()
        assert report.sample_count == 1
        assert report.actual_total == 1_000
        assert report.is_conservative

    def test_packet_without_any_run_is_not_a_sample(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        """组装了上下文但任务没跑起来——没有真实值可比，不算样本。"""
        job_id, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
        _packet(db, job_id=job_id, chapter_id=novel["chapter_id"], estimated=1_200)

        assert builder.calibration_report().sample_count == 0

    def test_zero_usage_run_is_dropped(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        """上游没返回 usage（流式路径常见）时不当成低估。"""
        job_id, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
        _packet(db, job_id=job_id, chapter_id=novel["chapter_id"], estimated=1_200)
        _run(db, job_id=job_id, input_tokens=0)

        report = builder.calibration_report()
        assert report.sample_count == 0
        assert report.underestimated_count == 0


class TestScoping:
    def test_project_filter_excludes_other_projects(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        job_a, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
        _packet(db, job_id=job_a, chapter_id=novel["chapter_id"], estimated=1_200)
        _run(db, job_id=job_a, input_tokens=1_000)

        other = make_project(db, title="另一本书")
        other_volume = make_volume(db, other)
        other_chapter = make_chapter(db, other, other_volume, number=1)
        job_b, _ = make_job(db, other, chapter_id=other_chapter)
        _packet(db, job_id=job_b, chapter_id=other_chapter, estimated=9_000)
        _run(db, job_id=job_b, input_tokens=1_000)

        scoped = builder.calibration_report(project_id=novel["project_id"])
        assert scoped.sample_count == 1
        assert scoped.estimated_total == 1_200

        assert builder.calibration_report().sample_count == 2

    def test_chat_packets_appear_only_in_the_unscoped_report(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        """对话模式的 packet 没有 chapter_id，因此按项目筛选时进不来。

        这是迁移 002 的遗留（context_packets 没有 project_id）。写成测试而不是
        注释：否则日后有人看到「按项目筛少了几条」会当成 bug 去改 SQL。
        """
        job_id, _ = make_job(db, novel["project_id"])
        _packet(db, job_id=job_id, chapter_id=None, estimated=1_200)
        _run(db, job_id=job_id, input_tokens=1_000)

        assert builder.calibration_report(project_id=novel["project_id"]).sample_count == 0
        assert builder.calibration_report().sample_count == 1

    def test_limit_is_clamped_and_takes_the_newest(
        self, db: Database, builder: ContextBuilder, novel: dict
    ) -> None:
        for index in range(5):
            job_id, _ = make_job(db, novel["project_id"], chapter_id=novel["chapter_id"])
            _packet(db, job_id=job_id, chapter_id=novel["chapter_id"], estimated=1_000)
            _run(db, job_id=job_id, input_tokens=1_000)

        assert builder.calibration_report(limit=2).sample_count == 2
        # 上界与下界都夹住：limit=0 不该退化成「取全部」或抛异常。
        assert builder.calibration_report(limit=0).sample_count == 1
        assert builder.calibration_report(limit=99_999).sample_count == 5
