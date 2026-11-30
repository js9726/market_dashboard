# Bot-box heartbeat checks (no AI). Each check returns one result object:
#   Name, Status (OK | WARN | FAIL | SKIP), Detail
# Compare-BotHeartbeat decides what is worth an alert so the 2-hourly run stays quiet
# while everything is fine. Pure ASCII (Windows PowerShell 5.1 reads BOM-less files as ANSI).

# The six tasks that post live broker state. They must run on exactly ONE machine
# (jie_wiki memory: two-machine setup). On the 24/7 box they must all be present and enabled.
# Windows PowerShell 5.1 needs TLS 1.2 forced for api.telegram.org (see BotBoxNotify.psm1).
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$script:BrokerTasks = @('DashboardBridge', 'DashboardOpenDWatchdog', 'IBKRBridge', 'IBKRFlexDaily', 'PaperTraderDaily', 'MarketDashboardRefresh')

function New-BotCheck { param([string]$Name, [string]$Status, [string]$Detail)
    return [pscustomobject]@{ Name = $Name; Status = $Status; Detail = $Detail }
}

function Test-BotTcpPort {
    param([string]$HostName = '127.0.0.1', [int]$Port, [int]$TimeoutMs = 1500)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $client.EndConnect($iar); return $true
    } catch { return $false } finally { $client.Close() }
}

function Test-BotHttp {
    param([string]$Uri, [int]$TimeoutSec = 15)
    try {
        $r = Invoke-WebRequest -Uri $Uri -Method Get -UseBasicParsing -TimeoutSec $TimeoutSec -MaximumRedirection 3
        return [int]$r.StatusCode
    } catch {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        return 0
    }
}

