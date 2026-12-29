$ErrorActionPreference = "Stop"

if (Test-Path -LiteralPath (Join-Path $HOME ".codex\codex-task-projects.json") -PathType Leaf) {
    & python -X utf8 (Join-Path $PSScriptRoot "webhook_notify.py") --native
    exit $LASTEXITCODE
}

if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -c "import sys; sys.exit(sys.version_info < (3, 9))" 2>$null
    if ($LASTEXITCODE -eq 0) {
        & python -X utf8 (Join-Path $PSScriptRoot "webhook_notify.py") --native
        exit $LASTEXITCODE
    }
}

$pluginName = "codex-task-notifier"
$eventData = $null

function Write-HookResult {
    [Console]::Out.WriteLine('{"continue":true}')
}

function Read-Utf8StandardInput {
    # Console.In uses the active Windows console code page in Windows PowerShell
    # 5.1. Codex writes UTF-8 JSON bytes, so decoding through Console.In can turn
    # Chinese and other non-ASCII task results into mojibake before transmission.
    $stream = [Console]::OpenStandardInput()
    $memory = New-Object IO.MemoryStream
    try {
        $buffer = New-Object byte[] 8192
        while (($count = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
            $memory.Write($buffer, 0, $count)
        }
        $utf8 = New-Object Text.UTF8Encoding($false, $true)
        $text = $utf8.GetString($memory.ToArray())
        if ($text.Length -gt 0 -and $text[0] -eq [char] 0xFEFF) {
            return $text.Substring(1)
        }
        return $text
    }
    finally {
        $memory.Dispose()
    }
}

function Test-WebhookUrl([string] $Value) {
    $uri = $null
    if (-not [Uri]::TryCreate($Value, [UriKind]::Absolute, [ref] $uri)) {
        throw "webhook URL must be an absolute http:// or https:// URL"
    }
    if ($uri.Scheme -notin @("http", "https")) {
        throw "webhook URL must be an absolute http:// or https:// URL"
    }
    return $Value
}

function Get-StableDeliveryId($Event, [string] $EventText) {
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $sessionId = [string] $Event.session_id
        $turnId = [string] $Event.turn_id
        $identity = if (-not [string]::IsNullOrWhiteSpace($sessionId) -and -not [string]::IsNullOrWhiteSpace($turnId)) {
            "turn|$sessionId|$turnId"
        } else {
            $EventText
        }
        $bytes = [Text.Encoding]::UTF8.GetBytes($identity)
        return ([BitConverter]::ToString($sha256.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha256.Dispose()
    }
}

function Get-ConfiguredUrl {
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_NOTIFY_WEBHOOK_URL)) {
        return Test-WebhookUrl $env:CODEX_NOTIFY_WEBHOOK_URL.Trim()
    }

    $candidates = New-Object System.Collections.Generic.List[string]
    if (-not [string]::IsNullOrWhiteSpace($env:CODEX_NOTIFY_URL_FILE)) {
        $candidates.Add($env:CODEX_NOTIFY_URL_FILE.Trim())
    }
    if (-not [string]::IsNullOrWhiteSpace($env:PLUGIN_DATA)) {
        $candidates.Add((Join-Path $env:PLUGIN_DATA "webhook.url"))
    }
    $userProfile = [Environment]::GetFolderPath("UserProfile")
    $candidates.Add((Join-Path $userProfile ".codex\$pluginName.url"))

    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $value = (Get-Content -LiteralPath $path -Raw -Encoding UTF8).Trim()
            if (-not [string]::IsNullOrWhiteSpace($value)) {
                return Test-WebhookUrl $value
            }
        }
    }
    return ""
}

function Write-DeliveryLog([string] $Status, $Event, [string] $Detail = "") {
    if ([string]::IsNullOrWhiteSpace($env:PLUGIN_DATA)) {
        return
    }
    try {
        New-Item -ItemType Directory -Path $env:PLUGIN_DATA -Force | Out-Null
        $record = [ordered]@{
            time = [DateTimeOffset]::Now.ToString("yyyy-MM-ddTHH:mm:sszzz")
            status = $Status
            session_id = $Event.session_id
            turn_id = $Event.turn_id
            detail = $Detail.Substring(0, [Math]::Min(300, $Detail.Length))
        }
        $line = $record | ConvertTo-Json -Compress
        Add-Content -LiteralPath (Join-Path $env:PLUGIN_DATA "deliveries.jsonl") -Value $line -Encoding UTF8
    }
    catch {
        # Delivery logging must never interfere with the Codex task result.
    }
}

