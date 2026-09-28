[CmdletBinding()]
param(
    [switch]$SkipBackend,
    [switch]$SkipFrontend,
    [switch]$SkipE2E
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
function Invoke-Step([string]$Name, [scriptblock]$Action) {
    Write-Host "`n[$Name]" -ForegroundColor Cyan
    & $Action
    if ($LASTEXITCODE -ne 0) { throw "Step failed: $Name ($LASTEXITCODE)" }
}
if (-not $SkipFrontend) {
    Invoke-Step 'frontend typecheck' { npm --prefix frontend run typecheck }
    Invoke-Step 'frontend tests' { npm --prefix frontend test -- --run }
}
if (-not $SkipBackend) {
    Invoke-Step 'backend tests' {
        Push-Location backend
        try { python -m pytest } finally { Pop-Location }
    }
}
if (-not $SkipE2E) {
    $env:NOVEL_OS_E2E_LIVE = '0'
    $env:CREWAI_DISABLE_TELEMETRY = 'true'
    $env:OTEL_SDK_DISABLED = 'true'
    Invoke-Step 'stub e2e' { & backend\.venv\Scripts\python.exe scripts\e2e\write_chapter.py }
    $summary = Join-Path $root '.tmp\e2e-run\summary.json'
    if (-not (Test-Path -LiteralPath $summary)) { throw "E2E summary missing: $summary" }
    Write-Host "E2E summary: $summary" -ForegroundColor Green
}
Write-Host "`nQuality checks passed." -ForegroundColor Green
