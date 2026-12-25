param(
    [switch]$CheckOnly,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = '1'
$projectPath = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectPath '.venv\Scripts\python.exe'
$requiredPython = (Get-Content -LiteralPath (Join-Path $projectPath '.python-version') -Raw).Trim()
$exitCode = 0
$transcribing = $false

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "命令执行失败（退出代码 $LASTEXITCODE）： $Program $($Arguments -join ' ')"
    }
}

function Invoke-WithRetry {
    param([scriptblock]$Action, [int]$Attempts = 3, [int]$DelaySeconds = 2)
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            return & $Action
        } catch {
            if ($attempt -ge $Attempts) { throw }
            Write-Host "网络请求失败（第 $attempt/$Attempts 次），$DelaySeconds 秒后重试…" -ForegroundColor Yellow
            Start-Sleep -Seconds ($DelaySeconds * $attempt)
        }
    }
}

function Get-GitOutput {
    param([string[]]$Arguments)
    $output = & git @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Git 命令执行失败：git $($Arguments -join ' ')"
    }
    return ($output -join "`n").Trim()
}

function Test-ProjectPythonRunning {
    param([string]$TargetPython)
    if (-not (Test-Path -LiteralPath $TargetPython -PathType Leaf)) {
        return $false
    }
    $venvScripts = Split-Path -Parent $TargetPython
    $running = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.ExecutablePath -and (Split-Path -Parent $_.ExecutablePath) -eq $venvScripts) -or
            ($_.CommandLine -and $_.CommandLine.IndexOf($venvScripts, [StringComparison]::OrdinalIgnoreCase) -ge 0)
        })
    if ($running.Count -gt 0) {
        return $true
    }
    # Elevated processes may hide ExecutablePath/CommandLine from a non-elevated caller;
    # probe for an active image lock on python.exe directly.
    try {
        $probe = [IO.File]::Open($TargetPython, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        $probe.Dispose()
        return $false
    } catch [IO.IOException] {
        return $true
    } catch [UnauthorizedAccessException] {
        return $true
    }
}

function Get-ProjectUv {
    $uvPin = (Select-String -LiteralPath (Join-Path $projectPath 'requirements-dev.txt') -Pattern '^uv==').Line
    $uvVersion = ($uvPin -split '==')[1].Trim()
    $toolsRoot = Join-Path $projectPath 'cache\tools'
    $toolFolder = Join-Path $toolsRoot "uv-$uvVersion"
    $uvPath = Join-Path $toolFolder "uv-$uvVersion.data\scripts\uv.exe"
    if (-not (Test-Path -LiteralPath $uvPath -PathType Leaf)) {
        $null = New-Item -ItemType Directory -Path $toolFolder -Force
        $release = Invoke-WithRetry { Invoke-RestMethod -Uri "https://pypi.org/pypi/uv/$uvVersion/json" -TimeoutSec 30 }
        $wheel = $release.urls | Where-Object { $_.filename -like '*-win_amd64.whl' } | Select-Object -First 1
        $archive = Join-Path $toolFolder 'uv.zip'
        try {
            Invoke-WithRetry { Invoke-WebRequest -Uri $wheel.url -OutFile $archive -TimeoutSec 30 }
            if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $wheel.digests.sha256) {
                throw '下载的 uv 安装包未通过 SHA-256 校验。'
            }
            Expand-Archive -LiteralPath $archive -DestinationPath $toolFolder -Force
        } finally {
            if (Test-Path -LiteralPath $archive -PathType Leaf) {
                Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
            }
        }
    }
    if (Test-Path -LiteralPath $toolsRoot -PathType Container) {
        Get-ChildItem -LiteralPath $toolsRoot -Directory -Filter 'uv-*' -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -ne "uv-$uvVersion" } |
            ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
    }
    return $uvPath
}

