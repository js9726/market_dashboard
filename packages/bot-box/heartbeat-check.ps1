<#
.SYNOPSIS
  Bot-box heartbeat, script part (no AI). Runs every 2 hours from the BotBoxHeartbeatCheck task.

.DESCRIPTION
  Checks the private bot session and its logon task, moomoo OpenD, IBKR TWS/Gateway, the six
  broker tasks, internet, the dashboard, the Command Hub (if hosted here), disk space and a
  pending Windows restart (lib\BotBoxHeartbeat.psm1).

  It alerts Jie on Telegram and Discord (lib\BotBoxNotify.psm1, straight through each Bot
  API, so it works when Claude is down) only when something newly breaks, recovers, or has
  stayed broken for 12 hours. A healthy run sends nothing.

  -Force     send the summary even when nothing changed (use it to test the alert path)
  -NoSend    run the checks and print the message without sending anything

  State: %USERPROFILE%\.claude\bot-box\heartbeat\state.json (read by the Claude review)
  Log:   %USERPROFILE%\.claude\bot-box\logs\heartbeat-YYYYMMDD.log
#>
[CmdletBinding()]
param([switch]$Force, [switch]$NoSend)

$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Import-Module (Join-Path $here 'lib\BotBoxPanel.psm1') -Force
Import-Module (Join-Path $here 'lib\BotBoxHeartbeat.psm1') -Force
Import-Module (Join-Path $here 'lib\BotBoxNotify.psm1') -Force

$paths = Get-BotBoxPaths
$hbDir = Join-Path $paths.StateDir 'heartbeat'
$stateFile = Join-Path $hbDir 'state.json'
New-Item -ItemType Directory -Force -Path $hbDir, $paths.LogDir | Out-Null
function Write-HbLog { param([string]$Message)
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    Add-Content -Path (Join-Path $paths.LogDir ('heartbeat-{0:yyyyMMdd}.log' -f (Get-Date))) -Value $line
    Write-Host $line
}

# Only the designated bot box reports, so a copy of this task on another PC stays silent.
$marker = Join-Path $paths.StateDir 'designated-host.txt'
$designated = if (Test-Path $marker) { (Get-Content -Path $marker -TotalCount 1).Trim() } else { '' }
if ($designated -ne $env:COMPUTERNAME -and -not $NoSend) {
    Write-HbLog "This machine ($env:COMPUTERNAME) is not the designated bot box; not reporting."
    exit 0
}

$now = Get-Date
$results = @(Get-BotHeartbeatResults)
$previous = Read-BotJson $stateFile
$diff = Compare-BotHeartbeat -Current $results -Previous $previous -Now $now
foreach ($c in $results) { Write-HbLog ('{0,-5} {1}: {2}' -f $c.Status, $c.Name, $c.Detail) }

$lastAlert = if ($previous -and $previous.PSObject.Properties['last_alert']) { $previous.last_alert } else { $null }
if ($diff.ShouldAlert -or $Force) {
    $text = Format-BotHeartbeatAlert -Current $results -Diff $diff -Now $now
    if ($NoSend) { Write-Host "`n--- would send ---`n$text" }
    else {
        foreach ($s in (Send-BotBoxAlert -Text $text)) { Write-HbLog "alert $s" }
        $lastAlert = $now.ToString('s')
    }
} else { Write-HbLog 'no change; nothing sent' }

Write-BotJson -Path $stateFile -Value ([pscustomobject]@{
    checked_at = $now.ToString('s'); machine = $env:COMPUTERNAME; last_alert = $lastAlert
    checks = @($results)
})
exit 0
