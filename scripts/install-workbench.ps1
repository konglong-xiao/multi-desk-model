#Requires -Version 7.0
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pwsh = (Get-Process -Id $PID).Path
$worker = Join-Path $root 'model-desk-core'
$savedPath = Join-Path $worker 'dsh-executable.txt'

function Find-DshExecutable {
    $saved = if (Test-Path -LiteralPath $savedPath -PathType Leaf) {
        (Get-Content -Raw -Encoding UTF8 -LiteralPath $savedPath).Trim()
    }
    $running = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue | Select-Object -First 1
    $onPath = Get-Command 'DeepSeek Harness.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    foreach ($candidate in @($env:MODEL_DESK_DSH_EXE, $saved, $running.Path, $onPath.Source)) {
        if ($candidate -and [IO.Path]::IsPathFullyQualified($candidate) -and
            [IO.Path]::GetFileName($candidate) -ieq 'DeepSeek Harness.exe' -and
            (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Get-Item -LiteralPath $candidate).FullName
        }
    }

    Add-Type -AssemblyName System.Windows.Forms
    $dialog = [Windows.Forms.OpenFileDialog]::new()
    $dialog.Title = '选择 DeepSeek Harness.exe。暂时不用 DSH 可取消'
    $dialog.Filter = 'DeepSeek Harness|DeepSeek Harness.exe'
    try {
        if ($dialog.ShowDialog() -eq [Windows.Forms.DialogResult]::OK -and
            [IO.Path]::GetFileName($dialog.FileName) -ieq 'DeepSeek Harness.exe') {
            return $dialog.FileName
        }
    } finally {
        $dialog.Dispose()
    }
}

try {
    & $pwsh -NoLogo -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'setup.ps1') -RegisterMcp
    if ($LASTEXITCODE -ne 0) { throw '工作台依赖或 Codex MCP 注册失败。' }
    & (Join-Path $root 'integrations/codex/install-skill.ps1')

    $dshExe = Find-DshExecutable
    if ($dshExe) {
        [IO.File]::WriteAllText($savedPath, $dshExe, [Text.UTF8Encoding]::new($false))
        $env:MODEL_DESK_DSH_EXE = $dshExe
        $desktopConfigKey = 'MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG'
        $desktopConfig = $env:MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG
        if (-not $desktopConfig) {
            $desktopConfig = [Environment]::GetEnvironmentVariable($desktopConfigKey, 'User')
        }
        $dshHome = $env:DSH_HOME
        if (-not $dshHome) { $dshHome = [Environment]::GetEnvironmentVariable('DSH_HOME', 'User') }
        if (-not $dshHome) { $dshHome = Join-Path $env:USERPROFILE '.dsh' }
        $dshVersion = (Get-Item -LiteralPath $dshExe).VersionInfo.FileVersion
        $dshRunning = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue
        if (-not $desktopConfig -and -not $dshRunning -and $dshVersion -eq '0.2.2-rc.5' -and
            (Test-Path -LiteralPath (Join-Path $dshHome 'profiles/desktop/package.json') -PathType Leaf)) {
            & (Join-Path $root 'integrations/dsh-desktop-executor/install.ps1') -DshExe $dshExe -DshHome $dshHome
            $desktopConfig = [Environment]::GetEnvironmentVariable($desktopConfigKey, 'User')
            if (-not $desktopConfig) { throw 'DSH 桌面通道未生成连接配置。' }
            $env:DSH_HOME = $dshHome
        }
        if ($desktopConfig -and (Test-Path -LiteralPath $desktopConfig -PathType Leaf)) {
            $env:MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG = $desktopConfig
            if (-not $dshRunning) { Start-Process -FilePath $dshExe }
        }
    }

    & (Join-Path $root '打开模型工作台.ps1')
    Write-Host '安装完成。首次使用时在面板选择项目和模型，然后打开新的 Codex 会话。'
    exit 0
} catch {
    Write-Error "工作台安装失败：$($_.Exception.Message)" -ErrorAction Continue
    exit 1
}