try {
    Set-Location -LiteralPath $projectPath
    $null = Get-Command git -CommandType Application -ErrorAction Stop
    if ((Get-GitOutput @('rev-parse', '--show-toplevel')).Replace('/', '\') -ne $projectPath) {
        throw '请在 EchoDesk 仓库内运行此脚本。'
    }
    if ((Get-GitOutput @('branch', '--show-current')) -ne 'master') {
        throw '请切换到 master 分支后再更新。'
    }
    $remoteUrl = Get-GitOutput @('remote', 'get-url', 'origin')
    foreach ($requiredFile in @('main.py', 'requirements.txt', 'pyproject.toml')) {
        if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
            throw "缺少必需文件：$requiredFile"
        }
    }
    foreach ($state in @('MERGE_HEAD', 'rebase-merge', 'rebase-apply', 'CHERRY_PICK_HEAD')) {
        $statePath = Get-GitOutput @('rev-parse', '--git-path', $state)
        if (Test-Path -LiteralPath $statePath) {
            throw "请先完成当前 Git 操作：$state"
        }
    }

    Write-Host "项目目录：$projectPath"
    Write-Host "更新来源：$remoteUrl（master）"
    if (Get-GitOutput @('status', '--porcelain')) {
        Write-Host '检测到本地修改。如果更新会覆盖这些修改，Git 将停止更新。' -ForegroundColor Yellow
    }
    if ($CheckOnly) {
        if (Test-Path -LiteralPath $pythonPath) {
            Invoke-Checked $pythonPath @('--version')
        } else {
            Write-Host "更新时将创建 Python $requiredPython 虚拟环境。"
        }
        Write-Host '更新预检通过，本次仅执行检查。' -ForegroundColor Green
        exit 0
    }

    # Do not replace DLLs while this environment is in use (including elevated processes).
    if (Test-ProjectPythonRunning -TargetPython $pythonPath) {
        throw '请先关闭 EchoDesk 和其他正在使用此项目的 Python 进程。'
    }

    $logsDir = Join-Path $projectPath 'logs'
    $null = New-Item -ItemType Directory -Path $logsDir -Force
    $logPath = Join-Path $logsDir ("desktop-update-{0}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
    $null = Start-Transcript -Path $logPath
    $transcribing = $true

    Write-Host "`n[1/4] 正在更新代码和受版本控制的资源…"
    Invoke-Checked git @('fetch', '--prune', '--tags', 'origin')
    # Disable autostash even if globally enabled; never hide or discard local work.
    Invoke-Checked git @('-c', 'merge.autoStash=false', 'merge', '--ff-only', 'refs/remotes/origin/master')
    if (Test-Path -LiteralPath '.gitmodules') {
        Invoke-Checked git @('submodule', 'sync', '--recursive')
        Invoke-Checked git @('submodule', 'update', '--init', '--recursive')
    }
    & git lfs version *> $null
    if ($LASTEXITCODE -eq 0) {
        Invoke-Checked git @('lfs', 'pull', 'origin', 'master')
    } else {
        & git grep --quiet 'filter=lfs' -- '*.gitattributes'
        if ($LASTEXITCODE -eq 0) { throw '此仓库需要 Git LFS，请安装后重试。' }
    }

    Write-Host "`n[2/4] 正在准备项目的 Python 环境…"
    $uvPath = Get-ProjectUv
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $projectPath 'python'
    $requiredPython = (Get-Content -LiteralPath '.python-version' -Raw).Trim()
    if (-not (Test-Path -LiteralPath $pythonPath)) {
        Invoke-Checked $uvPath @('venv', '--python', $requiredPython, '--seed', '--relocatable',
            '--cache-dir', (Join-Path $projectPath 'cache\uv'), (Join-Path $projectPath '.venv'))
    }
    Invoke-Checked $pythonPath @('-c', "import platform, sys; sys.exit(0 if platform.python_version() == '$requiredPython' else '项目需要 Python $requiredPython，请先迁移项目环境。')")

    Write-Host "`n[3/4] 正在安装已锁定版本的运行和开发依赖…"
    Invoke-Checked $pythonPath @('-X', 'utf8', '.github\scripts\install_dependencies.py')
    & $uvPath cache prune --cache-dir (Join-Path $projectPath 'cache\uv') *> $null

    Write-Host "`n[4/4] 正在检查启动模块导入…"
    Invoke-Checked $pythonPath @('-c', "import ok, PySide6; from src.identity import configure_process_identity; from config import config; print('启动模块导入成功：', config['gui_title'])")
    Write-Host "`n更新完成，可通过桌面快捷方式启动 EchoDesk。" -ForegroundColor Green
}
catch {
    $exitCode = 1
    Write-Host "`n更新已停止：$($_.Exception.Message)" -ForegroundColor Red
}
finally {
    if ($transcribing) { $null = Stop-Transcript }
    $logsDir = Join-Path $projectPath 'logs'
    if (Test-Path -LiteralPath $logsDir -PathType Container) {
        Get-ChildItem -LiteralPath $logsDir -File -Filter 'desktop-update-*.log' -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            Select-Object -Skip 10 |
            Remove-Item -Force -ErrorAction SilentlyContinue
    }
}

if (-not $NoPause -and -not $CheckOnly) {
    $null = Read-Host '按回车键关闭窗口'
}
exit $exitCode
