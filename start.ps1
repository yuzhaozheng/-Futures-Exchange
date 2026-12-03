# ETH 监控台一键启动：创建虚拟环境 -> 安装依赖 -> 启动服务 -> 打开浏览器
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$port = 8787
$url = "http://127.0.0.1:$port"

Write-Host ""
Write-Host "  ETH 监控 · 策略台" -ForegroundColor Cyan
Write-Host "  ------------------------------" -ForegroundColor DarkGray

# 端口占用检查
$busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "  端口 $port 已被占用，可能已经开着一个实例。" -ForegroundColor Yellow
    Write-Host "  直接访问：$url" -ForegroundColor Yellow
    Write-Host "  或换端口：python -m uvicorn server.main:app --port 8790"
    Read-Host "  按回车退出"
    exit 1
}

# 找 Python
$python = $null
foreach ($name in @("python", "py")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    Write-Host "  没有找到 Python。请先安装 Python 3.10+ 并勾选 Add to PATH。" -ForegroundColor Red
    Write-Host "  下载：https://www.python.org/downloads/"
    Read-Host "  按回车退出"
    exit 1
}

# 虚拟环境
$venv = Join-Path $PSScriptRoot ".venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) {
    Write-Host "  [1/3] 首次运行，创建虚拟环境..." -ForegroundColor Gray
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $py)) {
        Write-Host "  创建虚拟环境失败，请检查 Python 安装。" -ForegroundColor Red
        Read-Host "  按回车退出"
        exit 1
    }
} else {
    Write-Host "  [1/3] 虚拟环境已就绪" -ForegroundColor Gray
}

# 依赖
Write-Host "  [2/3] 检查依赖（首次会下载几个小包）..." -ForegroundColor Gray
& $py -m pip install --disable-pip-version-check -q -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Host "  依赖安装失败，试试国内镜像：" -ForegroundColor Red
    Write-Host "  .\.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
    Read-Host "  按回车退出"
    exit 1
}

# 启动
Write-Host "  [3/3] 启动中，浏览器会自动打开 $url" -ForegroundColor Gray
Write-Host "  关闭本窗口或按 Ctrl+C 即可停止服务。" -ForegroundColor DarkGray
Write-Host ""

$opener = Start-Job -ScriptBlock {
    param($u)
    Start-Sleep -Seconds 3
    Start-Process $u
} -ArgumentList $url

try {
    & $py -m uvicorn server.main:app --host 127.0.0.1 --port $port
} finally {
    Stop-Job $opener -ErrorAction SilentlyContinue
    Remove-Job $opener -Force -ErrorAction SilentlyContinue
}

Read-Host "  服务已停止，按回车关闭窗口"