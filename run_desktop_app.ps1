$script:rebuildRequested = $false
$script:autoRebuildWhenChanged = $false
foreach ($arg in $args) {
    if ($arg -eq '-Rebuild' -or $arg -eq '--rebuild') {
        $script:rebuildRequested = $true
    }
    if ($arg -eq '-AutoRebuildWhenChanged' -or $arg -eq '--auto-rebuild-when-changed') {
        $script:autoRebuildWhenChanged = $true
    }
}
if ($env:OKRA_DESKTOP_REBUILD -in @('1', 'true', 'TRUE', 'yes', 'YES')) {
    $script:rebuildRequested = $true
}
if ($env:OKRA_DESKTOP_AUTO_REBUILD -in @('1', 'true', 'TRUE', 'yes', 'YES')) {
    $script:autoRebuildWhenChanged = $true
}

$desktopMode = if ($env:OKRA_DESKTOP_MODE) { $env:OKRA_DESKTOP_MODE.Trim().ToLowerInvariant() } else { 'local' }
if ($desktopMode -notin @('local', 'remote')) {
    throw 'OKRA_DESKTOP_MODE must be local or remote.'
}
$env:OKRA_DESKTOP_MODE = $desktopMode
$env:VITE_OKRA_DESKTOP_MODE = $desktopMode

$localApiHost = if ($env:OKRA_LOCAL_API_HOST) { $env:OKRA_LOCAL_API_HOST.Trim() } else { '127.0.0.1' }
$localApiPort = if ($env:OKRA_LOCAL_API_PORT) { $env:OKRA_LOCAL_API_PORT.Trim() } else { '8765' }
if ($localApiPort -notmatch '^\d+$' -or [int]$localApiPort -lt 1 -or [int]$localApiPort -gt 65535) {
    throw 'OKRA_LOCAL_API_PORT must be an integer between 1 and 65535.'
}
$localApiBase = "http://${localApiHost}:${localApiPort}"
$remoteApiBase = ''
if ($desktopMode -eq 'remote') {
    $remoteApiBase = if ($env:OKRA_REMOTE_API_BASE) { $env:OKRA_REMOTE_API_BASE.Trim() } elseif ($env:VITE_OKRA_API_BASE) { $env:VITE_OKRA_API_BASE.Trim() } else { '' }
    $parsedRemoteApiBase = $null
    if (-not [Uri]::TryCreate($remoteApiBase, [UriKind]::Absolute, [ref]$parsedRemoteApiBase) -or $parsedRemoteApiBase.Scheme -notin @('http', 'https')) {
        throw 'Remote mode requires an absolute HTTP(S) OKRA_REMOTE_API_BASE or VITE_OKRA_API_BASE.'
    }
    $env:OKRA_REMOTE_API_BASE = $remoteApiBase.TrimEnd('/')
    $env:VITE_OKRA_API_BASE = $env:OKRA_REMOTE_API_BASE
} else {
    $env:OKRA_LOCAL_API_HOST = $localApiHost
    $env:OKRA_LOCAL_API_PORT = $localApiPort
    $env:OKRA_LOCAL_API_BASE = $localApiBase
    $env:VITE_OKRA_API_BASE = $localApiBase
}

function Get-SafeApiBase {
    param([string]$ApiBase)

    $parsed = $null
    if ([Uri]::TryCreate($ApiBase, [UriKind]::Absolute, [ref]$parsed)) {
        $path = $parsed.AbsolutePath.TrimEnd('/')
        return "$($parsed.Scheme)://$($parsed.Authority)$path"
    }
    return ($ApiBase -split '[?#]', 2)[0]
}

$agentHome = $PSScriptRoot
$webApiPath = Join-Path $agentHome 'app\web_api.py'
$frontendDir = Join-Path $agentHome 'frontend'
$tempDir = Join-Path $agentHome 'temp'
$cacheDir = Join-Path $agentHome 'cache\pycache'
$logDir = Join-Path $agentHome 'logs\desktop'
New-Item -ItemType Directory -Force -Path $tempDir, $cacheDir, $logDir | Out-Null
$env:FUND_AGENT_HOME = $agentHome
$env:TEMP = $tempDir
$env:TMP = $tempDir
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPYCACHEPREFIX = $cacheDir
$env:PYTHONIOENCODING = 'utf-8'
$projectCargoBin = Join-Path $agentHome 'tools\cargo\bin'
if ((Test-Path $projectCargoBin) -and ($env:Path -notlike "*$projectCargoBin*")) {
    $env:Path = "$projectCargoBin;$env:Path"
}