function Get-BotHeartbeatResults {
    param(
        [string]$DashboardUrl = 'https://market-dashboard-ivory.vercel.app',
        [string]$HubUrl = 'http://127.0.0.1:3000/',
        [int]$MinFreeDiskPct = 10
    )
    $r = New-Object System.Collections.Generic.List[object]

    # 1. The private bot: a Claude session running with a channel, and its logon task.
    $bot = @(Get-CimInstance Win32_Process -Filter "Name='claude.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match '--channels plugin:(discord|telegram)' })
    if ($bot.Count -eq 1) {
        $ch = @(); if ($bot[0].CommandLine -match 'plugin:discord') { $ch += 'Discord' }; if ($bot[0].CommandLine -match 'plugin:telegram') { $ch += 'Telegram' }
        $r.Add((New-BotCheck 'Bot session' 'OK' ('running ({0})' -f ($ch -join ' + '))))
    } elseif ($bot.Count -gt 1) { $r.Add((New-BotCheck 'Bot session' 'FAIL' "$($bot.Count) bot sessions running; every message would be answered twice")) }
    else { $r.Add((New-BotCheck 'Bot session' 'FAIL' 'no Claude session with a channel is running')) }
    $task = Get-ScheduledTask -TaskName 'BotBoxPrivateClaude' -ErrorAction SilentlyContinue
    if (-not $task) { $r.Add((New-BotCheck 'Bot logon task' 'FAIL' 'BotBoxPrivateClaude is not installed (install-private-bot.ps1)')) }
    elseif ($task.State -eq 'Disabled') { $r.Add((New-BotCheck 'Bot logon task' 'FAIL' 'BotBoxPrivateClaude is disabled')) }
    else { $r.Add((New-BotCheck 'Bot logon task' 'OK' $task.State.ToString())) }

    # 2. Brokers on this box: OpenD, TWS and the six broker tasks.
    $r.Add($(if (Test-BotTcpPort -Port 11111) { New-BotCheck 'moomoo OpenD' 'OK' 'listening on 11111' } else { New-BotCheck 'moomoo OpenD' 'FAIL' 'nothing listening on 127.0.0.1:11111 - start OpenD and log in' }))
    $tws = @(7496, 4001) | Where-Object { Test-BotTcpPort -Port $_ } | Select-Object -First 1
    $r.Add($(if ($tws) { New-BotCheck 'IBKR TWS/Gateway' 'OK' "API listening on $tws" } else { New-BotCheck 'IBKR TWS/Gateway' 'FAIL' 'no API listener on 7496/4001 - IBKR book is UNVERIFIED' }))
    foreach ($name in $script:BrokerTasks) {
        $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if (-not $t) { $r.Add((New-BotCheck "Task $name" 'FAIL' 'not installed on this machine')); continue }
        if ($t.State -eq 'Disabled') { $r.Add((New-BotCheck "Task $name" 'FAIL' 'disabled')); continue }
        $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
        # 0 = success, 267009 = still running, 267011 = has not run yet.
        $code = if ($info) { [int64]$info.LastTaskResult } else { -1 }
        if ($code -in @(0, 267009, 267011)) { $r.Add((New-BotCheck "Task $name" 'OK' ('last result {0}, last run {1:yyyy-MM-dd HH:mm}' -f $code, $info.LastRunTime))) }
        else { $r.Add((New-BotCheck "Task $name" 'WARN' ('last result 0x{0:X}, last run {1:yyyy-MM-dd HH:mm}' -f $code, $info.LastRunTime))) }
    }

    # 3. Network and the things the bot and Jie depend on.
    # The bare root redirects to core.telegram.org, which can time out; this API path answers
    # 404 at once without any token, and any HTTP status proves the Bot API is reachable.
    $tg = Test-BotHttp -Uri 'https://api.telegram.org/bot0/getMe'
    $r.Add($(if ($tg -gt 0) { New-BotCheck 'Internet' 'OK' 'Telegram API reachable' } else { New-BotCheck 'Internet' 'FAIL' 'api.telegram.org unreachable' }))
    $dash = Test-BotHttp -Uri $DashboardUrl
    $r.Add($(if ($dash -ge 200 -and $dash -lt 500) { New-BotCheck 'Dashboard' 'OK' "HTTP $dash" } else { New-BotCheck 'Dashboard' 'WARN' "HTTP $dash from $DashboardUrl" }))
    if (Get-ScheduledTask -TaskName 'CommandHub' -ErrorAction SilentlyContinue) {
        $hub = Test-BotHttp -Uri $HubUrl
        $r.Add($(if ($hub -eq 200) { New-BotCheck 'Command Hub' 'OK' 'HTTP 200' } else { New-BotCheck 'Command Hub' 'FAIL' "HTTP $hub from $HubUrl" }))
    } else { $r.Add((New-BotCheck 'Command Hub' 'SKIP' 'not hosted on this machine')) }

    # 4. The machine itself.
    $c = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'" -ErrorAction SilentlyContinue
    if ($c -and $c.Size -gt 0) {
        $pct = [math]::Round(100 * $c.FreeSpace / $c.Size, 1)
        $r.Add($(if ($pct -ge $MinFreeDiskPct) { New-BotCheck 'Disk C:' 'OK' "$pct% free" } else { New-BotCheck 'Disk C:' 'WARN' "only $pct% free" }))
    }
    $reboot = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or
              (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
    $r.Add($(if ($reboot) { New-BotCheck 'Windows restart' 'WARN' 'an update is waiting for a restart; schedule it out of market hours' } else { New-BotCheck 'Windows restart' 'OK' 'none pending' }))
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
    if ($os) { $r.Add((New-BotCheck 'Uptime' 'OK' ('{0:N1} days' -f ((Get-Date) - $os.LastBootUpTime).TotalDays))) }

    return $r.ToArray()
}

# What changed since the previous run, and whether to alert.
# Alert when: any check is FAIL or WARN and either it is new/changed or it has been
# failing for 12 hours without a reminder; also when a previously bad check recovers.
function Compare-BotHeartbeat {
    param([object[]]$Current, $Previous, [datetime]$Now = (Get-Date), [int]$ReminderHours = 12)
    $prev = @{}
    if ($Previous -and $Previous.PSObject.Properties['checks']) { foreach ($p in @($Previous.checks)) { $prev[$p.Name] = $p } }
    $lastAlert = if ($Previous -and $Previous.PSObject.Properties['last_alert'] -and $Previous.last_alert) { [datetime]$Previous.last_alert } else { [datetime]::MinValue }
    $bad = @($Current | Where-Object { $_.Status -in @('FAIL', 'WARN') })
    $newBad = @($bad | Where-Object { -not $prev.ContainsKey($_.Name) -or $prev[$_.Name].Status -ne $_.Status })
    $recovered = @($Current | Where-Object { $_.Status -eq 'OK' -and $prev.ContainsKey($_.Name) -and $prev[$_.Name].Status -in @('FAIL', 'WARN') })
    $reminder = ($bad.Count -gt 0 -and ($Now - $lastAlert).TotalHours -ge $ReminderHours)
    return [pscustomobject]@{
        Bad = $bad; NewBad = $newBad; Recovered = $recovered
        ShouldAlert = ($newBad.Count -gt 0 -or $recovered.Count -gt 0 -or $reminder)
    }
}

function Format-BotHeartbeatAlert {
    param([object[]]$Current, $Diff, [string]$Machine = $env:COMPUTERNAME, [datetime]$Now = (Get-Date))
    $lines = New-Object System.Collections.Generic.List[string]
    $state = if (@($Diff.Bad | Where-Object Status -eq 'FAIL').Count -gt 0) { 'PROBLEM' } elseif ($Diff.Bad.Count -gt 0) { 'WARNING' } else { 'RECOVERED' }
    $lines.Add(('Bot box heartbeat {0} - {1} {2:yyyy-MM-dd HH:mm}' -f $state, $Machine, $Now))
    foreach ($b in $Diff.Bad) { $lines.Add(('{0} {1}: {2}' -f $b.Status, $b.Name, $b.Detail)) }
    foreach ($ok in $Diff.Recovered) { $lines.Add(('RECOVERED {0}: {1}' -f $ok.Name, $ok.Detail)) }
    $okCount = @($Current | Where-Object Status -eq 'OK').Count
    $lines.Add(('{0} of {1} checks OK' -f $okCount, @($Current | Where-Object Status -ne 'SKIP').Count))
    return ($lines -join "`n")
}

Export-ModuleMember -Function New-BotCheck, Test-BotTcpPort, Test-BotHttp, Get-BotHeartbeatResults, Compare-BotHeartbeat, Format-BotHeartbeatAlert
