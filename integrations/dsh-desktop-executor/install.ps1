#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$DshExe,
    [Parameter(Mandatory)][string]$DshHome,
    [ValidateRange(1024, 65535)][int]$Port = 18765
)

$ErrorActionPreference = 'Stop'
$installation = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$executable = (Resolve-Path -LiteralPath $DshExe).Path
$dshProfileHome = (Resolve-Path -LiteralPath $DshHome).Path
$manifest = Join-Path $dshProfileHome 'profiles/desktop/package.json'
$configurationKey = 'MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG'
$package = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'package.json') -Raw | ConvertFrom-Json
$npm = Get-Command 'npm.cmd' -CommandType Application -ErrorAction Stop | Select-Object -First 1

if (Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($executable)) -ErrorAction SilentlyContinue) {
    throw '请等当前任务结束并完全退出 DSH 后再安装。'
}
if ([Environment]::GetEnvironmentVariable($configurationKey, 'User') -or $env:MODEL_DESK_DSH_DESKTOP_EXECUTOR_CONFIG) {
    throw '当前用户已有 DSH 桌面执行配置，请先确认现有安装归属。'
}
if (-not (Test-Path -LiteralPath (Join-Path $installation 'model-desk-core/run_dsh_desktop.py') -PathType Leaf)) {
    throw '工作台源码不完整。'
}
$asar = Join-Path (Split-Path -Parent $executable) 'resources/app.asar'
if (-not (Test-Path -LiteralPath $asar -PathType Leaf)) { throw '找不到 DSH 桌面应用资源。' }
$cli = Join-Path $asar 'dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'
$before = Get-Content -Raw -LiteralPath $manifest | ConvertFrom-Json
$bundles = @($before.dsh.profile.bundles)
if ($bundles -contains $package.name) { throw 'DSH 桌面配置已注册同名插件。' }
if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains $Port) {
    throw "端口 $Port 已有进程监听，请用 -Port 指定空闲端口。"
}

$receipt = Join-Path $dshProfileHome ('model-desk-executor-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $receipt | Out-Null
$profile = Split-Path -Parent $manifest
foreach ($name in @('package.json', 'pnpm-lock.yaml', 'cordis.patch.yml')) {
    $file = Join-Path $profile $name
    if (Test-Path -LiteralPath $file -PathType Leaf) {
        Copy-Item -LiteralPath $file -Destination $receipt
    }
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $npm.Source pack --ignore-scripts --pack-destination $receipt
    if ($LASTEXITCODE -ne 0) { throw 'DSH 桌面插件打包失败。' }
} finally {
    Pop-Location
}
$archive = Join-Path $receipt ($package.name + '-' + $package.version + '.tgz')
if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) { throw '找不到插件包。' }

$previousHome = $env:DSH_HOME
$previousNode = $env:ELECTRON_RUN_AS_NODE
try {
    $env:DSH_HOME = $dshProfileHome
    $env:ELECTRON_RUN_AS_NODE = '1'
    & $executable --expose-internals $cli plugin --profile desktop add $archive --config.ignore-scripts=true --config.auto-install-peers=false --config.offline=true
    if ($LASTEXITCODE -ne 0) { throw "DSH 插件安装失败，桌面配置备份位于 $receipt" }
} finally {
    $env:DSH_HOME = $previousHome
    $env:ELECTRON_RUN_AS_NODE = $previousNode
}
$after = Get-Content -Raw -LiteralPath $manifest | ConvertFrom-Json
$remaining = @($after.dsh.profile.bundles | Where-Object { $_ -ne $package.name })
if (@($after.dsh.profile.bundles | Where-Object { $_ -eq $package.name }).Count -ne 1 -or
    ($remaining -join [Environment]::NewLine) -cne ($bundles -join [Environment]::NewLine)) {
    throw "DSH 桌面插件登记核对失败，桌面配置备份位于 $receipt"
}
$connection = Join-Path $receipt 'connection.json'
$config = @{
    schema = 1
    port = $Port
    token = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
    installation = $installation
}
[IO.File]::WriteAllText($connection, ($config | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
[Environment]::SetEnvironmentVariable($configurationKey, $connection, 'User')
Write-Output "DSH 桌面执行端已注册。安装资料保存在 $receipt"