. (Join-Path $agentHome 'scripts\common-runtime.ps1')

$timestamp = Get-Date -Format 'yyyy-MM-dd_HH-mm-ss'
$logPath = Join-Path $logDir ("desktop_" + $timestamp + ".log")
$workbenchExe = Join-Path $frontendDir 'src-tauri\target\release\okra-workbench.exe'
if ($desktopMode -eq 'remote') {
    $diagnosticApiInput = $remoteApiBase
} else {
    $diagnosticApiInput = $localApiBase
}
$diagnosticApiBase = Get-SafeApiBase $diagnosticApiInput
"OKRA desktop mode=$desktopMode api_base=$diagnosticApiBase" | Tee-Object -FilePath $logPath

function Show-DesktopError {
    param([string]$Message)
    try {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show($Message, 'OKRA 启动失败', 'OK', 'Error') | Out-Null
    } catch {
        # 快捷方式可能运行在无交互桌面；日志仍是可见的失败证据。
    }
}

$pythonCommand = $null
if ($desktopMode -eq 'local') {
    try {
        $pythonCommand = Resolve-PythonCommand -ProjectRoot $agentHome
    } catch {
        $message = "无法找到 OKRA 的 Python 运行环境：$($_.Exception.Message)"
        $message | Tee-Object -FilePath $logPath -Append
        Show-DesktopError $message
        exit 1
    }
    $env:OKRA_PYTHON_EXE = $pythonCommand.Exe
    try {
        $pythonVersionOutput = (& $pythonCommand.Exe @($pythonCommand.Prefix) --version 2>&1 | Out-String).Trim()
        $pythonVersionExit = $LASTEXITCODE
    } catch {
        $pythonVersionOutput = $_.Exception.Message
        $pythonVersionExit = 1
    }
    "Local Python runtime: $pythonVersionOutput" | Tee-Object -FilePath $logPath -Append
    $versionMatch = [regex]::Match($pythonVersionOutput, 'Python\s+(\d+)\.(\d+)')
    $versionOk = $versionMatch.Success -and ([int]$versionMatch.Groups[1].Value -gt 3 -or ([int]$versionMatch.Groups[1].Value -eq 3 -and [int]$versionMatch.Groups[2].Value -ge 11))
    if ($pythonVersionExit -ne 0 -or -not $versionOk) {
        $message = "OKRA 需要 Python 3.11 或更高版本，当前运行环境为：$pythonVersionOutput"
        $message | Tee-Object -FilePath $logPath -Append
        Show-DesktopError $message
        exit 1
    }
}

$npmCommand = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $npmCommand) {
    $npmCommand = Get-Command npm -ErrorAction SilentlyContinue
}
if (-not (Test-Path $frontendDir)) {
    $message = "找不到桌面前端目录：$frontendDir"
    $message | Tee-Object -FilePath $logPath -Append
    Show-DesktopError $message
    exit 1
}
if (-not $npmCommand) {
    if ((Test-Path $workbenchExe) -and -not $script:rebuildRequested) {
        "Node/npm is unavailable; using existing OKRA Workbench executable: $workbenchExe" | Tee-Object -FilePath $logPath -Append
    } else {
        $message = "找不到 Node.js/npm，无法构建桌面端。请安装 Node.js，或去掉 -Rebuild 使用已有 exe。"
        $message | Tee-Object -FilePath $logPath -Append
        Show-DesktopError $message
        exit 1
    }
}

$apiLogPath = Join-Path $logDir ("web_api_" + $timestamp + ".log")
$apiErrPath = Join-Path $logDir ("web_api_" + $timestamp + ".err.log")
$frontendLogPath = Join-Path $logDir ("frontend_" + $timestamp + ".log")
$frontendErrPath = Join-Path $logDir ("frontend_" + $timestamp + ".err.log")

