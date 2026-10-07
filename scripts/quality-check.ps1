[CmdletBinding()]
param(
    [switch]$SkipBackend,
    [switch]$SkipFrontend,
    [switch]$SkipE2E
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$venvPython = Join-Path $root 'backend\.venv\Scripts\python.exe'
if (-not $SkipBackend -or -not $SkipE2E) {
    if (-not (Test-Path -LiteralPath $venvPython)) {
        throw "找不到后端虚拟环境解释器：$venvPython。请先按 scripts\serve-web.ps1 的说明创建虚拟环境并安装依赖。"
    }
    # 与 CI 一致，让中文日志在 Windows 控制台编码不同的机器上也能输出。
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
}
function Invoke-Step([string]$Name, [scriptblock]$Action) {
    Write-Host "`n[$Name]" -ForegroundColor Cyan
    & $Action
    if ($LASTEXITCODE -ne 0) { throw "Step failed: $Name ($LASTEXITCODE)" }
}
if (-not $SkipFrontend) {
    Invoke-Step 'frontend typecheck' { npm --prefix frontend run typecheck }
    Invoke-Step 'frontend tests' { npm --prefix frontend test -- --run }
}
if (-not $SkipBackend -or -not $SkipE2E) {
    # 浏览器入口测试读取 dist；即使跳过前端单测，也不能拿旧构建验后端或 E2E。
    Invoke-Step 'frontend build' { npm --prefix frontend run build }
}
if (-not $SkipBackend) {
    Invoke-Step 'backend tests' {
        Push-Location backend
        try { & $venvPython -m pytest } finally { Pop-Location }
    }
}
if (-not $SkipE2E) {
    $env:NOVEL_OS_E2E_LIVE = '0'
    $env:CREWAI_DISABLE_TELEMETRY = 'true'
    $env:OTEL_SDK_DISABLED = 'true'
    Invoke-Step 'stub e2e' { & $venvPython scripts\e2e\write_chapter.py }
    $summary = Join-Path $root '.tmp\e2e-run\summary.json'
    if (-not (Test-Path -LiteralPath $summary)) { throw "E2E summary missing: $summary" }
    Write-Host "E2E summary: $summary" -ForegroundColor Green
}
Write-Host "`nQuality checks passed." -ForegroundColor Green
