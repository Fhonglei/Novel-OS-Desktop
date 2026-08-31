# Novel OS 浏览器模式启动脚本（本机自用）
#
# 用途：一条命令从零到「浏览器里能写小说」——引环境、按需构建前端、
# 起后端、打开浏览器。
#
# 用法（在 PowerShell 里直接跑，不需要先手动引环境）：
#   powershell -NoProfile -ExecutionPolicy Bypass -File D:\Novel-OS-Desktop\scripts\serve-web.ps1
#
# 常用开关：
#   -Rebuild        强制重新构建前端（改了前端代码后用）
#   -NoBrowser      不自动打开浏览器
#   -Port <int>     换端口（默认 8760；换了之后收藏的地址要跟着改）
#
# 停止服务：在本窗口按 Ctrl+C。

[CmdletBinding()]
param(
    [switch]$Rebuild,
    [switch]$NoBrowser,
    [int]$Port = 8760
)

$ErrorActionPreference = 'Stop'

$PROJECT_ROOT = 'D:\Novel-OS-Desktop'
$FRONTEND_DIR = "$PROJECT_ROOT\frontend"
$DIST_DIR     = "$FRONTEND_DIR\dist"

# ---------- 引入环境（点号，规格 25.2） ----------
#
# 必须点号引入：直接执行会让环境变量只在子进程生效，回到本会话就丢了，
# 于是 NOVEL_OS_DATA_DIR 没设上，后端会去找默认目录。
. "$PROJECT_ROOT\scripts\dev-env.ps1"

# 解释器路径必须在**点号引入之后**定义，且不能叫 $PYTHON_EXE。
#
# 踩过一次，现象极具误导性：dev-env.ps1 内部也有一个 `$PYTHON_EXE`，指向
# 系统 Python（它用那个去建虚拟环境）。点号引入是在**当前作用域**执行的，
# 所以那行赋值会把这里的同名变量覆盖掉。于是脚本用系统 Python 起后端，
# 报的是 `TypeError: Router.__init__() got an unexpected keyword argument
# 'on_startup'`——一个看起来像 FastAPI 版本不兼容的错，实际是解释器用错了，
# 系统环境里那套 fastapi/starlette 版本对不上而虚拟环境里是对的。
#
# 用一个专属名字，并且放在引入之后，两重保险。
$VENV_PYTHON = "$PROJECT_ROOT\backend\.venv\Scripts\python.exe"

# 裸写 `python` 同样不行：dev-env.ps1 不把 Python 放进 PATH，而裸 `python`
# 会命中 Windows Store 的占位 stub——退出码 9009，**一行输出都没有**。
# 那个现象看起来像脚本什么都没做，极难联想到解释器没找对。
if (-not (Test-Path -LiteralPath $VENV_PYTHON)) {
    throw "找不到后端虚拟环境的解释器：$VENV_PYTHON`n请先创建虚拟环境并安装依赖：`n  & `$env:NOVEL_OS_PYTHON -m venv $PROJECT_ROOT\backend\.venv`n  & $VENV_PYTHON -m pip install -r $PROJECT_ROOT\backend\requirements.txt"
}

# ---------- 前端构建 ----------
#
# 为什么要判断而不是每次都构建：全量构建要几十秒，而这个脚本是每天要跑的。
# 但也不能一律跳过——「改了前端没重新 build，浏览器看到的还是旧页面」是这条路
# 上最容易困住人的坑（桌面模式那条「改后端要重建 sidecar」在这里的对应物）。
#
# 判据：dist/index.html 比 src/ 与 index.html 里最新的改动还要新，就认为是最新的。
# 只比时间戳，不算内容 hash：够用，且不用为它维护一份清单。
function Test-DistIsFresh {
    $index = "$DIST_DIR\index.html"
    if (-not (Test-Path -LiteralPath $index)) { return $false }
    if (-not (Test-Path -LiteralPath "$DIST_DIR\assets")) { return $false }

    $builtAt = (Get-Item -LiteralPath $index).LastWriteTimeUtc

    $sources = @(Get-ChildItem -LiteralPath "$FRONTEND_DIR\src" -Recurse -File -ErrorAction SilentlyContinue)
    # 这几个文件改了同样要重建：入口 HTML、依赖清单、构建配置。
    foreach ($extra in @("$FRONTEND_DIR\index.html", "$FRONTEND_DIR\package.json", "$FRONTEND_DIR\vite.config.ts")) {
        if (Test-Path -LiteralPath $extra) { $sources += Get-Item -LiteralPath $extra }
    }
    if ($sources.Count -eq 0) { return $false }

    $newest = ($sources | Measure-Object -Property LastWriteTimeUtc -Maximum).Maximum
    return $builtAt -gt $newest
}

if ($Rebuild) {
    Write-Host '强制重新构建前端…' -ForegroundColor Cyan
    $needBuild = $true
} elseif (Test-DistIsFresh) {
    Write-Host '前端构建产物已是最新，跳过构建（要强制重建加 -Rebuild）。' -ForegroundColor DarkGray
    $needBuild = $false
} else {
    Write-Host '检测到前端有改动（或还没构建过），开始构建…' -ForegroundColor Cyan
    $needBuild = $true
}

if ($needBuild) {
    npm --prefix $FRONTEND_DIR run build
    # npm 失败时不要接着起后端：那样浏览器打开的是上一次的旧页面，
    # 而终端里的构建报错已经滚过去了，现象变成「改的东西没生效」。
    if ($LASTEXITCODE -ne 0) {
        throw "前端构建失败（npm 退出码 $LASTEXITCODE）。上面有具体报错，修好再重跑本脚本。"
    }
    Write-Host '前端构建完成。' -ForegroundColor Green
}

# ---------- 起后端 ----------
#
# 在 backend/ 下运行：那里的模块用的是顶层导入（`from api.health import …`），
# 从别的目录起会 ModuleNotFoundError。
Set-Location -LiteralPath "$PROJECT_ROOT\backend"

$webArgs = @('web_main.py', '--port', $Port)
if (-not $NoBrowser) { $webArgs += '--open-browser' }

Write-Host ''
Write-Host "正在启动浏览器模式（端口 $Port）…" -ForegroundColor Cyan

& $VENV_PYTHON @webArgs
$exitCode = $LASTEXITCODE

# 把后端的退出码原样传出去，方便外层判断成败。
# 端口占用、前端产物缺失这类可预期失败都是 1，且后端已经打过中文原因了，
# 这里不再重复一遍。
exit $exitCode
