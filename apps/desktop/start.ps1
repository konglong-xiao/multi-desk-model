#Requires -Version 7.0
[CmdletBinding()]
param(
    [string]$Project,
    [ValidateRange(1, 65535)][int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $root 'model-desk-core/venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw '请先在仓库根目录运行 setup.ps1。'
}
& $python -c 'import webview'
if ($LASTEXITCODE -ne 0) {
    throw '缺少桌面依赖。请参照根目录 README.md 安装 apps/desktop/requirements.txt。'
}

$desktopArguments = @('--port', [string]$Port)
if ($Project) {
    $desktopArguments += @('--project', $Project)
}
& $python (Join-Path $PSScriptRoot 'main.py') @desktopArguments
exit $LASTEXITCODE
