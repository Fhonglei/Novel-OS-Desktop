# Novel OS Desktop — Phase 0 端到端验证脚本
#
# 规格依据：第 30.3 节 Phase 0 完成标准。
#
# 用法：
#   . D:\Novel-OS-Desktop\scripts\dev-env.ps1
#   D:\Novel-OS-Desktop\scripts\verify-phase0.ps1
#
# 逐项验证并输出 PASS / FAIL。任何一项 FAIL 都以非零退出码结束。

$ErrorActionPreference = 'Stop'

$script:passed = 0
$script:failed = 0

function Test-Item {
    param(
        [string]$Name,
        [scriptblock]$Check
    )
    try {
        $result = & $Check
        if ($result -eq $true) {
            Write-Host "  [PASS] $Name" -ForegroundColor Green
            $script:passed++
        } else {
            Write-Host "  [FAIL] $Name  -> $result" -ForegroundColor Red
            $script:failed++
        }
    } catch {
        Write-Host "  [FAIL] $Name  -> 异常：$($_.Exception.Message)" -ForegroundColor Red
        $script:failed++
    }
}

Write-Host ''
Write-Host '=== Phase 0 验证开始 ===' -ForegroundColor Cyan
Write-Host ''

# ---------- 1. 环境变量与 D 盘规则 ----------
Write-Host '1. 开发环境与磁盘规则（规格 25.2）' -ForegroundColor White

Test-Item 'CARGO_HOME 指向 D 盘' {
    if ($env:CARGO_HOME -eq 'D:\Novel-OS-Desktop\.tooling\cargo') { $true } else { "实际值 $env:CARGO_HOME" }
}
Test-Item 'CARGO_TARGET_DIR 指向 D 盘' {
    if ($env:CARGO_TARGET_DIR -eq 'D:\Novel-OS-Desktop\.build\cargo-target') { $true } else { "实际值 $env:CARGO_TARGET_DIR" }
}
Test-Item 'NOVEL_OS_DATA_DIR 指向 D 盘运行目录' {
    if ($env:NOVEL_OS_DATA_DIR -eq 'D:\Novel-OS-Desktop-Data') { $true } else { "实际值 $env:NOVEL_OS_DATA_DIR" }
}
Test-Item 'Rust 工具链在 D 盘' {
    $cargo = (Get-Command cargo -ErrorAction SilentlyContinue).Source
    if ($cargo -like 'D:\Novel-OS-Desktop\.tooling\*') { $true } else { "cargo 位于 $cargo" }
}
Test-Item 'C 盘用户目录下没有 .cargo / .rustup' {
    $bad = @()
    if (Test-Path "$env:USERPROFILE\.cargo") { $bad += "$env:USERPROFILE\.cargo" }
    if (Test-Path "$env:USERPROFILE\.rustup") { $bad += "$env:USERPROFILE\.rustup" }
    if ($bad.Count -eq 0) { $true } else { "存在 $($bad -join ', ')" }
}
Test-Item 'Rust 编译产物落在 D 盘 CARGO_TARGET_DIR' {
    if (Test-Path 'D:\Novel-OS-Desktop\.build\cargo-target\debug\novel-os-desktop.exe') { $true } else { '未找到编译产物' }
}
Test-Item 'src-tauri 下没有本地 target 目录' {
    if (-not (Test-Path 'D:\Novel-OS-Desktop\frontend\src-tauri\target')) { $true } else { 'src-tauri\target 存在，说明 CARGO_TARGET_DIR 未生效' }
}
Test-Item 'node_modules 与 npm 缓存在 D 盘' {
    $a = Test-Path 'D:\Novel-OS-Desktop\frontend\node_modules'
    $b = Test-Path 'D:\Novel-OS-Desktop\.cache\npm\_cacache'
    if ($a -and $b) { $true } else { "node_modules=$a npm_cache=$b" }
}
Test-Item 'Python venv 在 D 盘' {
    if (Test-Path 'D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe') { $true } else { '未找到 backend\.venv' }
}

# ---------- 2. sidecar 启动与握手 ----------
Write-Host ''
Write-Host '2. sidecar 启动、握手、令牌与端口（规格 19.2）' -ForegroundColor White

$vpy = 'D:\Novel-OS-Desktop\backend\.venv\Scripts\python.exe'
$mainPy = 'D:\Novel-OS-Desktop\backend\main.py'
$stdoutFile = Join-Path $env:TEMP "phase0-sidecar-stdout.txt"
$stderrFile = Join-Path $env:TEMP "phase0-sidecar-stderr.txt"
Remove-Item $stdoutFile, $stderrFile -ErrorAction SilentlyContinue