try {
    $inputText = Read-Utf8StandardInput
    $eventData = $inputText | ConvertFrom-Json
    $eventName = [string] $eventData.hook_event_name
    if ($eventName -notin @("Stop", "UserPromptSubmit")) {
        return
    }
    if ($eventName -eq "Stop" -and [bool] $eventData.stop_hook_active) {
        return
    }

    $url = Get-ConfiguredUrl
    if ([string]::IsNullOrWhiteSpace($url)) {
        Write-DeliveryLog "skipped" $eventData "webhook URL is not configured"
        return
    }

    $webhookUri = [Uri] $url
    $privacyMode = $webhookUri.AbsolutePath.TrimEnd('/').EndsWith('/private', [StringComparison]::OrdinalIgnoreCase)
    if ($privacyMode -and [bool] $eventData.stop_hook_active) {
        return
    }

    $payloadText = $inputText
    $payloadType = "hook-input"
    $eventHeader = "codex.task.completed"
    if ($eventName -eq "UserPromptSubmit") {
        if ([string]::IsNullOrWhiteSpace([string] $eventData.session_id)) {
            Write-DeliveryLog "skipped" $eventData "UserPromptSubmit did not include a session ID"
            return
        }
        $payloadText = ([ordered]@{
            schema_version = "1"
            event = "codex.session.active"
            session_id = [string] $eventData.session_id
        } | ConvertTo-Json -Compress)
        $payloadType = "activity-minimal"
        $eventHeader = "codex.session.active"
    }
    elseif ($privacyMode) {
        $payloadText = ([ordered]@{
            schema_version = "1"
            event = "codex.task.completed"
            privacy_mode = $true
            session_id = [string] $eventData.session_id
            delivery_id = Get-StableDeliveryId $eventData $inputText
            occurred_at = [DateTimeOffset]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
        } | ConvertTo-Json -Compress)
        $payloadType = "privacy-minimal"
    }

    if ($url.StartsWith("https://", [StringComparison]::OrdinalIgnoreCase)) {
        # Windows PowerShell 5.1 can otherwise inherit an obsolete TLS default.
        [Net.ServicePointManager]::SecurityProtocol = `
            [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    }

    $timeout = if ($eventName -eq "UserPromptSubmit") { 2 } else { 7 }
    $parsedTimeout = 0
    if ([int]::TryParse($env:CODEX_NOTIFY_TIMEOUT, [ref] $parsedTimeout) -and $parsedTimeout -gt 0) {
        $timeout = $parsedTimeout
    }
    $attempts = if ($eventName -eq "UserPromptSubmit") { 1 } else { 2 }
    $parsedAttempts = 0
    if ([int]::TryParse($env:CODEX_NOTIFY_ATTEMPTS, [ref] $parsedAttempts)) {
        $attempts = [Math]::Max(1, [Math]::Min(3, $parsedAttempts))
    }

    $lastError = $null
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        try {
            $headers = @{ Accept = "application/json"; "X-Codex-Event" = $eventHeader; "X-Codex-Payload" = $payloadType }
            if (-not [string]::IsNullOrWhiteSpace($env:CODEX_REMOTE_RESUME_REQUEST_ID)) {
                $headers["X-Codex-Resume-Request-Id"] = $env:CODEX_REMOTE_RESUME_REQUEST_ID.Trim()
            }
            if (-not [string]::IsNullOrWhiteSpace($env:CODEX_REMOTE_SOURCE_TASK_ID)) {
                $headers["X-Codex-Source-Task-Id"] = $env:CODEX_REMOTE_SOURCE_TASK_ID.Trim()
            }
            $response = Invoke-WebRequest `
                -Uri $url `
                -Method Post `
                -Body ([Text.Encoding]::UTF8.GetBytes($payloadText)) `
                -ContentType "application/json; charset=utf-8" `
                -Headers $headers `
                -UserAgent "$pluginName/0.1.0" `
                -TimeoutSec $timeout `
                -UseBasicParsing
            $statusCode = [int] $response.StatusCode
            if ($statusCode -lt 200 -or $statusCode -ge 300) {
                throw "webhook returned HTTP $statusCode"
            }
            Write-DeliveryLog "sent" $eventData "HTTP $statusCode"
            return
        }
        catch {
            $lastError = $_.Exception.Message
            if ($attempt -lt $attempts) {
                Start-Sleep -Milliseconds 500
            }
        }
    }
    throw "delivery failed after $attempts attempt(s): $lastError"
}
catch {
    $message = $_.Exception.Message
    Write-DeliveryLog "failed" $eventData $message
    [Console]::Error.WriteLine("Codex task notification failed: $message")
}
finally {
    Write-HookResult
}
