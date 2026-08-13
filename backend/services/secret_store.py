"""API Key 存储。

规格依据：
- 第 3 章：API Key 生产环境必须存入 Windows Credential Manager 或 DPAPI；
  React 前端不得接触明文 Key；Agent 日志不得记录完整 Key；
  UI 中只显示 Key 是否已配置，不显示明文。
- 第 19.1 节：生产环境密钥存入 Windows Credential Manager 或用 DPAPI 加密后落盘。
- 第 25.1 节自用放宽：允许用 DPAPI 加密的本地文件，简单可靠即可。
- 第 25.2 节规则 6：DPAPI 密文不得写入 %APPDATA%，统一由 NOVEL_OS_DATA_DIR 定位。

## 实现方式

用 Windows DPAPI（`CryptProtectData` / `CryptUnprotectData`），经 ctypes 调用，
不引入额外依赖。密文落 `D:\\Novel-OS-Desktop-Data\\secrets\\<ref>.bin`。

DPAPI 用当前 Windows 用户账户的凭据派生密钥，因此：
- 密文文件被复制到别的机器或别的用户账户下**无法解密**。
  对自用项目这正是想要的效果。
- 不需要用户额外记一个主密码。

额外加了 `CRYPTPROTECT_LOCAL_MACHINE` 之外的 entropy（`_ENTROPY`），
让密文与本项目绑定：即使同一用户下的其他程序拿到文件也解不开。

## 这个模块的边界

**明文 Key 只在两个瞬间存在**：
1. `store_key()` 的参数 —— 来自 API 请求体，加密后立刻丢弃。
2. `load_key()` 的返回值 —— 供 Provider 构造 HTTP 头，用完即弃。

其他任何地方（数据库、日志、API 响应、Pydantic 模型）都只有
`api_key_ref`（引用键）与 `api_key_last4`（尾 4 位）。
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import secrets
import sys
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("novel_os.secret_store")

#: 本项目专属的附加熵。与 DPAPI 的用户密钥一起参与派生，
#: 让密文与本项目绑定，同一用户下的其他程序也解不开。
#: 这不是密钥，公开在源码里无损安全性——安全性来自 Windows 用户凭据。
_ENTROPY = b"NovelOSDesktop.SecretStore.v1"

#: 密文文件扩展名。
_SUFFIX = ".bin"


class SecretStoreError(RuntimeError):
    """密钥存取失败。面向用户的错误信息必须是中文（规格 23.1）。"""


# ============================================================================
# DPAPI 绑定
# ============================================================================


class _DataBlob(ctypes.Structure):
    """DPAPI 的 DATA_BLOB 结构。"""

    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    @classmethod
    def from_bytes(cls, data: bytes) -> _DataBlob:
        buffer = ctypes.create_string_buffer(data, len(data))
        return cls(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    def to_bytes(self) -> bytes:
        return ctypes.string_at(self.pbData, self.cbData)


def _dpapi_available() -> bool:
    return sys.platform == "win32"


def _load_crypt32() -> ctypes.WinDLL:
    try:
        return ctypes.WinDLL("crypt32", use_last_error=True)
    except OSError as exc:  # pragma: no cover - 只在非 Windows 触发
        raise SecretStoreError(
            "无法加载 Windows 加密库 crypt32。本项目只支持 Windows 桌面版（规格最高原则 1）。"
        ) from exc


def _free_blob(blob: _DataBlob) -> None:
    """释放 DPAPI 分配的内存。

    DPAPI 用 LocalAlloc 分配输出缓冲区，必须用 LocalFree 释放，
    否则每次存取都泄漏一小块内存。
    """
    if blob.pbData:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


def dpapi_protect(plaintext: bytes) -> bytes:
    """用当前用户的 DPAPI 密钥加密。"""
    if not _dpapi_available():
        raise SecretStoreError("DPAPI 仅在 Windows 上可用。")

    crypt32 = _load_crypt32()
    data_in = _DataBlob.from_bytes(plaintext)
    entropy = _DataBlob.from_bytes(_ENTROPY)
    data_out = _DataBlob()

    ok = crypt32.CryptProtectData(
        ctypes.byref(data_in),
        None,            # 描述字符串，不用
        ctypes.byref(entropy),
        None,            # 保留
        None,            # 提示结构，不弹 UI
        0,               # flags：默认当前用户作用域
        ctypes.byref(data_out),
    )
    if not ok:
        error = ctypes.get_last_error()
        raise SecretStoreError(f"加密 API Key 失败，Windows 错误码 {error}。")

    try:
        return data_out.to_bytes()
    finally:
        _free_blob(data_out)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    """解密。只有加密时的同一 Windows 用户能成功。"""
    if not _dpapi_available():
        raise SecretStoreError("DPAPI 仅在 Windows 上可用。")

    crypt32 = _load_crypt32()
    data_in = _DataBlob.from_bytes(ciphertext)
    entropy = _DataBlob.from_bytes(_ENTROPY)
    data_out = _DataBlob()

    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in),
        None,
        ctypes.byref(entropy),
        None,
        None,
        0,
        ctypes.byref(data_out),
    )
    if not ok:
        error = ctypes.get_last_error()
        raise SecretStoreError(
            f"解密 API Key 失败，Windows 错误码 {error}。"
            "可能原因：密文文件是在其他 Windows 用户账户或其他机器上创建的。"
            "请在设置中重新填写该 Provider 的 API Key。"
        )

    try:
        return data_out.to_bytes()
    finally:
        _free_blob(data_out)


# ============================================================================
# 存储
# ============================================================================


@dataclass(frozen=True)
class StoredKeyInfo:
    """存入后返回的信息。刻意不含明文。"""

    api_key_ref: str
    api_key_last4: str
    #: 明文的 SHA256 前 16 位。用于判断「用户是否真的换了 Key」
    #: 而无需解密比对（规格 19.3 允许记录 hash）。
    fingerprint: str


def mask_key(api_key: str | None) -> str:
    """把 Key 脱敏成只剩尾 4 位（规格 19.3）。

    与 `utils.logging_setup.mask_api_key` 同语义。这里再放一份是为了
    让 secret_store 不依赖 logging 模块——它是更底层的组件。
    """
    if not api_key:
        return "<未配置>"
    if len(api_key) <= 4:
        return "*" * len(api_key)
    return "*" * (len(api_key) - 4) + api_key[-4:]


def key_last4(api_key: str) -> str:
    """取尾 4 位。短于 4 位时补齐星号，避免暴露真实长度。"""
    if len(api_key) < 4:
        return api_key.rjust(4, "*")
    return api_key[-4:]


def key_fingerprint(api_key: str) -> str:
    """Key 的指纹。用于判断是否变更，不可逆。"""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


class SecretStore:
    """DPAPI 加密的本地密钥存储。

    每个 Key 一个文件，文件名是随机生成的 ref，与 Provider 的
    `api_key_ref` 列对应。用随机文件名而非 provider_id：
    即使有人看到 secrets 目录，也无法从文件名推断出哪个是哪个 Provider 的。
    """

    def __init__(self, secrets_dir: Path) -> None:
        self._dir = Path(secrets_dir)
        # 目录必须存在。RuntimePaths.resolve() 已经建好，这里兜底。
        self._dir.mkdir(parents=True, exist_ok=True)
        self._assert_not_on_c_drive()

    def _assert_not_on_c_drive(self) -> None:
        """规格 25.2 规则 6：密文不得写入 %APPDATA% / %LOCALAPPDATA% / 桌面。

        这是硬性检查而非注释提醒：一旦有人改错了路径配置，
        启动就失败，而不是悄悄把密钥写到 C 盘。
        """
        resolved = str(self._dir.resolve()).lower()
        for env_name in ("APPDATA", "LOCALAPPDATA"):
            forbidden = os.environ.get(env_name)
            if forbidden and resolved.startswith(str(Path(forbidden).resolve()).lower()):
                raise SecretStoreError(
                    f"密钥目录 {self._dir} 位于 {env_name} 之下，违反规格 25.2 规则 6。"
                    "运行数据必须统一由 NOVEL_OS_DATA_DIR 定位到 D 盘。"
                )

    @property
    def directory(self) -> Path:
        return self._dir

    def _path_for(self, api_key_ref: str) -> Path:
        """把 ref 映射到文件路径。

        ref 由本类生成（token_hex），不含路径分隔符。这里仍然做一次校验，
        防止将来有人把用户输入直接当 ref 传进来导致路径穿越。
        """
        if not api_key_ref or "/" in api_key_ref or "\\" in api_key_ref or ".." in api_key_ref:
            raise SecretStoreError(f"非法的密钥引用键：{api_key_ref!r}")
        return self._dir / f"{api_key_ref}{_SUFFIX}"

    def store_key(self, api_key: str, *, existing_ref: str | None = None) -> StoredKeyInfo:
        """加密并保存 Key。

        Args:
            api_key: 明文 Key。**调用方在此之后必须丢弃它**。
            existing_ref: 复用已有的 ref（更新场景）。None 则新建。

        Returns:
            引用键、尾 4 位、指纹。全部可安全写库与日志。
        """
        if not api_key or not api_key.strip():
            raise SecretStoreError("API Key 不能为空。")

        api_key = api_key.strip()
        ref = existing_ref or secrets.token_hex(16)
        path = self._path_for(ref)

        ciphertext = dpapi_protect(api_key.encode("utf-8"))

        # 先写临时文件再原子替换：避免写入中途崩溃留下半个密文文件，
        # 那会让 Provider 变成「有 ref 但解不开」的坏状态。
        temp_path = path.with_suffix(path.suffix + ".tmp")
        temp_path.write_bytes(ciphertext)
        temp_path.replace(path)

        # 日志只记 ref 与尾 4 位，绝不记明文（规格 19.3）。
        logger.info("已保存 API Key，引用键 %s，尾 4 位 %s", ref, key_last4(api_key))

        return StoredKeyInfo(
            api_key_ref=ref,
            api_key_last4=key_last4(api_key),
            fingerprint=key_fingerprint(api_key),
        )

    def load_key(self, api_key_ref: str) -> str:
        """解密并返回明文 Key。

        **调用方用完必须立刻丢弃**，不要存进任何对象、不要写日志。
        唯一合法用途是构造 HTTP 鉴权头。
        """
        path = self._path_for(api_key_ref)
        if not path.is_file():
            raise SecretStoreError(
                f"找不到引用键 {api_key_ref} 对应的密钥文件。"
                "请在设置中重新填写该 Provider 的 API Key。"
            )

        plaintext = dpapi_unprotect(path.read_bytes())
        return plaintext.decode("utf-8")

    def has_key(self, api_key_ref: str | None) -> bool:
        """判断 Key 是否已配置。UI 只需要这个，不需要明文。"""
        if not api_key_ref:
            return False
        try:
            return self._path_for(api_key_ref).is_file()
        except SecretStoreError:
            return False

    def delete_key(self, api_key_ref: str) -> bool:
        """删除密钥文件。返回是否真的删了。"""
        path = self._path_for(api_key_ref)
        if not path.is_file():
            return False
        path.unlink()
        logger.info("已删除 API Key，引用键 %s", api_key_ref)
        return True

    def list_refs(self) -> list[str]:
        """列出目录里所有 ref。

        用于排查孤儿密文：Provider 删了但密文文件没删的情况。
        """
        return sorted(p.stem for p in self._dir.glob(f"*{_SUFFIX}"))

    def prune_orphans(self, live_refs: set[str]) -> list[str]:
        """删除不再被任何 Provider 引用的密文文件。

        Provider 删除时会同步删密文，这个方法是兜底清理，
        避免密文在磁盘上无限累积。
        """
        removed: list[str] = []
        for ref in self.list_refs():
            if ref not in live_refs:
                if self.delete_key(ref):
                    removed.append(ref)
        if removed:
            logger.info("清理了 %s 个孤儿密钥文件", len(removed))
        return removed