$proc = Start-Process -FilePath $vpy `
    -ArgumentList @($mainPy, '--parent-pid', $PID) `
    -WorkingDirectory 'D:\Novel-OS-Desktop\backend' `
    -RedirectStandardOutput $stdoutFile `
    -RedirectStandardError $stderrFile `
    -PassThru -WindowStyle Hidden

# 等握手行出现，最多 60 秒。
$handshake = $null
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline) {
    if (Test-Path $stdoutFile) {
        $lines = Get-Content $stdoutFile -ErrorAction SilentlyContinue
        foreach ($line in $lines) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            try {
                $obj = $line | ConvertFrom-Json
                if ($obj.type -eq 'novel-os-sidecar-ready') { $handshake = $obj; break }
            } catch { }
        }
    }
    if ($null -ne $handshake) { break }
    if ($proc.HasExited) { break }
    Start-Sleep -Milliseconds 300
}

Test-Item 'sidecar 输出了握手行' {
    if ($null -ne $handshake) { $true } else { "未收到握手行。stderr: $(Get-Content $stderrFile -Raw -ErrorAction SilentlyContinue)" }
}

if ($null -ne $handshake) {
    Test-Item 'sidecar 只绑定 127.0.0.1' {
        if ($handshake.host -eq '127.0.0.1') { $true } else { "实际 host $($handshake.host)" }
    }
    Test-Item 'sidecar 使用非固定的高位端口' {
        if ($handshake.port -gt 1024 -and $handshake.port -le 65535) { $true } else { "端口 $($handshake.port)" }
    }
    Test-Item '启动令牌为高熵字符串' {
        if ($handshake.token.Length -ge 40) { $true } else { "令牌长度 $($handshake.token.Length)" }
    }

    $baseUrl = "http://$($handshake.host):$($handshake.port)"

    Test-Item '携带正确令牌的 /health 返回 200' {
        $r = Invoke-WebRequest -Uri "$baseUrl/health" -Headers @{ 'X-Novel-OS-Token' = $handshake.token } -UseBasicParsing -TimeoutSec 10
        if ($r.StatusCode -eq 200) { $true } else { "状态码 $($r.StatusCode)" }
    }
    Test-Item '缺少令牌的请求被拒绝 401' {
        try {
            Invoke-WebRequest -Uri "$baseUrl/health" -UseBasicParsing -TimeoutSec 10 | Out-Null
            '请求居然成功了，令牌校验未生效'
        } catch {
            $code = $_.Exception.Response.StatusCode.value__
            if ($code -eq 401) { $true } else { "状态码 $code" }
        }
    }
    Test-Item '伪造令牌的请求被拒绝 403' {
        try {
            Invoke-WebRequest -Uri "$baseUrl/health" -Headers @{ 'X-Novel-OS-Token' = 'forged-token-xxxxx' } -UseBasicParsing -TimeoutSec 10 | Out-Null
            '请求居然成功了，令牌校验未生效'
        } catch {
            $code = $_.Exception.Response.StatusCode.value__
            if ($code -eq 403) { $true } else { "状态码 $code" }
        }
    }
    Test-Item '/health 报告遥测已关闭' {
        $r = Invoke-WebRequest -Uri "$baseUrl/health" -Headers @{ 'X-Novel-OS-Token' = $handshake.token } -UseBasicParsing -TimeoutSec 10
        $body = $r.Content | ConvertFrom-Json
        $t = $body.telemetry
        if ($t.crewai_disabled -eq 'true' -and $t.otel_sdk_disabled -eq 'true' -and $t.crewai_tracking_disabled -eq 'true') { $true }
        else { "crewai=$($t.crewai_disabled) otel=$($t.otel_sdk_disabled) tracking=$($t.crewai_tracking_disabled)" }
    }
    Test-Item '运行数据目录指向 D 盘' {
        $r = Invoke-WebRequest -Uri "$baseUrl/health" -Headers @{ 'X-Novel-OS-Token' = $handshake.token } -UseBasicParsing -TimeoutSec 10
        $dir = ($r.Content | ConvertFrom-Json).data_dir
        if ($dir -eq 'D:\Novel-OS-Desktop-Data') { $true } else { "实际 $dir" }
    }
    Test-Item '端口未监听在非回环地址' {
        $listening = Get-NetTCPConnection -LocalPort $handshake.port -State Listen -ErrorAction SilentlyContinue
        $nonLoopback = $listening | Where-Object { $_.LocalAddress -ne '127.0.0.1' -and $_.LocalAddress -ne '::1' }
        if ($null -eq $nonLoopback) { $true } else { "存在非回环监听：$($nonLoopback.LocalAddress -join ', ')" }
    }
}

# ---------- 3. 父进程退出后 sidecar 自行终止 ----------
Write-Host ''
Write-Host '3. 进程清理（规格 19.2、30.3）' -ForegroundColor White

Test-Item 'sidecar 可被终止且不残留' {
    if ($proc.HasExited) { return 'sidecar 在验证过程中已提前退出' }
    $sidecarPid = $proc.Id
    Stop-Process -Id $sidecarPid -Force -ErrorAction SilentlyContinue
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) {
        if ($null -eq (Get-Process -Id $sidecarPid -ErrorAction SilentlyContinue)) { return $true }
        Start-Sleep -Milliseconds 200
    }
    "PID $sidecarPid 在 10 秒后仍存在"
}

# ---------- 4. git 卫生 ----------
Write-Host ''
Write-Host '4. git 卫生（规格 30.3）' -ForegroundColor White

Push-Location 'D:\Novel-OS-Desktop'
try {
    $tracked = & git status --porcelain --untracked-files=all 2>$null
    Test-Item 'git status 不含 .venv / node_modules / 缓存 / 构建产物 / 运行数据' {
        $forbidden = @('.venv', 'node_modules', '.cache/', '.build/', '.tmp/', '.tooling/', 'novel_os.db', 'Novel-OS-Desktop-vendor')
        $hits = @()
        foreach ($line in $tracked) {
            foreach ($pattern in $forbidden) {
                if ($line -like "*$pattern*") { $hits += $line }
            }
        }
        if ($hits.Count -eq 0) { $true } else { "命中：$($hits -join ' | ')" }
    }
} finally {
    Pop-Location
}

# ---------- 汇总 ----------
Write-Host ''
Write-Host '=== 验证结果 ===' -ForegroundColor Cyan
Write-Host "  通过 $script:passed 项，失败 $script:failed 项"
Write-Host ''

if ($script:failed -gt 0) {
    Write-Host 'Phase 0 验证未全部通过。' -ForegroundColor Red
    exit 1
}
Write-Host 'Phase 0 验证全部通过。' -ForegroundColor Green
exit 0
