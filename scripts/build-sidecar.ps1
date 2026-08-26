# 构建 Python sidecar 的可重复入口（Phase 11）。
# 只写入项目既有 .build\sidecar；不读取或打包运行数据、日志或密钥。
[CmdletBinding()]
param(
    [switch]$Clean
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root 'backend\.venv\Scripts\python.exe'
$spec = Join-Path $root 'scripts\novel-os-sidecar.spec'
$buildRoot = Join-Path $root '.build\sidecar'
$workPath = Join-Path $buildRoot 'work'
$distPath = Join-Path $buildRoot 'dist'
$specPath = Join-Path $buildRoot 'spec'

if (-not (Test-Path $python)) {
    throw "Python virtual environment not found: $python"
}
if (-not (Test-Path $spec)) {
    throw "PyInstaller spec not found: $spec"
}
if ($Clean -and (Test-Path $buildRoot)) {
    Remove-Item -Recurse -Force $buildRoot -Confirm:$false
}
New-Item -ItemType Directory -Force -Path $workPath, $distPath, $specPath | Out-Null

# ---------------------------------------------------------------------------
# LiteLLM 的 tiktoken BPE 文件必须在打包前归一化成 LF 换行。
#
# 这一步不是可选的。litellm 1.97.0 的 win_amd64 wheel 把三个 BPE 文件打成了
# CRLF，而 tiktoken（0.8.0–0.14.0 全版本）会校验它们的 SHA-256：失配就先
# os.remove() 再联网下载。litellm 的 default_encoding.py 在**模块导入期**
# 就触发这条路径，所以后果是：
#
#   忘了这一步 → 打出的包能启动、能过全部测试（测试环境有网）
#              → 用户第一次**离线**打开就崩，且第一次尝试已删掉包内文件
#
# 这种缺陷不能靠"记得手动跑"防住，必须由构建链强制。不要删这一段。
# 脚本内部对每个文件断言 SHA-256 等于 tiktoken 硬编码的期望值，
# 失配即非零退出——不要把它改成警告。
# ---------------------------------------------------------------------------
$normalizer = Join-Path $root 'scripts\normalize-litellm-tokenizers.py'
if (-not (Test-Path $normalizer)) {
    throw "LiteLLM tokenizer normalizer not found: $normalizer"
}
& $python $normalizer
if ($LASTEXITCODE -ne 0) {
    throw "LiteLLM tokenizer normalization failed (exit code $LASTEXITCODE). Offline startup would break; refusing to package."
}

& $python -m PyInstaller --noconfirm --clean `
    --workpath $workPath `
    --distpath $distPath `
    $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed (exit code $LASTEXITCODE). See module diagnostics above."
}

$artifact = Join-Path $distPath 'novel-os-sidecar.exe'
if (-not (Test-Path $artifact)) {
    throw "PyInstaller did not produce expected file: $artifact"
}
$hash = (Get-FileHash -Algorithm SHA256 $artifact).Hash.ToLowerInvariant()
$metadata = [ordered]@{
    filename = 'novel-os-sidecar.exe'
    bytes = (Get-Item $artifact).Length
    sha256 = $hash
    python = (& $python --version)
    pyinstaller = (& $python -m PyInstaller --version)
}
$manifestPath = Join-Path $distPath 'sidecar-manifest.json'
$manifestJson = $metadata | ConvertTo-Json
[System.IO.File]::WriteAllText(
    $manifestPath,
    $manifestJson,
    [System.Text.UTF8Encoding]::new($false)
)
Write-Host "Build completed: $artifact"
Write-Host "Size: $($metadata.bytes) bytes"
Write-Host "SHA-256: $hash"