if ($desktopMode -eq 'local') {
    $preflightScript = Join-Path $agentHome 'scripts\preflight_check.py'
    $preflightLogPath = Join-Path $logDir ("preflight_" + $timestamp + ".log")
    "Running local desktop preflight (LLM probe skipped)." | Tee-Object -FilePath $logPath -Append
    & $pythonCommand.Exe @($pythonCommand.Prefix) -B -X utf8 $preflightScript --agent-home $agentHome --scope desktop --skip-llm-probe 2>&1 | Out-File -FilePath $preflightLogPath -Encoding utf8
    $preflightExit = $LASTEXITCODE
    if ($preflightExit -ne 0) {
        $message = "桌面启动预检失败（退出码 $preflightExit），已阻止本地 API 启动。详情：$preflightLogPath"
        $message | Tee-Object -FilePath $logPath -Append
        Show-DesktopError $message
        exit $preflightExit
    }
    "Desktop preflight passed. See $preflightLogPath" | Tee-Object -FilePath $logPath -Append

    $retentionScript = Join-Path $agentHome 'scripts\cleanup_retention.py'
    if ($env:OKRA_DESKTOP_SMOKE -eq '1') {
        "Smoke check: daily maintenance skipped." | Tee-Object -FilePath $logPath -Append
    } elseif (Test-Path $retentionScript) {
        $retentionLogPath = Join-Path $logDir ("retention_" + $timestamp + ".log")
        $retentionErrPath = Join-Path $logDir ("retention_" + $timestamp + ".err.log")
        $retentionArgs = @($pythonCommand.Prefix) + @('-B', '-X', 'utf8', $retentionScript, '--agent-home', $agentHome, '--daily-maintenance')
        $retentionArgumentLine = ($retentionArgs | ForEach-Object { '"' + ([string]$_).Replace('"', '\"') + '"' }) -join ' '
        try {
            $retentionProcess = Start-Process -FilePath $pythonCommand.Exe -ArgumentList $retentionArgumentLine -WorkingDirectory $agentHome -WindowStyle Hidden -RedirectStandardOutput $retentionLogPath -RedirectStandardError $retentionErrPath -PassThru
            "Daily retention maintenance started in the background (PID $($retentionProcess.Id))." | Tee-Object -FilePath $logPath -Append
        } catch {
            "Unable to start daily retention maintenance: $($_.Exception.Message)" | Tee-Object -FilePath $logPath -Append
        }
    } else {
        "Daily retention maintenance is unavailable: $retentionScript was not found." | Tee-Object -FilePath $logPath -Append
    }
} else {
    "Remote mode selected; local Python preflight and retention maintenance are skipped." | Tee-Object -FilePath $logPath -Append
}

function Test-WorkbenchNeedsBuild {
    param(
        [string]$FrontendRoot,
        [string]$ExecutablePath
    )

    if (-not (Test-Path $ExecutablePath)) {
        return $true
    }

    $installed = Get-Item -LiteralPath $ExecutablePath
    $expected = (Get-Content -LiteralPath (Join-Path $FrontendRoot 'src-tauri\tauri.conf.json') -Encoding UTF8 -Raw | ConvertFrom-Json).version
    if ($expected -and $installed.VersionInfo.ProductVersion -ne $expected) {
        "Desktop version changed: $($installed.VersionInfo.ProductVersion) -> $expected" | Tee-Object -FilePath $logPath -Append | Out-Null
        return $true
    }
    $exeTime = $installed.LastWriteTimeUtc
    $sourcePaths = @(
        (Join-Path $FrontendRoot 'public'),
        (Join-Path $FrontendRoot 'src-tauri\Cargo.lock'),
        (Join-Path $FrontendRoot 'src'),
        (Join-Path $FrontendRoot 'src-tauri\src'),
        (Join-Path $FrontendRoot 'src-tauri\icons'),
        (Join-Path $FrontendRoot 'src-tauri\Cargo.toml'),
        (Join-Path $FrontendRoot 'src-tauri\build.rs'),
        (Join-Path $FrontendRoot 'src-tauri\tauri.conf.json'),
        (Join-Path $FrontendRoot 'package.json'),
        (Join-Path $FrontendRoot 'package-lock.json'),
        (Join-Path $FrontendRoot 'index.html'),
        (Join-Path $FrontendRoot 'tsconfig.json'),
        (Join-Path $FrontendRoot 'vite.config.ts'),
        (Join-Path $FrontendRoot 'tailwind.config.js'),
        (Join-Path $FrontendRoot 'postcss.config.js')
    )

    foreach ($path in $sourcePaths) {
        if (-not (Test-Path $path)) {
            continue
        }
        $item = Get-Item $path
        if ($item.PSIsContainer) {
            $newer = Get-ChildItem $path -Recurse -File -ErrorAction SilentlyContinue |
                Where-Object { $_.FullName -notlike '*\target\*' -and $_.LastWriteTimeUtc -gt $exeTime } |
                Select-Object -First 1
            if ($newer) {
                return $true
            }
        } elseif ($item.LastWriteTimeUtc -gt $exeTime) {
            return $true
        }
    }

    return $false
}

