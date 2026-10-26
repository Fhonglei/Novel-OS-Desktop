# -*- mode: python ; coding: utf-8 -*-
"""Novel OS Desktop sidecar 的固定 PyInstaller 定义。"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).resolve().parent
backend = root / "backend"
site_packages = backend / ".venv" / "Lib" / "site-packages"

# ---------------------------------------------------------------------------
# LiteLLM 的 tiktoken BPE 文件（离线首启的硬依赖）
#
# litellm 的 default_encoding.py 在导入期就把 TIKTOKEN_CACHE_DIR 指向
# 包内的 litellm_core_utils/tokenizers 并立即 get_encoding("cl100k_base")。
# 这三个文件**没有扩展名**，PyInstaller 不会自动收集，必须显式列出。
#
# 且它们必须是 LF 换行：litellm 的 win_amd64 wheel 把它们打成了 CRLF，
# 会导致 tiktoken 的 SHA-256 校验失败 → 删文件 → 联网下载 → 离线崩溃。
# build-sidecar.ps1 在调用 PyInstaller 之前会无条件跑
# scripts/normalize-litellm-tokenizers.py 修正这一点。别删那一步。
# ---------------------------------------------------------------------------
litellm_tokenizers = site_packages / "litellm" / "litellm_core_utils" / "tokenizers"

# ---------------------------------------------------------------------------
# litellm.proxy：只带必需的类型模块，不带代理服务器本体。
#
# 本项目只用 litellm 的协议适配，不用它的代理服务器。proxy 目录共 51 MB，
# 其中 `_experimental`（Next.js 管理界面 + swagger-ui）占 27 MB，
# 纯 Python 约 10.9 MB。
#
# **但不能整包排除**。`litellm/integrations/gcs_bucket/gcs_bucket.py` 有一行
# `from litellm.proxy._types import CommonProxyErrors`，而这个模块在
# **首次真实调用 completion 时**才被惰性拉起（顶层 `import litellm` 不经过它）。
# 整包排除的后果极具误导性：
#
#   sidecar 正常启动 → `import litellm` 成功 → 隔离自检全绿
#   → 用户点「连接测试」→ ModuleNotFoundError → HTTP 500
#
# 也就是说，这个缺陷躲得过启动检查、躲得过导入检查，只在真发请求时炸。
# 实测就是这么发现的：500 的堆栈末尾是
# `ModuleNotFoundError: No module named 'litellm.proxy'`。
#
# 处置：显式带上被依赖的类型模块（`_types.py` 只有 178 KB），
# 界面资源仍然不带 —— 它们是 data 而非 Python 模块，不会被
# `collect_submodules` 拉进来。
#
# 新增 provider 或启用 litellm 新特性后若再冒出 `No module named
# 'litellm.proxy.xxx'`，按同样方式把那个模块加进白名单，
# 不要图省事改回整包收集。
# ---------------------------------------------------------------------------
_PROXY_MODULES_NEEDED = (
    "litellm.proxy",
    "litellm.proxy._types",
)

litellm_hidden = [
    name
    for name in collect_submodules("litellm")
    if not name.startswith("litellm.proxy")
]
litellm_hidden.extend(_PROXY_MODULES_NEEDED)

# ---------------------------------------------------------------------------
# litellm 的数据文件（`.json` / `.txt` 等）
#
# PyInstaller 只分析 Python 的 import，不会收集被代码在**运行期读取**的
# 数据文件。litellm 有好几处在导入期就读 json：
#
#   litellm/containers/endpoint_factory.py 在模块级调用
#   `_load_endpoints_config()` 读 `litellm/containers/endpoints.json`
#
# 缺了它的表现和缺 `litellm.proxy._types` 一样刁钻：sidecar 正常启动、
# `import litellm` 成功、隔离自检全绿，只在**真发第一次请求**时抛
# `FileNotFoundError: ... litellm\containers\endpoints.json` 然后 500。
#
# 与其一个个补（补完一个冒出下一个，已经踩过两轮），一次收齐；
# 只把确实笨重且用不到的两块排掉：
#   - `proxy/_experimental`：Next.js 管理界面，27 MB
#   - `proxy/swagger`：swagger-ui 前端资源，约 1.6 MB
# ---------------------------------------------------------------------------
_EXCLUDED_DATA_PARTS = ("proxy/_experimental", "proxy\\_experimental",
                        "proxy/swagger", "proxy\\swagger")

litellm_datas = [
    (src, dest)
    for src, dest in collect_data_files("litellm")
    if not any(part in src or part in dest for part in _EXCLUDED_DATA_PARTS)
]

# ---------------------------------------------------------------------------
# tiktoken 的编码定义在 tiktoken_ext 这个 **namespace 包** 里，由
# tiktoken/registry.py 用 `pkgutil.iter_modules(tiktoken_ext.__path__)`
# 在运行时发现（见该文件第 21-27 行的注释）。运行时发现意味着
# PyInstaller 的静态分析看不到它，必须显式声明。
#
# 缺了它的后果：`tiktoken.get_encoding("cl100k_base")` 抛
# "Unknown encoding cl100k_base"，而 litellm 在**导入期**就调这一句，
# 所以整个 sidecar 起不来。实测第一次打包就漏了这个。
#
# expected_hash 常量也在 openai_public.py 里，所以它同时是
# BPE 文件校验的判据来源。
# ---------------------------------------------------------------------------
tiktoken_hidden = collect_submodules("tiktoken_ext")

a = Analysis(
    [str(backend / "main.py")],
    pathex=[str(backend)],
    binaries=[],
    datas=[
        (str(backend / "database" / "migrations"), "database/migrations"),
        (str(backend / "prompts"), "prompts"),
        (str(backend / "services" / "workspace_operations.json"), "services"),
        (str(site_packages / "crewai" / "translations"), "crewai/translations"),
        # 无扩展名的 BPE 文件，必须显式带上，否则离线首启崩溃。
        (str(litellm_tokenizers), "litellm/litellm_core_utils/tokenizers"),
        # litellm 导入期会读它（LITELLM_LOCAL_MODEL_COST_MAP=True 走本地备份）。
        # 本项目不用 litellm 的成本计算，但不带会在导入期报错。
        (
            str(site_packages / "litellm" / "model_prices_and_context_window_backup.json"),
            "litellm",
        ),
        # litellm 在导入期读取的其余数据文件，见上面 litellm_datas 的说明。
        *litellm_datas,
    ],
    hiddenimports=[
        "api.project_archive_router",
        "services.project_archive_service",
        "services.backup_service",
        *litellm_hidden,
        *tiktoken_hidden,
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 不能把 `litellm.proxy` 整包写进 excludes：excludes 优先级高于
    # hiddenimports，会把上面白名单里的类型模块一并排掉，
    # 于是又回到「连接测试 500」那个缺陷。
    #
    # 改成只挡代理服务器本体与管理界面这两个真正笨重的入口，
    # 让类型模块能被静态分析正常带上。
    excludes=[
        "lancedb",
        "pytest",
        "litellm.proxy.proxy_server",
        "litellm.proxy._experimental",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="novel-os-sidecar",
    console=False,
    debug=False,
    strip=False,
    upx=False,
)
