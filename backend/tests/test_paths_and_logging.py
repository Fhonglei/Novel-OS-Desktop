"""运行数据路径与日志脱敏测试。

规格依据：第 19.3 节（日志不记录完整 Key、不记录完整正文）、
第 25.2 节规则 6（运行数据不得写入 %APPDATA% 等位置）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from utils.logging_setup import (
    content_digest,
    describe_content,
    mask_api_key,
    setup_logging,
)
from utils.paths import DEFAULT_DATA_DIR, RuntimePaths


class TestRuntimePaths:
    def test_explicit_dir_wins(self, tmp_path: Path) -> None:
        paths = RuntimePaths.resolve(str(tmp_path / "explicit"))
        assert paths.data_dir == (tmp_path / "explicit").resolve()

    def test_env_var_used_when_no_explicit(self, tmp_path: Path, monkeypatch) -> None:
        target = tmp_path / "from-env"
        monkeypatch.setenv("NOVEL_OS_DATA_DIR", str(target))
        paths = RuntimePaths.resolve(None)
        assert paths.data_dir == target.resolve()

    def test_default_matches_spec(self, monkeypatch) -> None:
        """环境变量缺失时的兜底值必须是规格 25.2 规定的 RUNTIME_ROOT。"""
        monkeypatch.delenv("NOVEL_OS_DATA_DIR", raising=False)
        assert DEFAULT_DATA_DIR == Path(r"D:\Novel-OS-Desktop-Data")

    def test_subdirs_created(self, tmp_path: Path) -> None:
        paths = RuntimePaths.resolve(str(tmp_path / "data"))
        for directory in (
            paths.indexes_dir,
            paths.logs_dir,
            paths.backups_dir,
            paths.exports_dir,
            paths.secrets_dir,
        ):
            assert directory.is_dir(), f"{directory} 应被自动创建"

    def test_db_path_is_single_source_of_truth(self, tmp_path: Path) -> None:
        """规格最高原则 14：SQLite 是唯一事实源，文件名固定 novel_os.db。"""
        paths = RuntimePaths.resolve(str(tmp_path / "data"))
        assert paths.db_path.name == "novel_os.db"
        assert paths.db_path.parent == paths.data_dir

    def test_never_resolves_into_appdata(self, monkeypatch) -> None:
        """规格 25.2 规则 6：运行数据不得落在 %APPDATA% / %LOCALAPPDATA%。

        这里验证的是默认值本身不在那些位置。用户显式传参是另一回事，
        由 dev-env.ps1 与 Tauri 侧保证传的是 D 盘路径。
        """
        monkeypatch.delenv("NOVEL_OS_DATA_DIR", raising=False)
        default = str(DEFAULT_DATA_DIR).lower()
        for env_name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            bad = os.environ.get(env_name)
            if bad:
                assert not default.startswith(bad.lower())


class TestMaskApiKey:
    """规格 19.3：日志只记录 Key 尾 4 位。"""

    def test_keeps_only_last_four(self) -> None:
        masked = mask_api_key("sk-abcdefghijklmnop7890")
        assert masked.endswith("7890")
        assert "abcdefghij" not in masked

    def test_length_preserved_for_alignment(self) -> None:
        key = "sk-abcdefghijklmnop7890"
        assert len(mask_api_key(key)) == len(key)

    def test_none_and_empty(self) -> None:
        assert mask_api_key(None) == "<未配置>"
        assert mask_api_key("") == "<未配置>"

    def test_short_key_fully_masked(self) -> None:
        """过短的串不是有效 Key，整体遮掉。"""
        assert mask_api_key("ab") == "**"

    def test_no_plaintext_key_leaks(self) -> None:
        key = "sk-ant-api03-VERYSECRETVALUE-1234"
        masked = mask_api_key(key)
        assert "VERYSECRET" not in masked
        assert key not in masked


class TestContentDigest:
    """规格 19.3：不记录完整正文，只记录 hash 与长度。"""

    def test_digest_is_stable(self) -> None:
        text = "林烬睁开眼，左眼的黑焰印记正在发烫。"
        assert content_digest(text) == content_digest(text)

    def test_digest_differs_for_different_text(self) -> None:
        assert content_digest("甲") != content_digest("乙")

    def test_digest_does_not_contain_original(self) -> None:
        text = "这是不该出现在日志里的正文内容"
        digest = content_digest(text)
        assert text not in digest
        assert digest.startswith("sha256:")

    def test_describe_reports_length_without_content(self) -> None:
        text = "十个字的正文内容啊"
        described = describe_content(text)
        assert f"len={len(text)}" in described
        assert text not in described


class TestLoggingSetup:
    def test_creates_rotating_log_file(self, tmp_path: Path) -> None:
        import logging

        logs_dir = tmp_path / "logs"
        setup_logging(logs_dir)
        logging.getLogger("novel_os.test").info("测试日志一行")
        for handler in logging.getLogger().handlers:
            handler.flush()
        assert (logs_dir / "sidecar.log").exists()

    def test_stdout_not_used_as_log_sink(self, tmp_path: Path) -> None:
        """stdout 被 Tauri 握手协议占用，日志绝不能写进去。

        写进 stdout 会污染那一行 JSON，Tauri 解析握手就会失败。
        """
        import logging
        import sys

        setup_logging(tmp_path / "logs")
        stream_targets = [
            getattr(h, "stream", None) for h in logging.getLogger().handlers
        ]
        assert sys.stdout not in stream_targets