function Get-LatestWorkbenchSourceTime {
    param([string]$FrontendRoot)

    $latest = $null
    $sourcePaths = @(
        (Join-Path $FrontendRoot 'public'),
        (Join-Path $FrontendRoot 'src-tauri\Cargo.lock'),
        (Join-Path $FrontendRoot 'src'),
        (Join-Path $FrontendRoot 'src-tauri\src'),
        (Join-Path $FrontendRoot 'src-tauri\icons'),
        (Join-Path $FrontendRoot 'src-tauri\Cargo.toml'),
        (Join-Path $FrontendRoot 'src-tauri\build.rs'),
        (Join-Path $FrontendRoot 'src-tauri\tauri.conf.json'),
        (Join-Path $FrontendRoot 'package.json'),
        (Join-Path $FrontendRoot 'package-lock.json'),
        (Join-Path $FrontendRoot 'index.html'),
        (Join-Path $FrontendRoot 'tsconfig.json'),
        (Join-Path $FrontendRoot 'vite.config.ts'),
        (Join-Path $FrontendRoot 'tailwind.config.js'),
        (Join-Path $FrontendRoot 'postcss.config.js')
    )
    foreach ($path in $sourcePaths) {
        if (-not (Test-Path $path)) { continue }
        $item = Get-Item $path
        $items = if ($item.PSIsContainer) {
            Get-ChildItem $path -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notlike '*\target\*' }
        } else {
            @($item)
        }
        foreach ($candidate in $items) {
            if ($null -eq $latest -or $candidate.LastWriteTimeUtc -gt $latest) {
                $latest = $candidate.LastWriteTimeUtc
            }
        }
    }
    return $latest
}

function Get-ProcessExitCode {
    param([System.Diagnostics.Process]$Process)

    Wait-Process -Id $Process.Id
    $Process.Refresh()
    if ($null -eq $Process.ExitCode) {
        return 0
    }
    return [int]$Process.ExitCode
}

function Get-ProcessUsingPath {
    param([string]$ExecutablePath)

    $resolved = $null
    try {
        $resolved = (Resolve-Path $ExecutablePath -ErrorAction Stop).Path
    } catch {
        return $null
    }
    return Get-Process -ErrorAction SilentlyContinue | Where-Object {
        try {
            $_.Path -and ([string]::Equals($_.Path, $resolved, [System.StringComparison]::OrdinalIgnoreCase))
        } catch {
            $false
        }
    } | Select-Object -First 1
}

function Stop-ExistingDesktopHelpers {
    $viteEntry = Join-Path $frontendDir 'node_modules\vite\bin\vite.js'
    $apiPattern = [regex]::Escape($webApiPath)
    $vitePattern = [regex]::Escape($viteEntry)
    Get-CimInstance Win32_Process | Where-Object {
        $commandLine = [string]$_.CommandLine
        if (-not $commandLine) { return $false }
        $apiArgument = $commandLine -match "(?i)(?:`"$apiPattern`"|(?<!\S)$apiPattern(?=\s|$))"
        $viteArgument = $commandLine -match "(?i)(?:`"$vitePattern`"|(?<!\S)$vitePattern(?=\s|$))"
        ($_.Name -match '^(?i:pythonw?\.exe)$' -and $apiArgument) -or
            ($_.Name -match '^(?i:node\.exe)$' -and $viteArgument)
    } | ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

function Test-OkraApi {
    try {
        $response = Invoke-WebRequest -Uri "$localApiBase/api/health" -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -ne 200) {
            return $false
        }
        $payload = $response.Content | ConvertFrom-Json
        if ($payload.ok -and $payload.data.app -eq 'okra-assistant') {
            return $true
        }
        return $false
    } catch {
        return $false
    }
}

function Wait-OkraApi {
    param([int]$Attempts = 20)

    for ($i = 0; $i -lt $Attempts; $i++) {
        if (Test-OkraApi) {
            return $true
        }
        Start-Sleep -Milliseconds 250
    }
    return $false
}

