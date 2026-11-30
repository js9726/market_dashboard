<#
.SYNOPSIS
  Registers the bot-box heartbeat on the designated bot box (or removes it).

.DESCRIPTION
  Two scheduled tasks, both running as you, only on the machine that
  install-private-bot.ps1 designated (heartbeat scripts also refuse to report elsewhere):

    BotBoxHeartbeatCheck   heartbeat-check.ps1   every 2 hours (no AI; alerts on change)
    BotBoxHeartbeatReview  heartbeat-review.ps1  every 3 hours (one headless Claude turn on
                                                 your subscription; always sends a report)

  Alerts go to your Telegram (configure-telegram.ps1) and your Discord DM
  (configure-discord.ps1), straight through each Bot API.

  -Uninstall   remove both tasks
  -Test        after installing, run the script check once with -Force so you receive a
               test message on both apps

  Run:  powershell -NoProfile -ExecutionPolicy Bypass -File .\install-heartbeat.ps1 -Test
#>
[CmdletBinding()]
param([switch]$Uninstall, [switch]$Test)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$tasks = @(
    @{ Name = 'BotBoxHeartbeatCheck';  Script = 'heartbeat-check.ps1';  Hours = 2; Delay = 5 },
    @{ Name = 'BotBoxHeartbeatReview'; Script = 'heartbeat-review.ps1'; Hours = 3; Delay = 20 }
)
function Say { param([string]$Level, [string]$Text)
    $color = @{ OK = 'Green'; STOP = 'Red'; TODO = 'Yellow'; INFO = 'Gray' }[$Level]
    Write-Host ("[{0}] {1}" -f $Level, $Text) -ForegroundColor $color
}

if ($Uninstall) {
    foreach ($t in $tasks) {
        if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false; Say OK "Removed $($t.Name)"
        }
    }
    exit 0
}

$marker = Join-Path $env:USERPROFILE '.claude\bot-box\designated-host.txt'
$designated = if (Test-Path $marker) { (Get-Content -Path $marker -TotalCount 1).Trim() } else { '' }
if ($designated -ne $env:COMPUTERNAME) {
    Say STOP "This machine ($env:COMPUTERNAME) is not the designated bot box. Run install-private-bot.ps1 here first."
    exit 1
}
$tg = Join-Path $env:USERPROFILE '.claude\channels\telegram\.env'
$dc = Join-Path $env:USERPROFILE '.claude\channels\discord\.env'
if (-not (Test-Path $tg)) { Say TODO 'No Telegram token yet: alerts will go to Discord only until configure-telegram.ps1 runs' }
if (-not (Test-Path $dc)) { Say TODO 'No Discord token yet: alerts will go to Telegram only until configure-discord.ps1 runs' }

$user = "$env:USERDOMAIN\$env:USERNAME"
foreach ($t in $tasks) {
    $taskArgs = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f (Join-Path $here $t.Script)
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $taskArgs
    $start = (Get-Date).AddMinutes($t.Delay)
    $trigger = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours $t.Hours)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    Say OK ("Registered {0}: every {1} h from {2:HH:mm}" -f $t.Name, $t.Hours, $start)
}
Say INFO 'Both tasks run only while you are signed in (Interactive). Keep the bot box signed in (auto-login), as the bot itself requires.'

if ($Test) {
    Say INFO 'Sending a test heartbeat now...'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $here 'heartbeat-check.ps1') -Force
    Say TODO 'Check Telegram and Discord for "Bot box heartbeat". Then try the Claude review:  .\heartbeat-review.ps1'
}
exit 0
