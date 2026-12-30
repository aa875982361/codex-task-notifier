$ErrorActionPreference = "Stop"

$usePython = Test-Path -LiteralPath (Join-Path $HOME ".codex\codex-task-projects.json") -PathType Leaf
if (-not $usePython -and (Get-Command python -ErrorAction SilentlyContinue)) {
    & python -c "import sys; sys.exit(sys.version_info < (3, 9))" 2>$null
    $usePython = $LASTEXITCODE -eq 0
}
if ($usePython) {
    & python -X utf8 (Join-Path $PSScriptRoot "agent_guard.py")
    exit $LASTEXITCODE
}
$agentVersion = "0.3.0"

$instanceMutex = New-Object Threading.Mutex($false, "Local\CodexTaskNotifierAgent")
$ownsMutex = $false
try {
    try { $ownsMutex = $instanceMutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { exit 0 }

function Get-WebhookUrl {
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_NOTIFY_WEBHOOK_URL)) { return $env:CODEX_NOTIFY_WEBHOOK_URL.Trim() }
    $path = Join-Path ([Environment]::GetFolderPath("UserProfile")) ".codex\codex-task-notifier.url"
    if (Test-Path -LiteralPath $path -PathType Leaf) { return (Get-Content -LiteralPath $path -Raw -Encoding UTF8).Trim() }
    throw "Configure the codex-task-notifier Webhook URL before starting the agent"
}

function Get-AgentConfig([string] $WebhookUrl) {
    $uri = [Uri] $WebhookUrl
    $match = [Regex]::Match($uri.AbsolutePath, "^(.*)/hooks/codex/([^/]+)(?:/private)?/?$")
    if (-not $match.Success) { throw "Webhook URL must contain /hooks/codex/<token>" }
    return @{
        Base = "$($uri.Scheme)://$($uri.Authority)$($match.Groups[1].Value)/agent"
        Token = $match.Groups[2].Value
    }
}

function Invoke-AgentRequest([string] $Url, [string] $Token, $Payload) {
    $body = $Payload | ConvertTo-Json -Compress
    try {
        return Invoke-WebRequest -Uri $Url -Method Post -Headers @{ Authorization = "Bearer $Token" } `
            -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ContentType "application/json; charset=utf-8" `
            -UserAgent "codex-hook-agent/$agentVersion" -UseBasicParsing -TimeoutSec 15
    }
    catch {
        $response = $_.Exception.Response
        if ($response -and [int] $response.StatusCode -eq 403) {
            $error = New-Object InvalidOperationException("Remote control is not enabled for this configuration")
            $error.Data["RemoteControlDisabled"] = $true
            throw $error
        }
        throw
    }
}

function ConvertTo-NativeArgument([string] $Value) {
    # Windows PowerShell 5.1 has no ProcessStartInfo.ArgumentList. Double
    # backslashes before quotes and the closing delimiter, then escape quotes.
    $escaped = $Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1'
    return '"' + $escaped + '"'
}

function New-CodexStartInfo([string] $Arguments) {
    $codex = Get-Command codex -All -ErrorAction Stop |
        Where-Object { $_.CommandType -in @("Application", "ExternalScript") } |
        Select-Object -First 1
    if (-not $codex) { throw "Codex CLI executable was not found" }

    $source = [string] $codex.Source
    $extension = [IO.Path]::GetExtension($source).ToLowerInvariant()
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.UseShellExecute = $false
    $start.FileName = $source
    $start.Arguments = $Arguments
    if ($extension -in @(".cmd", ".bat", ".ps1")) {
        # Never pass a remote message through cmd.exe. Use the npm entry
        # point behind the shim for both global and project installations.
        $dir = Split-Path -Parent $source
        $entry = Join-Path $dir "node_modules\@openai\codex\bin\codex.js"
        if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
            $entry = Join-Path $dir "..\@openai\codex\bin\codex.js"
        }
        if (Test-Path -LiteralPath $entry -PathType Leaf) {
            $node = Join-Path $dir "node.exe"
            if (-not (Test-Path -LiteralPath $node -PathType Leaf)) {
                $node = (Get-Command node.exe -CommandType Application -ErrorAction Stop).Source
            }
            $start.FileName = $node
            $start.Arguments = (ConvertTo-NativeArgument $entry) + " " + $Arguments
        }
        else {
            $start.FileName = (Get-Command codex.exe -CommandType Application -ErrorAction Stop).Source
        }
    }
    # The shared daemon may serve many jobs. Stop hooks link by session ID.
    $start.EnvironmentVariables.Remove("CODEX_REMOTE_RESUME_REQUEST_ID")
    $start.EnvironmentVariables.Remove("CODEX_REMOTE_SOURCE_TASK_ID")
    return $start
}

function Invoke-CodexJob($Job) {
    if ([string] $Job.session_id -notmatch '^[A-Za-z0-9._:][A-Za-z0-9._:-]*\z') { throw "Invalid Codex session ID" }
    if (-not (Test-Path -LiteralPath ([string] $Job.cwd) -PathType Container)) { throw "The original task working directory does not exist" }
    $prompt = [string] $Job.prompt
    if ([string]::IsNullOrWhiteSpace($prompt) -or $prompt.Contains([char]0)) { throw "Invalid reply" }

    $daemon = New-CodexStartInfo "app-server daemon start"
    $daemon.WorkingDirectory = [string] $Job.cwd
    $server = [Diagnostics.Process]::Start($daemon)
    try {
        if (-not $server.WaitForExit(30000) -or $server.ExitCode -ne 0) {
            Write-Warning "Local daemon unavailable. Queueing the reply anyway."
        }
    }
    finally { $server.Dispose() }

    $message = ConvertTo-NativeArgument ("--message=" + $prompt)
    $start = New-CodexStartInfo "queue --thread $($Job.session_id) $message --resume"
    $start.WorkingDirectory = [string] $Job.cwd
    $process = [Diagnostics.Process]::Start($start)
    try {
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw "codex queue exited with code $($process.ExitCode). Check CLI version and session." }
    }
    finally { $process.Dispose() }
}

$config = Get-AgentConfig (Get-WebhookUrl)
$codexVersion = try { (& codex --version 2>&1 | Out-String).Trim() } catch { "unavailable" }
$metadata = @{ platform = "windows"; agent_version = $agentVersion; codex_version = $codexVersion }
Write-Host "Codex Hook Agent started. Close this window to stop remote operations."

    while ($true) {
        try {
            Invoke-AgentRequest "$($config.Base)/heartbeat" $config.Token $metadata | Out-Null
            $response = Invoke-AgentRequest "$($config.Base)/jobs/claim" $config.Token $metadata
            if ([int] $response.StatusCode -eq 200 -and -not [string]::IsNullOrWhiteSpace($response.Content)) {
                $job = ($response.Content | ConvertFrom-Json).job
                if ($job) {
                    Write-Host "Running request $($job.id)..."
                    try { Invoke-CodexJob $job }
                    catch {
                        Invoke-AgentRequest "$($config.Base)/jobs/$($job.id)/failed" $config.Token @{
                            failure_code = "codex_failed"; failure_message = $_.Exception.Message
                        } | Out-Null
                    }
                }
            }
            Start-Sleep -Seconds 5
        }
        catch {
            if ($_.Exception.Data["RemoteControlDisabled"] -eq $true) {
                Write-Warning "Remote control permission is disabled. Codex Hook Agent stopped."
                break
            }
            Write-Warning $_.Exception.Message
            Start-Sleep -Seconds 10
        }
    }
}
finally {
    if ($ownsMutex) { $instanceMutex.ReleaseMutex() }
    $instanceMutex.Dispose()
}
