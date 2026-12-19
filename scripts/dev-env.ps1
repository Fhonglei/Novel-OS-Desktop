# Novel OS Desktop 开发环境入口
#
# 用途：把本项目的缓存、工具链、构建产物和运行数据集中到可配置目录。
#
# 用法：每次开发、测试、构建前，在当前 PowerShell 进程内先执行
#   . .\scripts\dev-env.ps1
# 注意用点号引入（dot-sourcing），否则环境变量只在子进程生效，回到当前会话就丢了。

$ErrorActionPreference = 'Stop'

# ---------- 根据脚本位置与环境变量解析路径 ----------

$PROJECT_ROOT = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$PROJECT_PARENT = Split-Path -Parent $PROJECT_ROOT
$PROJECT_NAME = Split-Path -Leaf $PROJECT_ROOT
$VENDOR_ROOT = if ($env:NOVEL_OS_VENDOR_ROOT) {
    [System.IO.Path]::GetFullPath($env:NOVEL_OS_VENDOR_ROOT)
} else {
    Join-Path $PROJECT_PARENT "$PROJECT_NAME-vendor"
}
$RUNTIME_ROOT = if ($env:NOVEL_OS_DATA_DIR) {
    [System.IO.Path]::GetFullPath($env:NOVEL_OS_DATA_DIR)
} else {
    Join-Path $PROJECT_PARENT "$PROJECT_NAME-Data"
}
$TOOLING_ROOT = Join-Path $PROJECT_ROOT '.tooling'
$CACHE_ROOT = Join-Path $PROJECT_ROOT '.cache'
$BUILD_ROOT = Join-Path $PROJECT_ROOT '.build'
$TEMP_ROOT = Join-Path $PROJECT_ROOT '.tmp'

# 优先通过 Python Launcher 找到 Python 3.13，再检查 PATH 中的 python.exe。
$PYTHON_EXE = $null
$pythonLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
if ($pythonLauncher) {
    $pythonCandidate = & $pythonLauncher.Source -3.13 -c 'import sys; print(sys.executable)' 2>$null
    if ($LASTEXITCODE -eq 0 -and $pythonCandidate) {
        $pythonCandidate = ($pythonCandidate | Select-Object -First 1).Trim()
        if (Test-Path -LiteralPath $pythonCandidate) {
            $PYTHON_EXE = $pythonCandidate
        }
    }
}
if (-not $PYTHON_EXE) {
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $pythonCandidate = & $pythonCommand.Source -c 'import sys; print(sys.version_info.major, sys.version_info.minor); print(sys.executable)' 2>$null
        if ($LASTEXITCODE -eq 0 -and $pythonCandidate.Count -ge 2 -and $pythonCandidate[0].Trim() -eq '3 13') {
            $candidatePath = $pythonCandidate[1].Trim()
            if (Test-Path -LiteralPath $candidatePath) {
                $PYTHON_EXE = $candidatePath
            }
        }
    }
}
if (-not $PYTHON_EXE) {
    Write-Warning '未找到 Python 3.13。安装 Python 3.13 并启用 Python Launcher，或将 python.exe 加入 PATH。'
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

# PATH 前置项目 Cargo bin。重复引入脚本时不重复追加。
$cargoBin = "$env:CARGO_HOME\bin"
if ($env:PATH -notlike "*$cargoBin*") {
    $env:PATH = "$cargoBin;$env:PATH"
}

# ---------- 状态输出 ----------

Write-Host 'Novel OS Desktop 开发环境已就绪' -ForegroundColor Green
Write-Host "  工作区      $PROJECT_ROOT"
Write-Host "  运行数据    $env:NOVEL_OS_DATA_DIR"
Write-Host "  vendor 只读 $VENDOR_ROOT"
Write-Host "  Python      $(if ($PYTHON_EXE) { $PYTHON_EXE } else { '未找到 Python 3.13' })"
Write-Host "  CARGO_HOME  $env:CARGO_HOME"
Write-Host "  构建产物    $env:CARGO_TARGET_DIR"
Write-Host "  pip 缓存    $env:PIP_CACHE_DIR"
Write-Host "  npm 缓存    $env:npm_config_cache"
Write-Host "  临时目录    $env:TEMP"
Write-Host "  遥测        CREWAI_DISABLE_TELEMETRY=$env:CREWAI_DISABLE_TELEMETRY  OTEL_SDK_DISABLED=$env:OTEL_SDK_DISABLED"

$cargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
if ($null -eq $cargoCmd) {
    Write-Host '  Rust        未安装（仅构建 Tauri 桌面端时需要）' -ForegroundColor Yellow
} else {
    Write-Host "  Rust        $(& cargo --version)  $($cargoCmd.Source)"
}
