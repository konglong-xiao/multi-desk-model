#Requires -Version 7.0
[CmdletBinding()]
param([string]$Python)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not $Python) {
    $Python = Join-Path $root 'model-desk-core/venv/Scripts/python.exe'
}
$interpreter = Get-Command $Python -CommandType Application -ErrorAction Stop | Select-Object -First 1
$node = Get-Command node -CommandType Application -ErrorAction Stop | Select-Object -First 1
$tests = Join-Path $root 'model-desk-core/tests'
$previousTestPython = $env:MODEL_DESK_TEST_PYTHON
$pythonTests = @(
    'test_opensource_bootstrap',
    'test_panel_startup',
    'test_brain_gateway',
    'test_dsh',
    'test_desktop_failure_class',
    'test_desktop_reconnect',
    'test_gemini_brain_config',
    'test_task_lessons',
    'test_watch_tasks'
)

Push-Location -LiteralPath $tests
try {
    & $interpreter.Source -B -m unittest @pythonTests
    if ($LASTEXITCODE -ne 0) { throw 'Python 离线回归失败。' }

    $env:MODEL_DESK_TEST_PYTHON = $interpreter.Source
    & $node.Source --test 'test_dsh_account_ui.cjs' 'test_task_status_component.cjs' 'test_dsh_brain_plugin.cjs' 'test_dsh_desktop_executor.cjs'
    if ($LASTEXITCODE -ne 0) { throw 'Node 离线回归失败。' }
}
finally {
    $env:MODEL_DESK_TEST_PYTHON = $previousTestPython
    Pop-Location
}
