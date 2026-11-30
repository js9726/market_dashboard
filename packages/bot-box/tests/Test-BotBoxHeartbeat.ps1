# Offline tests for the heartbeat alert logic and the notify helpers. No network, no
# scheduled tasks, no tokens: only pure functions with fabricated inputs.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File packages\bot-box\tests\Test-BotBoxHeartbeat.ps1
$ErrorActionPreference = 'Stop'
$lib = Join-Path (Split-Path -Parent $PSScriptRoot) 'lib'
Import-Module (Join-Path $lib 'BotBoxHeartbeat.psm1') -Force
Import-Module (Join-Path $lib 'BotBoxNotify.psm1') -Force

$script:fail = 0
function Assert { param([bool]$Cond, [string]$Name)
    if ($Cond) { Write-Host "PASS $Name" } else { Write-Host "FAIL $Name" -ForegroundColor Red; $script:fail++ }
}
function C { param($n, $s) New-BotCheck $n $s "detail $n" }
$now = [datetime]'2026-11-30T12:00:00'

# Healthy run with no previous state: nothing to say.
$ok = @((C 'Bot session' 'OK'), (C 'moomoo OpenD' 'OK'), (C 'Command Hub' 'SKIP'))
$d = Compare-BotHeartbeat -Current $ok -Previous $null -Now $now
Assert (-not $d.ShouldAlert) 'all OK, first run: no alert'

# A new failure alerts once; the same failure two hours later stays quiet.
$bad = @((C 'Bot session' 'FAIL'), (C 'moomoo OpenD' 'OK'))
$d = Compare-BotHeartbeat -Current $bad -Previous ([pscustomobject]@{ checks = $ok; last_alert = $null }) -Now $now
Assert ($d.ShouldAlert -and $d.NewBad.Count -eq 1) 'new FAIL alerts'
$prev = [pscustomobject]@{ checks = $bad; last_alert = $now.ToString('s') }
$d = Compare-BotHeartbeat -Current $bad -Previous $prev -Now $now.AddHours(2)
Assert (-not $d.ShouldAlert) 'unchanged FAIL within 12 h: quiet'

# Still failing after 12 hours: one reminder.
$d = Compare-BotHeartbeat -Current $bad -Previous $prev -Now $now.AddHours(12)
Assert ($d.ShouldAlert -and $d.NewBad.Count -eq 0) 'FAIL still there after 12 h: reminder'

# WARN -> FAIL is a change and alerts.
$warn = @((C 'Bot session' 'WARN'))
$d = Compare-BotHeartbeat -Current @((C 'Bot session' 'FAIL')) -Previous ([pscustomobject]@{ checks = $warn; last_alert = $now.ToString('s') }) -Now $now.AddHours(1)
Assert ($d.ShouldAlert) 'WARN to FAIL alerts'

# Recovery alerts and the message says RECOVERED.
$d = Compare-BotHeartbeat -Current $ok -Previous $prev -Now $now.AddHours(1)
Assert ($d.ShouldAlert -and $d.Recovered.Count -eq 1) 'recovery alerts'
$msg = Format-BotHeartbeatAlert -Current $ok -Diff $d -Machine 'BOX' -Now $now
Assert ($msg -match '^Bot box heartbeat RECOVERED - BOX' -and $msg -match 'RECOVERED Bot session') 'recovery message'
Assert ($msg -match '2 of 2 checks OK') 'SKIP not counted'

$d = Compare-BotHeartbeat -Current $bad -Previous $null -Now $now
$msg = Format-BotHeartbeatAlert -Current $bad -Diff $d -Machine 'BOX' -Now $now
Assert ($msg -match 'PROBLEM' -and $msg -match 'FAIL Bot session: detail Bot session') 'problem message'

# Message limits per platform.
Assert ((Limit-BotText -Text ('x' * 5000) -Max 4000).Length -le 4000) 'telegram limit'
Assert ((Limit-BotText -Text 'short' -Max 1900) -eq 'short') 'short text untouched'

# Env reading finds a value by exact name and never matches a prefix.
$tmp = Join-Path $env:TEMP ('hb-test-{0}.env' -f [guid]::NewGuid())
[IO.File]::WriteAllText($tmp, "OTHER_TELEGRAM_BOT_TOKEN=no`nTELEGRAM_BOT_TOKEN=123:abc`n")
Assert ((Read-BotEnvValue -File $tmp -Name 'TELEGRAM_BOT_TOKEN') -eq '123:abc') 'env value by exact name'
Assert ($null -eq (Read-BotEnvValue -File $tmp -Name 'MISSING')) 'missing env value is null'
Remove-Item $tmp -Force

# Unconfigured targets never call out.
$none = [pscustomobject]@{ TelegramTokenFile = 'Z:\none'; TelegramChatId = $null; DiscordTokenFile = 'Z:\none'; DiscordOwnerId = $null }
Assert ((Send-BotTelegram -Text 'x' -Targets $none) -eq 'telegram: not configured') 'telegram not configured'
Assert ((Send-BotDiscord -Text 'x' -Targets $none) -eq 'discord: not configured') 'discord not configured'

if ($script:fail) { Write-Host "$script:fail test(s) failed" -ForegroundColor Red; exit 1 }
Write-Host 'All heartbeat tests passed' -ForegroundColor Green
exit 0
