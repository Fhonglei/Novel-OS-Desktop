"""Phase 9 检查点 B、D：26.6 的 5 个接口与路由唯一性。

TestClient 只在进程内跑 FastAPI app，不启动 sidecar，也不发真实网络请求。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from main import create_app, generate_launch_token
from services.commit_service import CommitService, GateState
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths

DRAFT = "林烬走出青岚城，黑焰印记隐隐作痛。"

#: 26.6 逐行列出的 5 个接口。
SPEC_26_6_ROUTES = {
    ("POST", "/api/chapters/{chapter_id}/prepare-commit"),
    ("POST", "/api/chapters/{chapter_id}/commit"),
    ("POST", "/api/conflicts/{conflict_id}/mark-intentional"),
    ("GET", "/api/postcommit-tasks"),
    ("POST", "/api/postcommit-tasks/{task_id}/retry"),
}


class _ApprovedGate:
    def read(self, *, job_id, thread_id):
        return GateState(True, "approved", None)


def _client(tmp_path: Path, *, approved: bool = True) -> TestClient:
    token = generate_launch_token()
    app = create_app(launch_token=token, paths=RuntimePaths.resolve(str(tmp_path)))
    client = TestClient(app)
    client.headers.update({TOKEN_HEADER: token})
    return client


def _seed(client: TestClient, *, approved: bool = True) -> tuple[str, str]:
    """建项目/卷/章并写草稿，返回 (project_id, chapter_id)。"""
    db = client.app.state.db
    project_id = client.post("/api/projects", json={"title": "提交测试"}).json()["project_id"]
    volume_id = client.post(
        f"/api/projects/{project_id}/volumes", json={"volume_number": 1, "title": "第一卷"}
    ).json()["volume_id"]
    chapter_id = client.post(
        f"/api/volumes/{volume_id}/chapters", json={"chapter_number": 1, "title": "第一章"}
    ).json()["chapter_id"]
    db.execute(
        "UPDATE chapters SET draft_content = ?, status = 'awaiting_confirm' WHERE chapter_id = ?",
        (DRAFT, chapter_id),
    )
    if approved:
        client.app.state.commit_service = CommitService(db, gate_reader=_ApprovedGate())
    return project_id, chapter_id


def _all_routes(router) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    original = getattr(router, "original_router", router)
    for route in getattr(original, "routes", []):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if path and methods:
            for method in methods - {"HEAD", "OPTIONS"}:
                found.append((method, path))
        found.extend(_all_routes(route))
    return found


class TestRouteRegistration:
    def test_all_five_spec_routes_exist(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            routes = set(_all_routes(client.app.router))
            missing = SPEC_26_6_ROUTES - routes
            assert not missing, f"规格 26.6 缺少接口：{missing}"

    def test_each_route_is_registered_exactly_once(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            routes = _all_routes(client.app.router)
            for entry in SPEC_26_6_ROUTES:
                assert routes.count(entry) == 1, f"接口重复注册：{entry}"

    def test_commit_route_does_not_shadow_chapter_routes(self, tmp_path: Path) -> None:
        """新路由不能遮蔽 Phase 7 的章节生成接口。"""
        with _client(tmp_path) as client:
            routes = set(_all_routes(client.app.router))
            assert ("POST", "/api/chapters/{chapter_id}/generate") in routes


class TestPrepareCommitEndpoint:
    def test_prepare_returns_hash_and_message(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            response = client.post(f"/api/chapters/{chapter_id}/prepare-commit")
            assert response.status_code == 200
            body = response.json()
            assert body["chapter_id"] == chapter_id
            assert len(body["draft_hash"]) == 64
            assert body["awaiting_explicit_commit"] is True
            assert body["proposals"] == []
            assert body["blocker_count"] == 0
            assert body["message"]

    def test_prepare_unknown_chapter_is_404(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            response = client.post("/api/chapters/missing/prepare-commit")
            assert response.status_code == 404
            assert "不存在" in response.json()["detail"]["message"]


class TestCommitEndpoint:
    def test_commit_succeeds_and_schedules_tasks(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": [],
                    "explicit_confirmation": True,
                },
            )
            assert response.status_code == 200
            body = response.json()
            assert body["postcommit_tasks_scheduled"] == 10
            assert body["idempotent"] is False

    def test_commit_without_explicit_confirmation_is_422(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": [],
                    "explicit_confirmation": False,
                },
            )
            assert response.status_code == 422

    def test_stale_hash_is_409(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": "0" * 64,
                    "selected_proposal_ids": [],
                    "explicit_confirmation": True,
                },
            )
            assert response.status_code == 409
            assert "草稿已变化" in response.json()["detail"]["message"]

    def test_commit_without_human_review_is_422(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client, approved=False)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": [],
                    "explicit_confirmation": True,
                },
            )
            assert response.status_code == 422
            assert "人审" in response.json()["detail"]["message"]

    def test_duplicate_proposal_ids_are_rejected(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": ["a" * 32, "a" * 32],
                    "explicit_confirmation": True,
                },
            )
            assert response.status_code == 422

    def test_unknown_proposal_is_404(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            response = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": ["f" * 32],
                    "explicit_confirmation": True,
                },
            )
            assert response.status_code == 404

    def test_second_commit_is_idempotent(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = _seed(client)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            payload = {
                "base_draft_hash": prepared["draft_hash"],
                "selected_proposal_ids": [],
                "explicit_confirmation": True,
            }
            assert client.post(f"/api/chapters/{chapter_id}/commit", json=payload).status_code == 200
            again = client.post(f"/api/chapters/{chapter_id}/commit", json=payload)
            assert again.status_code == 200
            assert again.json()["idempotent"] is True


class TestMarkIntentionalEndpoint:
    def _conflict(self, client: TestClient, project_id: str, chapter_id: str) -> str:
        from database.state_manager import new_id, utcnow_iso

        conflict_id = new_id()
        client.app.state.db.execute(
            """
            INSERT INTO fact_conflicts
                (conflict_id, project_id, chapter_id, conflict_type, severity,
                 description, resolution, created_at)
            VALUES (?, ?, ?, 'timeline_contradiction', 'blocker', ?, 'open', ?)
            """,
            (conflict_id, project_id, chapter_id, "时间线矛盾", utcnow_iso()),
        )
        return conflict_id

    def test_mark_intentional_unblocks_commit(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = _seed(client)
            conflict_id = self._conflict(client, project_id, chapter_id)
            prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
            assert prepared["blocker_count"] == 1

            blocked = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": [],
                    "explicit_confirmation": True,
                },
            )
            assert blocked.status_code == 422

            marked = client.post(
                f"/api/conflicts/{conflict_id}/mark-intentional",
                json={"reason": "这是刻意留下的矛盾，后文会解释。"},
            )
            assert marked.status_code == 200
            assert marked.json()["resolution"] == "intentional"

            ok = client.post(
                f"/api/chapters/{chapter_id}/commit",
                json={
                    "base_draft_hash": prepared["draft_hash"],
                    "selected_proposal_ids": [],
                    "explicit_confirmation": True,
                },
            )
            assert ok.status_code == 200

    def test_empty_reason_is_422(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = _seed(client)
            conflict_id = self._conflict(client, project_id, chapter_id)
            response = client.post(
                f"/api/conflicts/{conflict_id}/mark-intentional", json={"reason": ""}
            )
            assert response.status_code == 422

    def test_unknown_conflict_is_404(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            response = client.post(
                "/api/conflicts/missing/mark-intentional", json={"reason": "原因"}
            )
            assert response.status_code == 404

    def test_double_marking_is_409(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = _seed(client)
            conflict_id = self._conflict(client, project_id, chapter_id)
            body = {"reason": "有意为之。"}
            assert client.post(f"/api/conflicts/{conflict_id}/mark-intentional", json=body).status_code == 200
            again = client.post(f"/api/conflicts/{conflict_id}/mark-intentional", json=body)
            assert again.status_code == 409


class TestExplicitPostcommitEndpoints:
    """W30：前台批量触发、pending 可见与结构化审计查询。"""

    def _commit(self, client: TestClient) -> tuple[str, str]:
        project_id, chapter_id = _seed(client)
        prepared = client.post(f"/api/chapters/{chapter_id}/prepare-commit").json()
        response = client.post(
            f"/api/chapters/{chapter_id}/commit",
            json={
                "base_draft_hash": prepared["draft_hash"],
                "selected_proposal_ids": [],
                "explicit_confirmation": True,
            },
        )
        assert response.status_code == 200
        return project_id, chapter_id

    def test_list_exposes_pending_count(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = self._commit(client)
            response = client.get(
                "/api/postcommit-tasks", params={"project_id": project_id}
            )
            assert response.status_code == 200
            assert response.json()["pending_count"] == 10
            assert "仍有 10 项" in response.json()["message"]
            assert len(response.json()["items"]) == 10
            assert all(item["chapter_id"] == chapter_id for item in response.json()["items"])

    def test_run_endpoint_is_bounded_isolates_failures_and_returns_audits(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = self._commit(client)
            response = client.post(
                "/api/postcommit-tasks/run",
                json={"project_id": project_id, "limit": 10},
            )
            assert response.status_code == 200
            body = response.json()
            assert len(body["executed"]) == 10
            assert body["limit"] == 10
            # 三项失败可重试，但失败的原因各不相同：
            #
            # 第 2 项 memory_patch 现在**已注入提取器**，卡在更靠后的一步——
            # extraction_structured 槽位没绑模型。这条断言的失败点从「功能没实现」
            # 移到了「模型没配」，是往前走了一格：前者用户无从下手，后者点两下设置
            # 就能解决，所以下面断言的是槽位名而不是笼统的「未配置」。
            #
            # 第 9 项 near_term_outline 同样已接线（大纲导演），卡在
            # planning_reasoning 未绑模型。
            # 第 7 项 vector_outbox 因 embedding 槽位未绑定而失败。
            #
            # 第 1 项 summary 也已接线（摘要 Agent），同样卡在
            # extraction_structured 未绑模型。它曾经是「成功」——那时写进
            # chapters.summary 的是**正文前 500 字**，而那个字段会被
            # ContextBuilder 第 9b 档当成「第 N 章摘要」喂给后续章节。
            # 现在未绑模型时失败：缺失会被记成 no_data（用户看得见有个洞），
            # 而节选会被当成有内容注入，那个洞就此不可见。
            #
            # 四项失败的原因现在是同一类：**都只缺一个槽位的模型绑定**，没有一项
            # 是「后端还没做」。这条断言组的意义就在这里——它挡住「某一项悄悄退回
            # 未接线状态」，那种退化在 UI 上和「没配模型」长得一模一样。
            #
            # vector_outbox 这一项曾经也是「成功」——那时 PostcommitService 用的是
            # InMemoryVectorIndex，它接受任何写入。现在注入的是真实的落盘索引 +
            # 用户绑定的 embedding 模型，未绑定时必须失败：标成完成而向量并不存在，
            # 之后绑了模型也不会补回来，那是真正难查的失忆。
            assert body["pending_remaining"] == 4
            by_type = {item["task_type"]: item for item in body["executed"]}
            assert by_type["summary"]["status"] == "failed"
            assert by_type["memory_patch"]["status"] == "failed"
            assert by_type["near_term_outline"]["status"] == "failed"
            #: 三项的失败必须停在「槽位没绑模型」这一步。停在更早的
            #: 「未注入执行器」说明接线掉了，而两者在界面上无法区分。
            assert "extraction_structured" in (by_type["summary"]["error"] or "")
            assert "extraction_structured" in (by_type["memory_patch"]["error"] or "")
            assert "planning_reasoning" in (
                by_type["near_term_outline"]["error"] or ""
            )
            #: 确定性那几项不需要模型，必须照跑——失败隔离的证据。
            assert by_type["health_report"]["status"] == "completed"
            assert by_type["pacing_data"]["status"] == "completed"
            # 未绑定 embedding：失败且原因可读，不是静默跳过。
            assert by_type["vector_outbox"]["status"] == "failed"
            assert "未绑定" in (by_type["vector_outbox"]["error"] or "")
            assert all(item["audit_id"] for item in body["executed"])

            audits = client.get(
                "/api/postcommit-tasks/audits",
                params={"chapter_id": chapter_id},
            )
            assert audits.status_code == 200
            audit_items = audits.json()["items"]
            assert len(audit_items) == 10
            #: 成功侧取 pacing_data：它是确定性项，不依赖任何槽位，所以
            #: 「成功的审计带 written」这条契约不会被模型配置状态带走。
            #: （原先取的是 summary，但那一项现在需要摘要 Agent。）
            done = next(item for item in audit_items if item["task_type"] == "pacing_data")
            failed = next(item for item in audit_items if item["task_type"] == "memory_patch")
            assert done["outcome"] == "success"
            assert done["written"]["chapter_metrics"]["chapter_id"] == chapter_id
            assert failed["outcome"] == "failed"
            #: 错误里要点出是哪个槽位没绑，用户才知道去设置里绑哪一个。
            assert "extraction_structured" in failed["error_message"]
            assert "模型设置" in failed["error_message"]

    def test_run_endpoint_rejects_unbounded_limit(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            response = client.post("/api/postcommit-tasks/run", json={"limit": 51})
            assert response.status_code == 422

    def test_list_returns_ten_tasks(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, chapter_id = self._commit(client)
            response = client.get("/api/postcommit-tasks", params={"chapter_id": chapter_id})
            assert response.status_code == 200
            items = response.json()["items"]
            assert len(items) == 10
            assert all(item["status"] == "pending" for item in items)
            assert all(item["project_id"] == project_id for item in items)
            assert all(item["attempt_count"] == 0 for item in items)

    def test_list_filters_by_status_and_project(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            project_id, _chapter = self._commit(client)
            assert len(client.get(
                "/api/postcommit-tasks", params={"project_id": project_id, "status": "pending"}
            ).json()["items"]) == 10
            assert client.get(
                "/api/postcommit-tasks", params={"status": "completed"}
            ).json()["items"] == []

    def test_empty_list_has_explicit_message(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            body = client.get("/api/postcommit-tasks").json()
            assert body["items"] == []
            assert body["message"] and "入队" in body["message"]

    def test_invalid_status_filter_is_422(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            response = client.get("/api/postcommit-tasks", params={"status": "retrying"})
            assert response.status_code == 422

    def test_retry_failed_task(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = self._commit(client)
            from services.postcommit_service import PostcommitService

            PostcommitService(client.app.state.db).run_once()
            failed = [
                item
                for item in client.get(
                    "/api/postcommit-tasks", params={"chapter_id": chapter_id, "status": "failed"}
                ).json()["items"]
            ]
            assert failed, "预期 memory_patch 因未配置提取器而失败"

            response = client.post(f"/api/postcommit-tasks/{failed[0]['task_id']}/retry")
            assert response.status_code == 200
            assert response.json()["task"]["status"] == "pending"
            assert "重新排入队列" in response.json()["message"]

    def test_retry_completed_task_is_409(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            _project, chapter_id = self._commit(client)
            from services.postcommit_service import PostcommitService

            PostcommitService(client.app.state.db).run_once()
            completed = client.get(
                "/api/postcommit-tasks", params={"chapter_id": chapter_id, "status": "completed"}
            ).json()["items"]
            assert completed

            response = client.post(f"/api/postcommit-tasks/{completed[0]['task_id']}/retry")
            assert response.status_code == 409
            assert "已经执行成功" in response.json()["detail"]["message"]

    def test_retry_unknown_task_is_404(self, tmp_path: Path) -> None:
        with _client(tmp_path) as client:
            response = client.post("/api/postcommit-tasks/missing/retry")
            assert response.status_code == 404
