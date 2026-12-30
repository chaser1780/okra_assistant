param([switch]$Full, [switch]$BackendOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'common-runtime.ps1')
$python = Resolve-PythonCommand -ProjectRoot $root
$target = Join-Path ([IO.Path]::GetTempPath()) ("okra-check-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $target | Out-Null
Write-Output "Isolated test tree $target"
$inventoryDir = 'docs/refactor_runs/2026-05-agent-memory-refactor'
New-Item -ItemType Directory -Force -Path (Join-Path $target $inventoryDir) | Out-Null
Copy-Item -LiteralPath (Join-Path $root "$inventoryDir/hard_constraints_inventory.md") -Destination (Join-Path $target $inventoryDir)
foreach ($dir in 'scripts','app','tests','references') {
    Copy-Item -LiteralPath (Join-Path $root $dir) -Destination $target -Recurse -Exclude '__pycache__','*.pyc'
}
foreach ($file in 'project.toml','pyproject.toml','requirements.txt','README.md','run_desktop_app.ps1','run_daily_report.ps1','run_nightly_review.ps1') {
    Copy-Item -LiteralPath (Join-Path $root $file) -Destination $target
}
foreach ($file in 'frontend/package.json','frontend/package-lock.json','frontend/src-tauri/tauri.conf.json','frontend/src-tauri/Cargo.toml','frontend/src-tauri/Cargo.lock','uv.lock') {
    $destination = Join-Path $target $file
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $file) -Destination $destination
}
foreach ($dir in 'frontend/src','frontend/src-tauri/src') {
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent (Join-Path $target $dir)) | Out-Null
    Copy-Item -LiteralPath (Join-Path $root $dir) -Destination (Join-Path $target $dir) -Recurse
}
$config = New-Item -ItemType Directory -Path (Join-Path $target 'config')
foreach ($name in 'settings.toml','review.toml','agents.toml','simulation.toml','quant.toml','production.toml','retention.toml','rag.toml','strategy.toml','realtime_valuation.toml','trading_calendar.json','market_overrides.json','historical_replay_trust.json','benchmark_mappings.json') {
    Copy-Item -LiteralPath (Join-Path $root "config/$name") -Destination $config.FullName
}
foreach ($name in 'portfolio','portfolio_definition','watchlist','llm') {
    $ext = if ($name -eq 'llm') { 'toml' } else { 'json' }
    Copy-Item -LiteralPath (Join-Path $root "config/$name.example.$ext") -Destination (Join-Path $config.FullName "$name.$ext")
}
$previousHome = $env:FUND_AGENT_HOME
Push-Location $target
try {
    $env:FUND_AGENT_HOME = $target
    $suite = @('test_release_022','test_release_021','test_decision_portfolio_models','test_build_quant_metrics','test_build_signal_stats','test_build_ablation_report','test_signal_memory','test_quant_shadow_e2e','test_review_excess_gap','test_pipeline_logic','test_desktop_startup','test_web_api_quant','test_quant_metrics','test_quant_stats','test_decision_switch','test_simulation_policy','test_simulation_v2_ledger','test_run_chain_v2_e2e') | ForEach-Object { "tests.$_" }
    if ($Full) { $suite = @('discover','-s','tests','-p','test_*.py') }
    & $python.Exe @($python.Prefix) -B -X utf8 -m unittest @suite
    if ($LASTEXITCODE -ne 0) { throw "Backend failure in $target" }
} finally {
    $env:FUND_AGENT_HOME = $previousHome
    Pop-Location
}
if (-not $BackendOnly) {
    & npm.cmd --prefix (Join-Path $root 'frontend') test
    if ($LASTEXITCODE -ne 0) { throw 'Frontend fixture failure' }
    & npm.cmd --prefix (Join-Path $root 'frontend') run build
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failure' }
}
