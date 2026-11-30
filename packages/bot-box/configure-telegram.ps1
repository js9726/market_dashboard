<#
.SYNOPSIS
  Saves the private bot's Telegram token and locks the bot to your Telegram account (DMs only).

.DESCRIPTION
  The same private Claude session that answers your Discord DMs also answers your Telegram
  DMs once this has run (start-private-bot.ps1 adds the Telegram channel when a token is
  saved). Jie decided on 2026-11-30 that Telegram is Jie-only: no groups, no other users.

  You paste the token at a hidden prompt. It is never echoed, never kept in PowerShell
  history and never passes through a Claude session (typing /telegram:configure <token>
  inside Claude Code would put it in that session's transcript).

  Writes, under %USERPROFILE%\.claude\channels\telegram\ (read by the Telegram plugin):
    .env         TELEGRAM_BOT_TOKEN=... and TELEGRAM_ACCESS_MODE=static
    access.json  dmPolicy "allowlist", allowFrom = your numeric user ID, groups {}

  Static mode loads access.json once at bot start, so a running bot cannot widen its own
  allowlist, and strangers who find the bot get no reply at all (no pairing codes).

  -UserId <id>  your numeric Telegram user ID (message @userinfobot). Not a secret.
  -SkipToken    only rewrite access.json
  -Clear        remove the token (the bot stops taking Telegram messages after a restart)

  Get the token from @BotFather: /newbot, pick a name and a username ending in "bot".

  Run:  powershell -NoProfile -ExecutionPolicy Bypass -File .\configure-telegram.ps1 -UserId 412587349
#>
[CmdletBinding()]
param(
    [string]$UserId,
    [switch]$SkipToken,
    [switch]$Clear
)

$ErrorActionPreference = 'Stop'
$stateDir = Join-Path $env:USERPROFILE '.claude\channels\telegram'
$envFile = Join-Path $stateDir '.env'
$accessFile = Join-Path $stateDir 'access.json'

# The plugin reads .env line by line; write LF-only UTF-8 without a BOM so no line fails to match.
function Write-EnvFile { param([hashtable]$Values)
    $keep = @()
    if (Test-Path $envFile) {
        $keep = @(Get-Content -Path $envFile | Where-Object { $_ -match '^\w+=' -and -not $Values.ContainsKey(($_ -split '=', 2)[0]) })
    }
    $lines = $keep + @($Values.GetEnumerator() | Where-Object { $null -ne $_.Value } | ForEach-Object { '{0}={1}' -f $_.Key, $_.Value })
    [System.IO.File]::WriteAllText($envFile, (($lines -join "`n") + "`n"))
}

New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

if ($Clear) {
    if (Test-Path $envFile) {
        $rest = @(Get-Content -Path $envFile | Where-Object { $_ -match '^\w+=' -and $_ -notmatch '^TELEGRAM_BOT_TOKEN=' })
        if ($rest.Count -gt 0) { [System.IO.File]::WriteAllText($envFile, (($rest -join "`n") + "`n")) } else { Remove-Item -Path $envFile -Force }
    }
    Write-Host '[OK] Telegram token removed. Restart the bot for this to take effect.' -ForegroundColor Green
    exit 0
}

if (-not $UserId) {
    Write-Host '[STOP] Pass -UserId with your numeric Telegram user ID (message @userinfobot to get it).' -ForegroundColor Red
    exit 1
}
if ($UserId -notmatch '^\d{5,15}$') {
    Write-Host "[STOP] '$UserId' is not a Telegram user ID (a positive number). Nothing saved." -ForegroundColor Red
    exit 1
}

if (-not $SkipToken) {
    $secure = Read-Host 'Paste the bot token from @BotFather. Input is hidden' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    # BotFather tokens are "<bot id>:<35-character secret>".
    if ($token -notmatch '^\d{6,12}:[A-Za-z0-9_-]{30,}$') {
        Remove-Variable token
        Write-Host '[STOP] That does not look like a BotFather token (digits, a colon, then the secret). Nothing saved.' -ForegroundColor Red
        exit 1
    }
    Write-EnvFile @{ TELEGRAM_BOT_TOKEN = $token; TELEGRAM_ACCESS_MODE = 'static' }
    Remove-Variable token
    Write-Host "[OK] Token saved to $envFile (not shown)" -ForegroundColor Green
} else {
    Write-EnvFile @{ TELEGRAM_ACCESS_MODE = 'static' }
}

$access = [ordered]@{
    dmPolicy = 'allowlist'
    allowFrom = @($UserId)
    groups = [pscustomobject]@{}
}
[System.IO.File]::WriteAllText($accessFile, ((([pscustomobject]$access) | ConvertTo-Json -Depth 4) + "`n"))
Write-Host "[OK] Telegram DMs allowed from user $UserId only; no groups; allowlist loaded at bot start" -ForegroundColor Green

$task = Get-ScheduledTask -TaskName 'BotBoxPrivateClaude' -ErrorAction SilentlyContinue
if ($task -and $task.State -eq 'Running') {
    Write-Host '[TODO] The bot is running without Telegram: close its console window, then  Start-ScheduledTask BotBoxPrivateClaude' -ForegroundColor Yellow
} else {
    Write-Host '[TODO] Start the bot:  Start-ScheduledTask BotBoxPrivateClaude   then DM it "status" on Telegram' -ForegroundColor Yellow
}
exit 0
