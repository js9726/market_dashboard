# Heartbeat alerts for the bot box: send one text to Jie on Telegram AND Discord.
#
# Alerts go straight through each platform's Bot API, not through the Claude session, so
# they still arrive when Claude, its sign-in or a channel plugin is down - which is exactly
# when they matter. The tokens are read by name from the files the channel plugins already
# use (configure-telegram.ps1, configure-discord.ps1); they are never logged or returned.
#
# Recipients: Telegram allowFrom[0] (Jie only, by decision 2026-11-30); Discord: the
# control panel's recorded owner (Get-BotAccess), never the other allowed users.
#
# Pure ASCII on purpose: Windows PowerShell 5.1 reads a BOM-less .psm1 as ANSI.

Import-Module (Join-Path $PSScriptRoot 'BotBoxPanel.psm1')
# Windows PowerShell 5.1 does not offer TLS 1.2 to api.telegram.org by default ("connection
# was closed: unexpected error on a send", found 2026-11-30); curl gets through. Force it.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Read-BotEnvValue {
    param([Parameter(Mandatory)][string]$File, [Parameter(Mandatory)][string]$Name)
    if (-not (Test-Path $File)) { return $null }
    foreach ($line in Get-Content -Path $File) {
        if ($line -match ('^' + [regex]::Escape($Name) + '=(.+)$')) { return $Matches[1].Trim() }
    }
    return $null
}

function Get-BotNotifyTargets {
    param([string]$UserProfile = $env:USERPROFILE)
    $tgDir = Join-Path $UserProfile '.claude\channels\telegram'
    $dcDir = Join-Path $UserProfile '.claude\channels\discord'
    $tgAccess = Read-BotJson (Join-Path $tgDir 'access.json')
    $tgUser = if ($tgAccess -and @($tgAccess.allowFrom).Count -gt 0) { [string]@($tgAccess.allowFrom)[0] } else { $null }
    $paths = Get-BotBoxPaths -UserProfile $UserProfile
    $access = Get-BotAccess -AccessFile $paths.AccessFile -LabelsFile $paths.LabelsFile
    return [pscustomobject]@{
        TelegramTokenFile = Join-Path $tgDir '.env'
        TelegramChatId    = $tgUser
        DiscordTokenFile  = Join-Path $dcDir '.env'
        DiscordOwnerId    = $access.Owner
    }
}

# Telegram rejects texts over 4096 characters; Discord over 2000.
function Limit-BotText {
    param([string]$Text, [int]$Max)
    if ($Text.Length -le $Max) { return $Text }
    return $Text.Substring(0, $Max - 20) + "`n... (truncated)"
}

function Send-BotTelegram {
    param([Parameter(Mandatory)][string]$Text, [Parameter(Mandatory)]$Targets)
    $token = Read-BotEnvValue -File $Targets.TelegramTokenFile -Name 'TELEGRAM_BOT_TOKEN'
    if (-not $token -or -not $Targets.TelegramChatId) { return 'telegram: not configured' }
    try {
        $body = @{ chat_id = $Targets.TelegramChatId; text = (Limit-BotText -Text $Text -Max 4000); disable_web_page_preview = $true } | ConvertTo-Json -Compress
        $null = Invoke-RestMethod -Method Post -Uri ('https://api.telegram.org/bot{0}/sendMessage' -f $token) `
            -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 20
        return 'telegram: sent'
    } catch {
        # Never echo the request URL: it contains the token.
        return ('telegram: failed ({0})' -f $_.Exception.GetType().Name)
    } finally { Remove-Variable token -ErrorAction SilentlyContinue }
}

function Send-BotDiscord {
    param([Parameter(Mandatory)][string]$Text, [Parameter(Mandatory)]$Targets)
    $token = Read-BotEnvValue -File $Targets.DiscordTokenFile -Name 'DISCORD_BOT_TOKEN'
    if (-not $token -or -not $Targets.DiscordOwnerId) { return 'discord: not configured' }
    $headers = @{ Authorization = "Bot $token"; 'User-Agent' = 'DiscordBot (bot-box heartbeat, 1.0)' }
    try {
        $dm = Invoke-RestMethod -Method Post -Uri 'https://discord.com/api/v10/users/@me/channels' -Headers $headers `
            -ContentType 'application/json' -Body (@{ recipient_id = $Targets.DiscordOwnerId } | ConvertTo-Json -Compress) -TimeoutSec 20
        $body = @{ content = (Limit-BotText -Text $Text -Max 1900) } | ConvertTo-Json -Compress
        $null = Invoke-RestMethod -Method Post -Uri ('https://discord.com/api/v10/channels/{0}/messages' -f $dm.id) -Headers $headers `
            -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 20
        return 'discord: sent'
    } catch {
        return ('discord: failed ({0})' -f $_.Exception.GetType().Name)
    } finally { Remove-Variable token, headers -ErrorAction SilentlyContinue }
}

# Sends to both; returns one status line per channel for the caller's log.
function Send-BotBoxAlert {
    param([Parameter(Mandatory)][string]$Text, $Targets = (Get-BotNotifyTargets))
    return @((Send-BotTelegram -Text $Text -Targets $Targets), (Send-BotDiscord -Text $Text -Targets $Targets))
}

Export-ModuleMember -Function Read-BotEnvValue, Get-BotNotifyTargets, Limit-BotText, Send-BotTelegram, Send-BotDiscord, Send-BotBoxAlert
