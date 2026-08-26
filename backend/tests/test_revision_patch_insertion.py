"""插入形态的 RevisionPatch（续写用）。

## 为什么要放宽这个 schema

`RevisionPatch` 原先只装得下「替换」：`original_text` 是 `min_length=1`、
`end_offset` 是 `ge=1`、`validate_span` 直接拒零宽区间。而续写是在光标处
**插入**新文，原文为空、start == end。

放宽之后有两个新风险，各由一条断言守住：

1. **整章插入伪装成定点编辑。** 一个 `start=0/end=0` 配三千字
   `replacement_text` 的补丁，形式上是「一处定点插入」，实质是整章生成。
   原来的 `min_length=1` 顺带挡住了它，放宽后必须显式给插入设上限。

2. **插入没有锚点。** 替换类补丁靠 `original_text` 校验位置还对不对
   （`current[start:end] == original_text`）；插入的原文是空串，而
   `"" == ""` 恒真——这个校验对插入是**空转的**，失效的补丁会照旧应用，
   落在错误的位置上。所以插入必须改用整篇 `base_draft_hash` 校验。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from database.connection import Database
from schemas.writing import INSERTION_MAX_CHARS, RevisionPatch
from services.revision_patch_service import (
    RevisionPatchConflictError,
    RevisionPatchService,
)
from tests.conftest_db import make_test_db


def payload(**overrides):
    base = {
        "patch_id": "p1",
        "target_finding_id": "f1",
        "original_text": "",
        "replacement_text": "他推开门，风雪灌了进来。",
        "start_offset": 2,
        "end_offset": 2,
        "reason": "从光标处续写",
        "base_draft_hash": "0" * 64,
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    base.update(overrides)
    return base


class TestInsertionShape:
    def test_zero_width_span_is_accepted(self) -> None:
        patch = RevisionPatch.model_validate(payload())
        assert patch.is_insertion is True
        assert patch.start_offset == patch.end_offset

    def test_replacement_still_accepted(self) -> None:
        """放宽不能把替换弄坏——那是原有的唯一形态。"""
        patch = RevisionPatch.model_validate(
            payload(original_text="旧句", start_offset=1, end_offset=3)
        )
        assert patch.is_insertion is False

    def test_offset_mismatch_still_rejected(self) -> None:
        """区间长度必须等于 original_text 长度，这条对替换仍然生效。"""
        with pytest.raises(Exception):
            RevisionPatch.model_validate(
                payload(original_text="旧句", start_offset=1, end_offset=2)
            )

    def test_reversed_span_still_rejected(self) -> None:
        with pytest.raises(Exception):
            RevisionPatch.model_validate(payload(start_offset=5, end_offset=3))

    def test_insertion_with_empty_replacement_is_rejected(self) -> None:
        """空插空是一个什么都不做的补丁，让用户去确认它没有意义。"""
        with pytest.raises(Exception):
            RevisionPatch.model_validate(payload(replacement_text=""))

    def test_oversized_insertion_is_rejected(self) -> None:
        """这一条是放宽 schema 时新增的唯一约束，见文件头第 1 点。"""
        with pytest.raises(Exception):
            RevisionPatch.model_validate(
                payload(replacement_text="字" * (INSERTION_MAX_CHARS + 1))
            )

    def test_insertion_at_cap_is_accepted(self) -> None:
        """上限本身要能用，否则边界值成了不可达的死区。"""
        patch = RevisionPatch.model_validate(
            payload(replacement_text="字" * INSERTION_MAX_CHARS)
        )
        assert len(patch.replacement_text) == INSERTION_MAX_CHARS

    def test_cap_does_not_apply_to_replacement(self) -> None:
        """替换类补丁的长度由 original_text 锚定，不受插入上限约束。

        一个替换掉三千字、写回三千字的补丁仍然是定点编辑——它换掉的是
        自己声明的那一段，不会凭空长出一整章。
        """
        long_text = "旧" * (INSERTION_MAX_CHARS + 100)
        patch = RevisionPatch.model_validate(
            payload(
                original_text=long_text,
                replacement_text="新" * (INSERTION_MAX_CHARS + 100),
                start_offset=0,
                end_offset=len(long_text),
            )
        )
        assert patch.is_insertion is False


class TestInsertionPersistence:
    @pytest.fixture
    def db(self, tmp_path: Path):
        database = make_test_db(tmp_path)
        yield database
        database.close()

    @staticmethod
    def _chapter(db: Database) -> str:
        db.execute(
            "INSERT INTO projects (project_id, title, created_at, updated_at) "
            "VALUES ('p1', '项目甲', '2026-01-01', '2026-01-01')"
        )
        db.execute(
            "INSERT INTO volumes (volume_id, project_id, volume_number, title, "
            "created_at, updated_at) VALUES ('v1', 'p1', 1, '第一卷', "
            "'2026-01-01', '2026-01-01')"
        )
        db.execute(
            "INSERT INTO chapters (chapter_id, volume_id, project_id, chapter_number, "
            "title, draft_content, status, created_at, updated_at) "
            "VALUES ('c1', 'v1', 'p1', 1, '第一章', '前后', 'drafting', "
            "'2026-01-01', '2026-01-01')"
        )
        return "c1"

    def test_confirm_inserts_without_replacing(self, db: Database) -> None:
        chapter = self._chapter(db)
        service = RevisionPatchService(db)
        patch = service.create(
            chapter_id=chapter,
            target_finding_id="f1",
            original_text="",
            replacement_text="中",
            start_offset=1,
            end_offset=1,
            reason="从光标处续写",
            base_draft_hash=service.draft_hash("前后"),
        )
        # confirm 的第二个返回值是新草稿的哈希，不是正文——正文要从库里读回来。
        applied, new_hash = service.confirm(patch.patch_id)
        text = db.query_scalar(
            "SELECT draft_content FROM chapters WHERE chapter_id = ?", (chapter,)
        )
        # 插入不吃掉任何原有字符。
        assert text == "前中后"
        assert new_hash == service.draft_hash("前中后")
        assert applied.is_insertion is True

    def test_stale_insertion_is_refused(self, db: Database) -> None:
        """正文改过之后插入位置就不可信了，见文件头第 2 点。

        这条是插入形态唯一真正危险的地方：`original_text` 是空串，
        位置校验空转，不额外查整篇哈希的话补丁会落在错误的字上，
        而且不会报任何错。
        """
        chapter = self._chapter(db)
        service = RevisionPatchService(db)
        patch = service.create(
            chapter_id=chapter,
            target_finding_id="f1",
            original_text="",
            replacement_text="中",
            start_offset=1,
            end_offset=1,
            reason="从光标处续写",
            base_draft_hash=service.draft_hash("前后"),
        )
        # 用户在别处又打了字。
        db.execute(
            "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
            ("改过的前后", chapter),
        )
        with pytest.raises(RevisionPatchConflictError) as caught:
            service.confirm(patch.patch_id)
        # 拦住它的是 `_validate_against_text` 的第一句——整篇 base_draft_hash
        # 比对。那一句对所有补丁都跑，所以插入形态**不需要**额外的位置校验：
        # 正文任何地方改过，哈希就变了，补丁直接过期。
        #
        # 这条断言的价值在于把这件事钉住：如果将来有人为了「减少误判」把哈希
        # 校验改成只在替换类补丁上跑，插入就会退回到那个空转的 `"" == ""`
        # 校验上，落在错误的位置且不报错。
        assert "补丁已过期" in str(caught.value)

    def test_staled_patch_stays_readable(self, db: Database) -> None:
        """作废之后这一章的补丁列表还要读得出来（回归锁）。

        缺陷原状：`_mark_stale` 把 `user_decision` 改成 'rejected' 但不写原因
        （它表达的是「补丁过期」，不是「用户拒绝」），而 `_from_row` 用
        `setdefault` 补原因——入库的 edits JSON 带着 `reject_reason: null`
        这个键，setdefault 认为已有值，不填。于是读回来 status=REJECTED 而
        reject_reason=None，撞上「拒绝状态必须提供 reject_reason」直接抛
        ValidationError。

        `list_for_chapter` 是逐行映射的，所以**一条过期补丁会让整章的补丁列表
        读不出来**：修订记录面板整块打不开，正文标红全部消失，而且界面上
        看不出原因。触发路径很日常——正文改过之后才去点确认。
        """
        chapter = self._chapter(db)
        service = RevisionPatchService(db)
        patch = service.create(
            chapter_id=chapter,
            target_finding_id="f1",
            original_text="",
            replacement_text="中",
            start_offset=1,
            end_offset=1,
            reason="从光标处续写",
            base_draft_hash=service.draft_hash("前后"),
        )
        db.execute(
            "UPDATE chapters SET draft_content = ? WHERE chapter_id = ?",
            ("改过的前后", chapter),
        )
        with pytest.raises(RevisionPatchConflictError):
            service.confirm(patch.patch_id)

        # 关键：作废之后仍然读得出来，且说清了为什么作废。
        listed = service.list_for_chapter(chapter)
        assert len(listed) == 1
        assert listed[0].reject_reason is not None
        assert "位置已失效" in listed[0].reject_reason
        # 不能说成「用户拒绝了」——用户没拒绝，是位置对不上了。
        assert "用户拒绝" not in listed[0].reject_reason