function Start-ManagedOkraApi {
    if ($desktopMode -ne 'local') {
        throw 'Local OKRA API cannot be started in remote desktop mode.'
    }
    Stop-ExistingDesktopHelpers
    $apiArgs = @($pythonCommand.Prefix) + @('-B', '-X', 'utf8', $webApiPath, '--home', $agentHome, '--host', $localApiHost, '--port', $localApiPort)
    $process = Start-Process -FilePath $pythonCommand.Exe -ArgumentList $apiArgs -WorkingDirectory $agentHome -WindowStyle Hidden -RedirectStandardOutput $apiLogPath -RedirectStandardError $apiErrPath -PassThru
    if (-not (Wait-OkraApi)) {
        "OKRA web API did not become healthy. See $apiErrPath" | Tee-Object -FilePath $logPath -Append
    }
    return $process
}

function Ensure-ApiForRunningWorkbench {
    if (Test-OkraApi) {
        "Existing OKRA web API is healthy; preserving it for the running Workbench." | Tee-Object -FilePath $logPath -Append
        return $null
    }
    "Running Workbench found but OKRA web API is unavailable; starting a replacement API." | Tee-Object -FilePath $logPath -Append
    return Start-ManagedOkraApi
}

$cargoCommand = Get-Command cargo -ErrorAction SilentlyContinue
$frontendExit = 1
$apiProcess = $null

if ($npmCommand -and -not (Test-Path (Join-Path $frontendDir 'node_modules'))) {
    Push-Location $frontendDir
    & $npmCommand.Source ci 2>&1 | Out-File -FilePath $frontendLogPath -Encoding utf8
    $installExit = $LASTEXITCODE
    Pop-Location
    if ($installExit -ne 0) {
        $message = "前端依赖安装失败（退出码 $installExit），详情：$frontendLogPath"
        $message | Tee-Object -FilePath $logPath -Append
        Show-DesktopError $message
        exit $installExit
    }
}

