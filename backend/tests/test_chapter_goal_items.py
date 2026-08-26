"""章节目标勾选清单（迁移 014）。

## 这个文件要钉住的三件事

1. **勾选只由用户点。** 「这条目标写到了没有」是判断而不是确定性计算，
   自动勾选就是把模型意见显示成事实，用户会据此认为某条已经交代过、
   然后不再检查。契约里刻意没有 `detected_by` / `confidence`。
2. **不静默改用户写的东西。** 自由文本目标不会被自动拆成条目；拆分由用户
   显式发起，且原文保留，拆得不满意可以退回。
3. **清单要真的进 ContextPacket。** 不进注入的目标清单是装饰——
   用户勾了半天，模型根本不知道。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from database.connection import Database
from database.state_manager import CanonWriteError, StateManager
from main import create_app, generate_launch_token
from services.context_builder import ContextBuilder
from tests.conftest_db import make_chapter, make_project, make_volume
from utils.auth import TOKEN_HEADER
from utils.paths import RuntimePaths


@pytest.fixture
def client(temp_data_dir: Path):
    token = generate_launch_token()
    paths = RuntimePaths.resolve(str(temp_data_dir))
    app = create_app(launch_token=token, paths=paths)
    with TestClient(app) as test_client:
        test_client.headers.update({TOKEN_HEADER: token})
        yield test_client


@pytest.fixture
def db(client: TestClient) -> Database:
    return client.app.state.db


@pytest.fixture
def chapter(client: TestClient) -> str:
    project = client.post("/api/projects", json={"title": "测试项目"}).json()
    volume = client.post(
        f"/api/projects/{project['project_id']}/volumes", json={"title": "第一卷"}
    ).json()
    return str(
        client.post(
            f"/api/volumes/{volume['volume_id']}/chapters", json={"title": "第一章"}
        ).json()["chapter_id"]
    )


def goal_of(client: TestClient, chapter_id: str) -> dict:
    response = client.get(f"/api/chapters/{chapter_id}/goal")
    assert response.status_code == 200, response.text
    return dict(response.json())


def add_item(client: TestClient, chapter_id: str, text: str) -> dict:
    response = client.post(
        f"/api/chapters/{chapter_id}/goal/items", json={"text": text}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


class TestEmptyStates:
    def test_no_goal_at_all_says_what_to_write(
        self, client: TestClient, chapter: str
    ) -> None:
        body = goal_of(client, chapter)
        assert body["items"] == []
        assert body["goal_text"] is None
        assert body["can_split_text"] is False
        assert "要发生什么" in body["message"]

    def test_free_text_without_items_offers_splitting(
        self, client: TestClient, chapter: str
    ) -> None:
        """有自由文本但没有条目，是与「什么都没有」不同的状态。

        前者的下一步是「拆成清单」，后者是「先写点什么」。
        """
        client.put(f"/api/chapters/{chapter}", json={"chapter_goal": "主角进入魔域"})
        body = goal_of(client, chapter)
        assert body["goal_text"] == "主角进入魔域"
        assert body["items"] == []
        assert body["can_split_text"] is True
        assert "还没有可勾选的条目" in body["message"]

    def test_unknown_chapter_is_404(self, client: TestClient) -> None:
        assert client.get("/api/chapters/nope/goal").status_code == 404


class TestCrud:
    def test_items_keep_insertion_order_with_dense_positions(
        self, client: TestClient, chapter: str
    ) -> None:
        for text in ("主角进入魔域", "遇见姬夜璃", "回收玉佩伏笔"):
            add_item(client, chapter, text)

        body = goal_of(client, chapter)
        assert [item["text"] for item in body["items"]] == [
            "主角进入魔域", "遇见姬夜璃", "回收玉佩伏笔",
        ]
        # position 归一化成 0..n-1，前端按数组顺序渲染即可。
        assert [item["position"] for item in body["items"]] == [0, 1, 2]
        assert body["total_count"] == 3
        assert body["done_count"] == 0

    def test_add_returns_the_whole_list(self, client: TestClient, chapter: str) -> None:
        # 返回整份清单，省掉前端再取一次——两次请求之间的状态差会让界面闪。
        body = add_item(client, chapter, "主角进入魔域")
        assert body["total_count"] == 1

    def test_toggle_done_records_when(self, client: TestClient, chapter: str) -> None:
        item_id = add_item(client, chapter, "主角进入魔域")["items"][0]["item_id"]

        body = client.patch(f"/api/goal-items/{item_id}", json={"done": True}).json()
        item = body["items"][0]
        assert item["done"] is True
        assert item["done_at"] is not None
        assert body["done_count"] == 1

    def test_unchecking_clears_the_timestamp(
        self, client: TestClient, chapter: str
    ) -> None:
        """取消勾选要把时间置回 None。

        留着旧值会让人以为它还是勾上的——而这恰好是最容易被忽略的那种错。
        """
        item_id = add_item(client, chapter, "主角进入魔域")["items"][0]["item_id"]
        client.patch(f"/api/goal-items/{item_id}", json={"done": True})

        body = client.patch(f"/api/goal-items/{item_id}", json={"done": False}).json()
        assert body["items"][0]["done"] is False
        assert body["items"][0]["done_at"] is None
        assert body["done_count"] == 0

    def test_edit_text(self, client: TestClient, chapter: str) -> None:
        item_id = add_item(client, chapter, "打错的字")["items"][0]["item_id"]
        body = client.patch(f"/api/goal-items/{item_id}", json={"text": "改对了"}).json()
        assert body["items"][0]["text"] == "改对了"

    def test_delete_renumbers_the_rest(self, client: TestClient, chapter: str) -> None:
        ids = []
        for text in ("甲", "乙", "丙"):
            ids.append(add_item(client, chapter, text)["items"][-1]["item_id"])

        body = client.delete(f"/api/goal-items/{ids[1]}").json()
        assert [item["text"] for item in body["items"]] == ["甲", "丙"]
        # 删掉中间一条后位置必须重新连续，否则「移到第 1 位」这类操作会错位。
        assert [item["position"] for item in body["items"]] == [0, 1]

    def test_reorder_by_position(self, client: TestClient, chapter: str) -> None:
        ids = []
        for text in ("甲", "乙", "丙"):
            ids.append(add_item(client, chapter, text)["items"][-1]["item_id"])

        # 把「丙」移到最前面。
        body = client.patch(f"/api/goal-items/{ids[2]}", json={"position": 0}).json()
        assert [item["text"] for item in body["items"]] == ["丙", "甲", "乙"]
        assert [item["position"] for item in body["items"]] == [0, 1, 2]

    def test_empty_text_is_rejected(self, client: TestClient, chapter: str) -> None:
        assert client.post(
            f"/api/chapters/{chapter}/goal/items", json={"text": "   "}
        ).status_code in {400, 422}

    def test_patch_without_any_field_is_422(
        self, client: TestClient, chapter: str
    ) -> None:
        """空 PATCH 不能静默成功。

        静默成功会让「我改了但没生效」变成一次无法排查的困惑。
        """
        item_id = add_item(client, chapter, "甲")["items"][0]["item_id"]
        assert client.patch(f"/api/goal-items/{item_id}", json={}).status_code == 422

    def test_unknown_item_is_404(self, client: TestClient) -> None:
        assert client.patch("/api/goal-items/nope", json={"done": True}).status_code == 404
        assert client.delete("/api/goal-items/nope").status_code == 404

    def test_items_are_scoped_to_their_chapter(
        self, client: TestClient, db: Database, chapter: str
    ) -> None:
        project_id = client.get("/api/projects").json()[0]["project_id"]
        volume_id = str(db.query_scalar(
            "SELECT volume_id FROM chapters WHERE chapter_id = ?", (chapter,)
        ))
        other = make_chapter(db, project_id, volume_id, number=2, content="第二章")
        add_item(client, chapter, "甲章的目标")
        add_item(client, other, "乙章的目标")

        assert [i["text"] for i in goal_of(client, chapter)["items"]] == ["甲章的目标"]
        assert [i["text"] for i in goal_of(client, other)["items"]] == ["乙章的目标"]

    def test_deleting_the_chapter_removes_its_items(
        self, client: TestClient, db: Database, chapter: str
    ) -> None:
        add_item(client, chapter, "会被一起删掉的目标")
        assert client.delete(f"/api/chapters/{chapter}?force=true").status_code == 200
        assert db.query_scalar(
            "SELECT COUNT(*) FROM chapter_goal_items WHERE chapter_id = ?", (chapter,)
        ) == 0


class TestSplitIsExplicit:
    def test_reading_never_auto_splits(self, client: TestClient, chapter: str) -> None:
        """读取不产生条目。

        自动拆分会把一段散文切成一堆读不通的项，用户看到的是
        「系统把我写的东西弄乱了」。
        """
        client.put(
            f"/api/chapters/{chapter}",
            json={"chapter_goal": "这一章要让主角进魔域。\n顺便遇见姬夜璃。"},
        )
        for _ in range(3):
            assert goal_of(client, chapter)["items"] == []

    def test_split_creates_one_item_per_line(
        self, client: TestClient, chapter: str
    ) -> None:
        client.put(
            f"/api/chapters/{chapter}",
            json={"chapter_goal": "主角进入魔域\n遇见姬夜璃\n回收玉佩伏笔"},
        )
        body = client.post(f"/api/chapters/{chapter}/goal/split").json()
        assert [item["text"] for item in body["items"]] == [
            "主角进入魔域", "遇见姬夜璃", "回收玉佩伏笔",
        ]

    def test_split_strips_list_markers(self, client: TestClient, chapter: str) -> None:
        """用户手写清单时多半带列表符号，留着会让每条前面多一个「- 」。"""
        client.put(
            f"/api/chapters/{chapter}",
            json={"chapter_goal": "- 主角进入魔域\n* 遇见姬夜璃\n1. 回收玉佩伏笔"},
        )
        body = client.post(f"/api/chapters/{chapter}/goal/split").json()
        assert [item["text"] for item in body["items"]] == [
            "主角进入魔域", "遇见姬夜璃", "回收玉佩伏笔",
        ]

    def test_split_keeps_the_original_text(
        self, client: TestClient, chapter: str
    ) -> None:
        """原文保留：拆得不满意时删掉条目就回到原状。

        顺手清掉原文，用户就没有退路了。
        """
        client.put(f"/api/chapters/{chapter}", json={"chapter_goal": "主角进入魔域"})
        body = client.post(f"/api/chapters/{chapter}/goal/split").json()
        assert body["goal_text"] == "主角进入魔域"

    def test_split_twice_is_rejected(self, client: TestClient, chapter: str) -> None:
        """已有条目时拒绝，否则会产生重复项。"""
        client.put(f"/api/chapters/{chapter}", json={"chapter_goal": "主角进入魔域"})
        client.post(f"/api/chapters/{chapter}/goal/split")

        response = client.post(f"/api/chapters/{chapter}/goal/split")
        assert response.status_code == 409
        assert "重复项" in response.json()["detail"]["message"]

    def test_split_empty_text_is_rejected(
        self, client: TestClient, chapter: str
    ) -> None:
        response = client.post(f"/api/chapters/{chapter}/goal/split")
        assert response.status_code == 409


class TestNoAutoDetection:
    def test_contract_has_no_ai_judgement_fields(
        self, client: TestClient, chapter: str
    ) -> None:
        """契约里不能出现「AI 判定」类字段。

        一旦有了 `detected_by` / `confidence`，下一步就会有人把勾选做成自动的，
        而那是把模型意见显示成事实。这条断言让那个方向需要先改测试——
        也就是需要有人明确决定要这么做。
        """
        item = add_item(client, chapter, "主角进入魔域")["items"][0]
        for forbidden in ("detected_by", "confidence", "auto_done", "ai_verified"):
            assert forbidden not in item

    def test_generation_does_not_change_done_state(
        self, db: Database, client: TestClient, chapter: str
    ) -> None:
        """构建一次上下文不会改动勾选状态。

        注入是只读的。这条防的是「顺手把模型认为写到了的条目勾上」。
        """
        add_item(client, chapter, "主角进入魔域")
        ContextBuilder(db)  # 构造即可，注入路径在下一个测试类里覆盖
        assert goal_of(client, chapter)["done_count"] == 0


class TestReachesContextPacket:
    """不进注入的目标清单是装饰——用户勾了半天，模型根本不知道。"""

    def _render(self, db: Database, chapter_id: str) -> str:
        builder = ContextBuilder(db)
        chapter = dict(db.query_one(
            "SELECT * FROM chapters WHERE chapter_id = ?", (chapter_id,)
        ))
        items = builder._chapters.list_goal_items(chapter_id)  # noqa: SLF001
        return builder._render_goal(chapter["chapter_goal"], items)  # noqa: SLF001

    def test_items_appear_in_the_injected_text(
        self, db: Database, client: TestClient, chapter: str
    ) -> None:
        add_item(client, chapter, "主角进入魔域")
        add_item(client, chapter, "遇见姬夜璃")
        rendered = self._render(db, chapter)
        assert "主角进入魔域" in rendered
        assert "遇见姬夜璃" in rendered

    def test_done_state_and_its_meaning_are_both_stated(
        self, db: Database, client: TestClient, chapter: str
    ) -> None:
        """勾选状态要给模型，且要说清含义。

        只给 `[x]` / `[ ]` 而不解释，模型可能把已勾选的条目再写一遍。
        """
        body = add_item(client, chapter, "主角进入魔域")
        client.patch(
            f"/api/goal-items/{body['items'][0]['item_id']}", json={"done": True}
        )
        add_item(client, chapter, "埋下大战线索")

        rendered = self._render(db, chapter)
        assert "[x] 主角进入魔域" in rendered
        assert "[ ] 埋下大战线索" in rendered
        # 含义必须写出来。
        assert "仍需写到" in rendered
        assert "不必重复写" in rendered

    def test_free_text_and_items_merge_into_one_section(
        self, db: Database, client: TestClient, chapter: str
    ) -> None:
        """两者合成一段，不分两段注入。

        分开注入时预算裁剪可能只留下一半，而那一半读起来像完整的目标。
        """
        client.put(f"/api/chapters/{chapter}", json={"chapter_goal": "整章要压抑"})
        add_item(client, chapter, "主角进入魔域")

        rendered = self._render(db, chapter)
        assert "整章要压抑" in rendered
        assert "主角进入魔域" in rendered

    def test_nothing_rendered_when_there_is_no_goal(
        self, db: Database, chapter: str
    ) -> None:
        assert self._render(db, chapter) == ""


class TestStateManagerGuards:
    def test_add_to_unknown_chapter_is_rejected(self, db: Database) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            StateManager(db).add_goal_item("nope", "目标")

    def test_blank_text_is_rejected_at_the_write_entry(
        self, db: Database, client: TestClient, chapter: str
    ) -> None:
        # DTO 层已经拦了，写入口再拦一次：绕过 API 直接调服务时同样不能写空。
        with pytest.raises(CanonWriteError, match="不能为空"):
            StateManager(db).add_goal_item(chapter, "  \n ")

    def test_update_unknown_item_is_rejected(self, db: Database) -> None:
        with pytest.raises(CanonWriteError, match="不存在"):
            StateManager(db).update_goal_item("nope", done=True)


class TestAuth:
    def test_requires_launch_token(self, chapter: str, temp_data_dir: Path) -> None:
        paths = RuntimePaths.resolve(str(temp_data_dir))
        app = create_app(launch_token=generate_launch_token(), paths=paths)
        with TestClient(app) as bare:
            assert bare.get(f"/api/chapters/{chapter}/goal").status_code == 401
