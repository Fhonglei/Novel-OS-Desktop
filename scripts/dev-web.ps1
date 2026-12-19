# Novel OS 浏览器模式联调脚本（HMR，本机自用）
#
# 与 serve-web.ps1 的分工：那条是「日常写作」（构建产物 + 固定地址 8760），
# 这条是「改前端代码」——vite dev server 提供热更新，改一行样式立刻可见，
# 不再需要整包 npm run build。后端仍是同一个 web_main.py。
#
# 令牌怎么走：本脚本生成一次性令牌放进环境变量 NOVEL_OS_DEV_TOKEN，
# 后端用 --token-env 从中取，vite 代理把它注进每个转发请求。
# 令牌从头到尾不进浏览器（比生产注入更强），也不打印、不落盘。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\dev-web.ps1
#
# 打开的地址是 http://127.0.0.1:5183（vite），不是 8760。
# 停止：在本窗口按 Ctrl+C，脚本会顺带结束后台的后端进程。

[CmdletBinding()]
param(
    [int]$BackendPort = 8760,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'

$PROJECT_ROOT = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$FRONTEND_DIR = Join-Path $PROJECT_ROOT 'frontend'

# 必须点号引入（规格 25.2）：直接执行的话环境变量只在子进程生效。
. (Join-Path $PROJECT_ROOT 'scripts\dev-env.ps1')

# 解释器路径必须在点号引入之后定义、且不能叫 $PYTHON_EXE——
# dev-env.ps1 里有同名变量会把它覆盖成系统 Python。教训见 serve-web.ps1。
$VENV_PYTHON = "$PROJECT_ROOT\backend\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VENV_PYTHON)) {
    throw "找不到后端虚拟环境的解释器：$VENV_PYTHON`n请用 Python 3.13 创建 backend\.venv，并安装 backend\requirements.txt 中的依赖。"
}

# ---------- 一次性联调令牌 ----------
#
# 32 字节随机数转 base64 再去掉 URL 不友好字符，熵量与后端
# generate_launch_token 同级。只进环境变量：后端与 vite 都从本进程继承。
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$tokenBytes = New-Object byte[] 32
$rng.GetBytes($tokenBytes)
$env:NOVEL_OS_DEV_TOKEN = ([Convert]::ToBase64String($tokenBytes)) -replace '[+/=]', ''

# ---------- 起后端（后台） ----------
#
# -NoNewWindow 让后端日志与 vite 输出混在本窗口——联调时两边的报错都要看，
# 分窗口反而漏。后端自己的启动横幅会打出 8760 的地址，忽略它，
# 联调入口是下面 vite 的 5183。
Set-Location -LiteralPath "$PROJECT_ROOT\backend"
$backend = Start-Process -FilePath $VENV_PYTHON `
    -ArgumentList @('web_main.py', '--port', $BackendPort, '--token-env', 'NOVEL_OS_DEV_TOKEN') `
    -NoNewWindow -PassThru

Write-Host ''
Write-Host "后端已在后台启动（端口 $BackendPort，PID $($backend.Id)）。" -ForegroundColor DarkGray
Write-Host "联调入口：http://127.0.0.1:5183 （vite 热更新）" -ForegroundColor Cyan
Write-Host ''

if (-not $NoBrowser) {
    Start-Process "http://127.0.0.1:5183"
}

# ---------- 起 vite（前台，Ctrl+C 从这里退出） ----------
try {
    npm --prefix $FRONTEND_DIR run dev
} finally {
    # vite 退出（含 Ctrl+C）后把后端也带走，不留孤儿进程占着 8760——
    # 下次启动会撞「端口被自己占用」，报错还指向别处。
    if ($backend -and -not $backend.HasExited) {
        Stop-Process -Id $backend.Id -Force -ErrorAction SilentlyContinue
        Write-Host "已结束后台后端进程（PID $($backend.Id)）。" -ForegroundColor DarkGray
    }
    $env:NOVEL_OS_DEV_TOKEN = $null
}
