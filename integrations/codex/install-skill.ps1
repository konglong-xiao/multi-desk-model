#Requires -Version 7.0
[CmdletBinding()]
param([string]$CodexHome = $env:CODEX_HOME)

$ErrorActionPreference = 'Stop'
if (-not $CodexHome) { $CodexHome = Join-Path $env:USERPROFILE '.codex' }
$CodexHome = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CodexHome)
$installation = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$template = Join-Path $PSScriptRoot 'skills/codex-dispatch/SKILL.md'
$text = (Get-Content -LiteralPath $template -Raw -Encoding UTF8).Replace('@MODEL_DESK_ROOT@', $installation)
$target = Join-Path $CodexHome 'skills/codex-dispatch/SKILL.md'
if (Test-Path -LiteralPath $target -PathType Leaf) {
    if ((Get-Content -LiteralPath $target -Raw -Encoding UTF8) -ceq $text) {
        Write-Output "Codex 派发 Skill 已绑定当前工作台：$target"
        return
    }
    throw "该位置已有另一份 codex-dispatch Skill，请先核对安装归属：$target"
}
$directory = Split-Path -Parent $target
New-Item -ItemType Directory -Path $directory -Force | Out-Null
$stream = [IO.File]::Open($target, [IO.FileMode]::CreateNew)
try {
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($text)
    $stream.Write($bytes, 0, $bytes.Length)
} finally {
    $stream.Dispose()
}
Write-Output "Codex 派发 Skill 已安装：$target"
