"""把 litellm 自带的 tiktoken BPE 文件归一化成 LF 换行。

## 为什么需要这个脚本

litellm 1.97.0 的 **win_amd64 wheel 打包缺陷**：
`litellm/litellm_core_utils/tokenizers/` 下三个 BPE 文件被写成了 CRLF 换行。

而 litellm 的 `default_encoding.py` 在**模块导入期**就做两件事：

1. 把 `TIKTOKEN_CACHE_DIR` 指向上述目录（为了离线可用，见 litellm issue #1071）；
2. 立即调用 `tiktoken.get_encoding("cl100k_base")`。

tiktoken 从 0.8.0 到 0.14.0 全版本都会校验缓存文件的 SHA-256
（`tiktoken/load.py` 的 `read_file_cached`）。CRLF 让哈希对不上，于是 tiktoken：

    校验失败 → os.remove(cache_path) → requests.get(远程 URL)

离线环境下最后一步抛 `ConnectionError`，**`import litellm` 直接失败**，
而且第一次尝试就已经把包内的 BPE 文件删掉了——第二次运行连降级都没得降。

实测三个文件 LF 化后 SHA-256 与 tiktoken 的期望值**逐字节精确匹配**，
说明内容本身是正确的，只是换行符在打包环节被转换了。
cl100k 文件含 100256 个词条，正是 cl100k_base 的词表大小。

## 什么时候跑

两个时机都必须跑，少一次就会在对应环境炸：

- `pip install -r requirements.txt` 之后（修 venv，否则本地测试与开发跑不起来）
- PyInstaller 打包之前（`build-sidecar.ps1` 会调用；否则安装态离线首启失败）

幂等：已经是 LF 的文件不动，重复执行安全。

## 为什么不改用其他方案

- **降级 tiktoken**：0.8.0–0.14.0 期望哈希完全一致，全范围无效。
- **删掉哈希校验**：改第三方包源码，升级即失效，且属于放宽安全校验。
- **运行时写缓存到数据目录**：要在 sidecar 启动时复制约 6 MB，
  且需要数据目录可写。构建期归一化零运行时开销。
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

#: 文件名是 tiktoken 的缓存键（编码 URL 的 SHA-1），值是 LF 内容的期望 SHA-256。
#: 期望值取自 tiktoken 的 `tiktoken_ext/openai_public.py`，0.8.0–0.14.0 一致。
#: 只列本项目导入路径上会用到的三个；anthropic_tokenizer.json 不走 tiktoken 校验。
EXPECTED_SHA256: dict[str, str] = {
    # cl100k_base —— litellm default_encoding.py 在导入期就要它，最关键的一个
    "9b5ad71b2ce5302211f9c61530b329a4922fc6a4":
        "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
    # o200k_base
    "fb374d419588a4632f3f557e76b4b70aebbca790":
        "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    # p50k_base
    "ec7223a39ce59f226a68acc30dc1af2788490e15":
        "94b5ca7dff4d00767bc256fdd1b27e5b17361d7b8a5f968547f9f23eb70d2069",
}


class NormalizationError(RuntimeError):
    """归一化失败。面向用户的错误信息必须是中文（规格 23.1）。"""


def find_tokenizers_dir(site_packages: Path | None = None) -> Path:
    """定位 litellm 的 tokenizers 目录。

    默认用当前解释器的 litellm 安装位置，这样脚本在 venv 内运行时
    自动指向正确的包，不需要外部传路径。
    """
    if site_packages is not None:
        candidate = site_packages / "litellm" / "litellm_core_utils" / "tokenizers"
        if not candidate.is_dir():
            raise NormalizationError(f"目录不存在：{candidate}")
        return candidate

    try:
        import litellm
    except ImportError as exc:
        raise NormalizationError(
            "无法导入 litellm。请先安装依赖：\n"
            "  backend\\.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt"
        ) from exc

    package_dir = Path(litellm.__file__).resolve().parent
    tokenizers = package_dir / "litellm_core_utils" / "tokenizers"
    if not tokenizers.is_dir():
        raise NormalizationError(
            f"litellm 的 tokenizers 目录不存在：{tokenizers}。"
            "litellm 的目录结构可能在新版本中变了，需要同步更新本脚本。"
        )
    return tokenizers


def normalize_file(path: Path, expected_sha256: str) -> tuple[bool, str]:
    """把单个文件归一化成 LF，并校验哈希。

    Returns:
        (是否发生了改写, 归一化后的 SHA-256)

    Raises:
        NormalizationError: LF 化后哈希仍与期望不符——说明文件内容真的不对，
            不是换行符问题，此时绝不能当成成功，否则会在运行期变成
            难以追查的 token 计数错误。
    """
    if not path.is_file():
        raise NormalizationError(
            f"BPE 文件缺失：{path.name}。\n"
            "这通常意味着 tiktoken 已经因哈希校验失败把它删掉了"
            "（见本脚本开头的说明）。请重装 litellm 后立即重跑本脚本：\n"
            "  python -m pip install --force-reinstall --no-deps litellm==1.97.0"
        )

    raw = path.read_bytes()
    normalized = raw.replace(b"\r\n", b"\n")
    changed = normalized != raw

    if changed:
        path.write_bytes(normalized)

    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected_sha256:
        raise NormalizationError(
            f"{path.name} 归一化后的 SHA-256 仍与 tiktoken 的期望值不符。\n"
            f"  实际：{actual}\n"
            f"  期望：{expected_sha256}\n"
            "说明该文件的内容本身有问题，不只是换行符。"
            "请重装 litellm；若重装后仍不符，说明 litellm 换了 BPE 文件版本，"
            "需要同步更新本脚本里的期望哈希，并重新确认离线可用性。"
        )

    return changed, actual


def main(argv: list[str]) -> int:
    site_packages = Path(argv[1]) if len(argv) > 1 else None

    try:
        tokenizers = find_tokenizers_dir(site_packages)
    except NormalizationError as exc:
        print(f"[失败] {exc}", file=sys.stderr)
        return 1

    print(f"litellm tokenizers 目录：{tokenizers}")

    rewritten = 0
    for cache_key, expected in EXPECTED_SHA256.items():
        try:
            changed, actual = normalize_file(tokenizers / cache_key, expected)
        except NormalizationError as exc:
            print(f"[失败] {exc}", file=sys.stderr)
            return 1

        state = "已 LF 化" if changed else "本来就是 LF"
        rewritten += int(changed)
        print(f"  {cache_key[:12]}…  {state}，SHA-256 匹配")

    print(
        f"[成功] 3 个 BPE 文件哈希全部匹配 tiktoken 期望值"
        f"（本次改写 {rewritten} 个）。离线 import litellm 可用。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
