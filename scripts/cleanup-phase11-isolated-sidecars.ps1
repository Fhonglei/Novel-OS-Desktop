param(
    [string]$ProjectRoot,
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($ProjectRoot).TrimEnd([char]92)
$tmpPrefix = Join-Path $root '.tmp\phase11-'
$buildPrefix = Join-Path $root '.build\sidecar\dist'

function Get-Phase11DataDir {
    param([string]$CommandLine)
    if ([string]::IsNullOrWhiteSpace($CommandLine)) { return $null }
    $match = [regex]::Match($CommandLine, '(?i)--data-dir\s+(?:"(?<path>[^"]+)"|(?<path>\S+))')
    if (-not $match.Success) { return $null }
    try { return [IO.Path]::GetFullPath($match.Groups['path'].Value) }
    catch { return $null }
}

function Test-Phase11Sidecar {
    param($Process)
    if ([string]::IsNullOrWhiteSpace($Process.ExecutablePath)) { return $false }
    try { $exe = [IO.Path]::GetFullPath($Process.ExecutablePath) }
    catch { return $false }
    $dataDir = Get-Phase11DataDir $Process.CommandLine
    $exeAllowed = $exe.StartsWith($tmpPrefix, [StringComparison]::OrdinalIgnoreCase) -or $exe.StartsWith($buildPrefix, [StringComparison]::OrdinalIgnoreCase)
    $dataAllowed = $null -ne $dataDir -and $dataDir.StartsWith($tmpPrefix, [StringComparison]::OrdinalIgnoreCase)
    return $exeAllowed -and $dataAllowed
}

$processes = Get-CimInstance Win32_Process -Filter "Name = 'novel-os-sidecar.exe'"
if ($null -eq $processes) {
    Write-Output 'No novel-os-sidecar.exe found.'
    exit 0
}

foreach ($process in $processes) {
    if (-not (Test-Phase11Sidecar $process)) {
        Write-Warning "Skipped PID=$($process.ProcessId): path or data-dir is outside Phase 11 scope. ParentPID=$($process.ParentProcessId) Exe=$($process.ExecutablePath) CommandLine=$($process.CommandLine)"
        continue
    }
    $dataDir = Get-Phase11DataDir $process.CommandLine
    Write-Output "Candidate PID=$($process.ProcessId) ParentPID=$($process.ParentProcessId) Exe=$($process.ExecutablePath) DataDir=$dataDir"
    if (-not $Apply) { continue }
    $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($process.ProcessId)" -ErrorAction SilentlyContinue
    if ($null -eq $current -or -not (Test-Phase11Sidecar $current)) {
        Write-Warning "Skipped PID=$($process.ProcessId): revalidation failed or process exited."
        continue
    }
    Stop-Process -Id $current.ProcessId -Confirm:$false
    Wait-Process -Id $current.ProcessId -Timeout 15 -ErrorAction SilentlyContinue
}

$remaining = Get-CimInstance Win32_Process -Filter "Name = 'novel-os-sidecar.exe'"
foreach ($process in $remaining) {
    if (Test-Phase11Sidecar $process) {
        throw "Validated Phase 11 sidecar remains: PID=$($process.ProcessId) ParentPID=$($process.ParentProcessId) Exe=$($process.ExecutablePath) CommandLine=$($process.CommandLine)"
    }
}
Write-Output 'No validated Phase 11 sidecar remains.'
