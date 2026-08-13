"""DPAPI 密钥存储测试。

规格依据：第 3 章（API Key 存入 DPAPI；UI 只显示是否已配置）、
第 19.1 节（生产环境密钥 DPAPI 加密后落盘）、第 19.3 节（日志只记尾 4 位）、
第 25.1 节（自用放宽：允许 DPAPI 加密的本地文件）、
第 25.2 节规则 6（密文不得写入 %APPDATA%）。

走真实 Windows DPAPI，不 mock —— 加密解密是这个模块的全部价值，
mock 掉就什么都没测到。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from services.secret_store import (
    SecretStore,
    SecretStoreError,
    dpapi_protect,
    dpapi_unprotect,
    key_fingerprint,
    key_last4,
    mask_key,
)

FAKE_KEY = "test-key-not-real-abcdefghijklmnop9876"


@pytest.fixture
def store(tmp_path: Path) -> SecretStore:
    """密钥目录用 tmp_path。

    pytest.ini 的 --basetemp 把它钉在 D 盘，
    因此不会触发 SecretStore 的 C 盘守卫。
    """
    return SecretStore(tmp_path / "secrets")


# ============================================================================
# DPAPI 原语
# ============================================================================


class TestDpapiPrimitives:
    def test_roundtrip(self) -> None:
        plaintext = b"secret bytes"
        assert dpapi_unprotect(dpapi_protect(plaintext)) == plaintext

    def test_ciphertext_differs_from_plaintext(self) -> None:
        plaintext = b"secret bytes"
        assert dpapi_protect(plaintext) != plaintext

    def test_ciphertext_is_nondeterministic(self) -> None:
        """同一明文两次加密应得到不同密文（DPAPI 内部带随机盐）。"""
        plaintext = b"secret bytes"
        assert dpapi_protect(plaintext) != dpapi_protect(plaintext)

    def test_tampered_ciphertext_rejected(self) -> None:
        ciphertext = dpapi_protect(b"secret bytes")
        tampered = ciphertext[:-5] + b"XXXXX"

        with pytest.raises(SecretStoreError) as exc:
            dpapi_unprotect(tampered)
        # 面向用户的错误信息必须是中文，并给出可行动作（规格 23.1）
        assert "重新填写" in str(exc.value)

    def test_chinese_key_roundtrip(self) -> None:
        """Key 理论上可能含非 ASCII，编码路径要正确。"""
        plaintext = "密钥含中文测试".encode("utf-8")
        assert dpapi_unprotect(dpapi_protect(plaintext)) == plaintext


# ============================================================================
# 存取
# ============================================================================


class TestStoreAndLoad:
    def test_roundtrip(self, store: SecretStore) -> None:
        info = store.store_key(FAKE_KEY)
        assert store.load_key(info.api_key_ref) == FAKE_KEY

    def test_returns_last4_and_fingerprint(self, store: SecretStore) -> None:
        info = store.store_key(FAKE_KEY)

        assert info.api_key_last4 == "9876"
        assert len(info.fingerprint) == 16
        # 返回值全部可安全写库与日志——不含明文
        assert FAKE_KEY not in info.api_key_ref
        assert FAKE_KEY not in info.fingerprint

    def test_ciphertext_file_has_no_plaintext(self, store: SecretStore) -> None:
        info = store.store_key(FAKE_KEY)
        path = store.directory / f"{info.api_key_ref}.bin"

        assert path.is_file()
        assert FAKE_KEY.encode("utf-8") not in path.read_bytes()

    def test_ref_is_random_not_derived(self, store: SecretStore) -> None:
        """用随机文件名而非 provider_id。

        即使有人看到 secrets 目录，也无法从文件名推断
        哪个密文属于哪个 Provider。
        """
        first = store.store_key(FAKE_KEY)
        second = store.store_key(FAKE_KEY)
        assert first.api_key_ref != second.api_key_ref

    def test_existing_ref_reused_on_update(self, store: SecretStore) -> None:
        """改 Key 时复用 ref，不产生新密文文件。"""
        info = store.store_key(FAKE_KEY)
        updated = store.store_key("test-key-rotated-1111", existing_ref=info.api_key_ref)

        assert updated.api_key_ref == info.api_key_ref
        assert updated.api_key_last4 == "1111"
        assert len(list(store.directory.glob("*.bin"))) == 1
        assert store.load_key(info.api_key_ref) == "test-key-rotated-1111"

    def test_empty_key_rejected(self, store: SecretStore) -> None:
        with pytest.raises(SecretStoreError, match="不能为空"):
            store.store_key("")

    def test_whitespace_key_rejected(self, store: SecretStore) -> None:
        with pytest.raises(SecretStoreError, match="不能为空"):
            store.store_key("   ")

    def test_key_is_stripped(self, store: SecretStore) -> None:
        """用户从网页复制 Key 常带首尾空白。"""
        info = store.store_key(f"  {FAKE_KEY}  ")
        assert store.load_key(info.api_key_ref) == FAKE_KEY

    def test_missing_ref_gives_actionable_error(self, store: SecretStore) -> None:
        with pytest.raises(SecretStoreError) as exc:
            store.load_key("nonexistent-ref")
        assert "重新填写" in str(exc.value)

    def test_has_key(self, store: SecretStore) -> None:
        info = store.store_key(FAKE_KEY)

        assert store.has_key(info.api_key_ref) is True
        assert store.has_key("nonexistent") is False
        assert store.has_key(None) is False

    def test_delete(self, store: SecretStore) -> None:
        info = store.store_key(FAKE_KEY)

        assert store.delete_key(info.api_key_ref) is True
        assert store.has_key(info.api_key_ref) is False
        # 重复删除返回 False 而不是报错
        assert store.delete_key(info.api_key_ref) is False

    def test_list_refs(self, store: SecretStore) -> None:
        first = store.store_key(FAKE_KEY)
        second = store.store_key("test-key-second-2222")

        assert set(store.list_refs()) == {first.api_key_ref, second.api_key_ref}

    def test_prune_orphans(self, store: SecretStore) -> None:
        """Provider 删了但密文没删的兜底清理。"""
        live = store.store_key(FAKE_KEY)
        orphan = store.store_key("test-key-orphan-3333")

        removed = store.prune_orphans({live.api_key_ref})

        assert removed == [orphan.api_key_ref]
        assert store.has_key(live.api_key_ref) is True
        assert store.has_key(orphan.api_key_ref) is False


# ============================================================================
# 路径安全（规格 25.2 规则 6）
# ============================================================================


class TestPathSafety:
    def test_rejects_appdata_directory(self) -> None:
        """密文不得写入 %APPDATA% / %LOCALAPPDATA%。

        这是硬性检查而非注释提醒：路径配错时启动即失败，
        而不是悄悄把密钥写到 C 盘。
        """
        localappdata = os.environ.get("LOCALAPPDATA")
        if not localappdata:
            pytest.skip("本机没有 LOCALAPPDATA 环境变量")

        with pytest.raises(SecretStoreError) as exc:
            SecretStore(Path(localappdata) / "novel-os-should-not-be-here")

        assert "25.2" in str(exc.value)
        assert "D 盘" in str(exc.value)

    def test_accepts_d_drive_directory(self, tmp_path: Path) -> None:
        """tmp_path 由 --basetemp 钉在 D 盘，应被接受。"""
        assert str(tmp_path).upper().startswith("D:")
        SecretStore(tmp_path / "secrets")

    @pytest.mark.parametrize(
        "bad_ref",
        ["../escape", "sub/dir", "sub\\dir", "..", "with/../traversal"],
    )
    def test_rejects_path_traversal_refs(self, store: SecretStore, bad_ref: str) -> None:
        """ref 由本类生成，但仍防一手路径穿越。"""
        with pytest.raises(SecretStoreError, match="非法"):
            store.load_key(bad_ref)

    def test_creates_directory_if_missing(self, tmp_path: Path) -> None:
        target = tmp_path / "deep" / "nested" / "secrets"
        assert not target.exists()

        store = SecretStore(target)
        assert store.directory.is_dir()


# ============================================================================
# 脱敏（规格 19.3）
# ============================================================================


class TestMasking:
    def test_mask_keeps_only_last4(self) -> None:
        masked = mask_key(FAKE_KEY)

        assert masked.endswith("9876")
        assert "abcdefgh" not in masked
        assert len(masked) == len(FAKE_KEY)

    def test_mask_none_and_empty(self) -> None:
        assert mask_key(None) == "<未配置>"
        assert mask_key("") == "<未配置>"

    def test_mask_short_key_fully(self) -> None:
        assert mask_key("ab") == "**"

    def test_last4(self) -> None:
        assert key_last4(FAKE_KEY) == "9876"

    def test_last4_pads_short_key(self) -> None:
        """短于 4 位时补星号，不暴露真实长度。"""
        assert key_last4("ab") == "**ab"

    def test_fingerprint_is_stable_and_irreversible(self) -> None:
        first = key_fingerprint(FAKE_KEY)

        assert first == key_fingerprint(FAKE_KEY)
        assert first != key_fingerprint("test-key-different-0000")
        assert FAKE_KEY not in first
        assert len(first) == 16

    def test_fingerprint_detects_key_change(self) -> None:
        """用于判断「用户是否真的换了 Key」而无需解密比对。"""
        assert key_fingerprint(FAKE_KEY) != key_fingerprint(FAKE_KEY + "x")


# ============================================================================
# 日志脱敏
# ============================================================================


class TestLoggingRedaction:
    def test_store_logs_only_tail4(
        self, store: SecretStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level("INFO"):
            store.store_key(FAKE_KEY)

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert FAKE_KEY not in combined
        assert "9876" in combined

    def test_delete_logs_ref_only(
        self, store: SecretStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        info = store.store_key(FAKE_KEY)
        caplog.clear()

        with caplog.at_level("INFO"):
            store.delete_key(info.api_key_ref)

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert FAKE_KEY not in combined
        assert info.api_key_ref in combined