try {
    Push-Location $frontendDir
    if ($cargoCommand -or (Test-Path $workbenchExe)) {
        $needsBuild = $script:rebuildRequested -or (-not (Test-Path $workbenchExe))
        $buildBlocked = $false
        if ($needsBuild -and -not $cargoCommand) {
            $message = "当前桌面 exe 不存在或被要求重建，但找不到 Cargo。请安装 Rust/Cargo 后重试。"
            $message | Tee-Object -FilePath $logPath -Append
            Show-DesktopError $message
            $buildBlocked = $true
            $frontendExit = 1
        }
        if (-not $buildBlocked -and -not $needsBuild -and $script:autoRebuildWhenChanged) {
            if ($cargoCommand -and $npmCommand) {
                $needsBuild = Test-WorkbenchNeedsBuild -FrontendRoot $frontendDir -ExecutablePath $workbenchExe
            } else {
                "Build tools unavailable; using existing executable." | Tee-Object -FilePath $logPath -Append
            }
        }
        $runningWorkbench = if (Test-Path $workbenchExe) { Get-ProcessUsingPath -ExecutablePath $workbenchExe } else { $null }
        if (-not $buildBlocked -and $needsBuild -and $runningWorkbench -and -not $script:rebuildRequested) {
            "OKRA Workbench is already running (PID $($runningWorkbench.Id)); skipping rebuild of locked executable." | Tee-Object -FilePath $logPath -Append
            "Close the running app and use .\run_desktop_app.ps1 -Rebuild to force a rebuild." | Tee-Object -FilePath $logPath -Append
            $needsBuild = $false
        }
        if ($buildBlocked) {
            $frontendExit = 1
        } elseif ($needsBuild -and $cargoCommand) {
            "Building OKRA Workbench..." | Tee-Object -FilePath $logPath -Append
            $cargoLogPath = Join-Path $logDir ("tauri_" + $timestamp + ".log")
            $cargoErrPath = Join-Path $logDir ("tauri_" + $timestamp + ".err.log")
            $tauriProcess = Start-Process -FilePath $npmCommand.Source -ArgumentList @('run', 'tauri', '--', 'build', '--no-bundle') -WorkingDirectory $frontendDir -WindowStyle Hidden -RedirectStandardOutput $cargoLogPath -RedirectStandardError $cargoErrPath -PassThru
            $frontendExit = Get-ProcessExitCode -Process $tauriProcess
            if ($frontendExit -ne 0) {
                Show-DesktopError "OKRA 桌面更新失败，请查看 $cargoErrPath 和 $cargoLogPath"
            }
        } else {
            "Using existing OKRA Workbench executable: $workbenchExe" | Tee-Object -FilePath $logPath -Append
            if (-not $script:autoRebuildWhenChanged) {
                if (Test-WorkbenchNeedsBuild -FrontendRoot $frontendDir -ExecutablePath $workbenchExe) {
                    $warning = "OKRA 源码文件晚于当前桌面程序，当前启动将继续使用旧版 exe。请关闭应用后运行 .\run_desktop_app.ps1 -Rebuild 更新。"
                    $exeTimestamp = (Get-Item $workbenchExe).LastWriteTimeUtc.ToString('o')
                    $sourceTimestamp = Get-LatestWorkbenchSourceTime -FrontendRoot $frontendDir
                    "Desktop executable is stale: source_utc=$($sourceTimestamp.ToString('o')) exe_utc=$exeTimestamp" | Tee-Object -FilePath $logPath -Append
                    $warning | Tee-Object -FilePath $logPath -Append
                    try {
                        Add-Type -AssemblyName PresentationFramework
                        [System.Windows.MessageBox]::Show($warning, 'OKRA Workbench', 'OK', 'Warning') | Out-Null
                    } catch {
                        # The log remains available when no interactive desktop is attached.
                    }
                } else {
                    "Source freshness scan passed. Use .\run_desktop_app.ps1 -Rebuild to force a rebuild." | Tee-Object -FilePath $logPath -Append
                }
            } else {
                "Source freshness scan passed. Use .\run_desktop_app.ps1 -Rebuild to force a rebuild." | Tee-Object -FilePath $logPath -Append
            }
            $frontendExit = 0
        }

        if ($frontendExit -eq 0) {
            if ($runningWorkbench -and -not $script:rebuildRequested) {
                if ($desktopMode -eq 'remote') {
                    "OKRA Workbench is already running (PID $($runningWorkbench.Id)). Close it before switching to remote mode." | Tee-Object -FilePath $logPath -Append
                    $frontendExit = 1
                } else {
                    $apiProcess = Ensure-ApiForRunningWorkbench
                    "OKRA Workbench is already running (PID $($runningWorkbench.Id)); leaving the current window in place." | Tee-Object -FilePath $logPath -Append
                    Wait-Process -Id $runningWorkbench.Id
                    $frontendExit = 0
                }
            } elseif (Test-Path $workbenchExe) {
                if ($desktopMode -eq 'remote') {
                    "Remote mode selected; local Python backend will not be started." | Tee-Object -FilePath $logPath -Append
                } else {
                    "Local mode selected; Tauri will start and manage the Python backend." | Tee-Object -FilePath $logPath -Append
                }
                $appProcess = Start-Process -FilePath $workbenchExe -WorkingDirectory $agentHome -PassThru
                $desktopVersion = (Get-Item -LiteralPath $workbenchExe).VersionInfo.ProductVersion
                "Workbench launched version=$desktopVersion pid=$($appProcess.Id) path=$workbenchExe" | Tee-Object -FilePath $logPath -Append
                Wait-Process -Id $appProcess.Id
                $frontendExit = $appProcess.ExitCode
            } else {
                # "Tauri executable not found: legacy diagnostic marker retained for script compatibility."
                $message = "找不到桌面程序 exe：$workbenchExe (Tauri executable not found: $workbenchExe)"
                $message | Tee-Object -FilePath $logPath -Append
                Show-DesktopError $message
                $frontendExit = 1
            }
        }
    } else {
        if ($desktopMode -eq 'local') {
            $apiProcess = Start-ManagedOkraApi
        } else {
            "Remote mode selected; Vite will use $diagnosticApiBase without starting Python." | Tee-Object -FilePath $logPath -Append
        }
        $frontendProcess = Start-Process -FilePath $npmCommand.Source -ArgumentList @('run', 'dev') -WorkingDirectory $frontendDir -WindowStyle Hidden -RedirectStandardOutput $frontendLogPath -RedirectStandardError $frontendErrPath -PassThru
        Start-Sleep -Seconds 3
        Start-Process 'http://127.0.0.1:5173'
        Wait-Process -Id $frontendProcess.Id
        $frontendExit = $frontendProcess.ExitCode
    }
} finally {
    Pop-Location
    if ($apiProcess) {
        Stop-Process -Id $apiProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
exit $frontendExit
