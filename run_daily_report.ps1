$agentHome = $PSScriptRoot
$tempDir = Join-Path $agentHome 'temp'
$logDir = Join-Path $agentHome 'logs\tasks'
New-Item -ItemType Directory -Force -Path $tempDir, $logDir | Out-Null
$env:TEMP = $tempDir
$env:TMP = $tempDir
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPYCACHEPREFIX = (Join-Path $agentHome 'cache\pycache')
$env:PYTHONIOENCODING = 'utf-8'

. (Join-Path $agentHome 'scripts\common-runtime.ps1')

$pythonCommand = Resolve-PythonCommand -ProjectRoot $agentHome
$env:OKRA_PYTHON_EXE = $pythonCommand.Exe
$runner = Join-Path $agentHome 'scripts\run_report_window.py'
$timestamp = Get-Date -Format 'yyyy-MM-dd_HH-mm-ss'
$logPath = Join-Path $logDir ("intraday_" + $timestamp + ".log")
& $pythonCommand.Exe @($pythonCommand.Prefix) -B -X utf8 $runner --agent-home $agentHome --mode intraday 2>&1 | Out-File -FilePath $logPath -Encoding utf8
$exitCode = $LASTEXITCODE
exit $exitCode
