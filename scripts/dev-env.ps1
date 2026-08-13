# Novel OS Desktop 开发环境入口
#
# 用途：把所有由本项目控制的缓存、工具链、构建产物和运行数据固定到 D 盘。
# 规格依据：开发规格书第 25.2 节。
#
# 用法：每次开发、测试、构建前，在当前 PowerShell 进程内先执行
#   . D:\Novel-OS-Desktop\scripts\dev-env.ps1
# 注意用点号引入（dot-sourcing），否则环境变量只在子进程生效，回到当前会话就丢了。

$ErrorActionPreference = 'Stop'

# ---------- 固定路径常量（规格 25.2，不得改回 C 盘） ----------

$PROJECT_ROOT = 'D:\Novel-OS-Desktop'
$VENDOR_ROOT  = 'D:\Novel-OS-Desktop-vendor'
$RUNTIME_ROOT = 'D:\Novel-OS-Desktop-Data'
$TOOLING_ROOT = "$PROJECT_ROOT\.tooling"
$CACHE_ROOT   = "$PROJECT_ROOT\.cache"
$BUILD_ROOT   = "$PROJECT_ROOT\.build"
$TEMP_ROOT    = "$PROJECT_ROOT\.tmp"

# 本机 Python 解释器完整路径。
# 不要用 C:\Users\<用户>\AppData\Local\Microsoft\WindowsApps\python.exe，
# 那是 Microsoft Store 的转发器，建不出可用的虚拟环境（规格 25 节末尾）。
$PYTHON_EXE = 'C:\Users\Honglei\AppData\Local\Programs\Python\Python313\python.exe'

# ---------- 前置检查：D 盘可用空间不少于 15 GiB（规格 25.2 规则 1） ----------

$driveD = Get-PSDrive -Name D -ErrorAction SilentlyContinue
if ($null -eq $driveD) {
    throw '未找到 D 盘。本项目要求工作区、缓存、构建产物和运行数据全部位于 D 盘，不允许回退到 C 盘。请先挂载 D 盘后重试。'
}

$freeGiB = [math]::Round($driveD.Free / 1GB, 2)
if ($driveD.Free -lt (15GB)) {
    throw "D 盘可用空间仅 $freeGiB GiB，低于规格要求的 15 GiB。请先清理磁盘，不要改用 C 盘。"
}

# ---------- 目录自愈：缺失则补建，已存在不动 ----------

$requiredDirs = @(
    "$PROJECT_ROOT\docs",
    "$PROJECT_ROOT\scripts",
    "$PROJECT_ROOT\backend",
    "$PROJECT_ROOT\frontend",
    "$TOOLING_ROOT\cargo",
    "$TOOLING_ROOT\rustup",
    "$TOOLING_ROOT\downloads",
    "$CACHE_ROOT\pip",
    "$CACHE_ROOT\npm",
    "$BUILD_ROOT\cargo-target",
    "$BUILD_ROOT\sidecar",
    $TEMP_ROOT,
    $RUNTIME_ROOT,
    "$RUNTIME_ROOT\indexes",
    "$RUNTIME_ROOT\logs",
    "$RUNTIME_ROOT\backups",
    "$RUNTIME_ROOT\exports",
    "$RUNTIME_ROOT\secrets"
)

foreach ($dir in $requiredDirs) {
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

# ---------- 环境变量（规格 25.2 给出的清单） ----------

$env:CARGO_HOME         = "$TOOLING_ROOT\cargo"
$env:RUSTUP_HOME        = "$TOOLING_ROOT\rustup"
$env:CARGO_TARGET_DIR   = "$BUILD_ROOT\cargo-target"
$env:PIP_CACHE_DIR      = "$CACHE_ROOT\pip"
$env:npm_config_cache   = "$CACHE_ROOT\npm"
$env:TEMP               = $TEMP_ROOT
$env:TMP                = $TEMP_ROOT
$env:NOVEL_OS_DATA_DIR  = $RUNTIME_ROOT

# 本项目自用的补充变量，便于后端和脚本定位资源。
$env:NOVEL_OS_PROJECT_ROOT = $PROJECT_ROOT
$env:NOVEL_OS_VENDOR_ROOT  = $VENDOR_ROOT
$env:NOVEL_OS_PYTHON       = $PYTHON_EXE

# 遥测硬关闭（规格 9.8）。Python sidecar 内部还会再设一次，双保险：
# 这里覆盖手动敲命令跑 pytest 的场景，sidecar 内部覆盖打包后运行的场景。
$env:CREWAI_DISABLE_TELEMETRY = 'true'
$env:OTEL_SDK_DISABLED        = 'true'

# 明确不设置任何 LangSmith / LangChain 云端追踪变量（规格 9.8）。
# 若外部环境已经设了，这里清掉，避免开发机上误开云端上报。
foreach ($traceVar in @('LANGCHAIN_TRACING_V2', 'LANGCHAIN_TRACING', 'LANGSMITH_TRACING', 'LANGSMITH_API_KEY', 'LANGCHAIN_API_KEY', 'LANGCHAIN_ENDPOINT', 'LANGSMITH_ENDPOINT')) {
    if (Test-Path "env:$traceVar") {
        Remove-Item "env:$traceVar" -ErrorAction SilentlyContinue
    }
}

# PATH 前置 cargo bin，让本会话优先用 D 盘的工具链。重复引入脚本时不重复追加。
$cargoBin = "$env:CARGO_HOME\bin"
if ($env:PATH -notlike "*$cargoBin*") {
    $env:PATH = "$cargoBin;$env:PATH"
}

# ---------- 状态输出 ----------

Write-Host 'Novel OS Desktop 开发环境已就绪' -ForegroundColor Green
Write-Host "  工作区      $PROJECT_ROOT"
Write-Host "  运行数据    $env:NOVEL_OS_DATA_DIR"
Write-Host "  vendor 只读 $VENDOR_ROOT"
Write-Host "  D 盘可用    $freeGiB GiB"
Write-Host "  CARGO_HOME  $env:CARGO_HOME"
Write-Host "  构建产物    $env:CARGO_TARGET_DIR"
Write-Host "  pip 缓存    $env:PIP_CACHE_DIR"
Write-Host "  npm 缓存    $env:npm_config_cache"
Write-Host "  临时目录    $env:TEMP"
Write-Host "  遥测        CREWAI_DISABLE_TELEMETRY=$env:CREWAI_DISABLE_TELEMETRY  OTEL_SDK_DISABLED=$env:OTEL_SDK_DISABLED"

$cargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
if ($null -eq $cargoCmd) {
    Write-Host '  Rust        未安装（Phase 0 需先安装到 D 盘，见规格 25.2 规则 2）' -ForegroundColor Yellow
} else {
    Write-Host "  Rust        $(& cargo --version)  $($cargoCmd.Source)"
}
