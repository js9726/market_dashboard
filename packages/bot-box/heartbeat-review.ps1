<#
.SYNOPSIS
  Bot-box heartbeat, Claude part. Runs every 3 hours from the BotBoxHeartbeatReview task.

.DESCRIPTION
  Runs one headless Claude Code turn on Jie's subscription (claude -p) with
  heartbeat-review-prompt.md and heartbeat-review.settings.json, then sends Claude's answer
  to Jie on Telegram and Discord (lib\BotBoxNotify.psm1).

  The review session is separate from the chat bot and deliberately weaker: dontAsk mode,
  only Read/Glob/Grep and the trusted read-only tool runner (positions, orders), every
  deny rule of the chat bot plus Write/Edit/web/Chrome, and both channel plugins OFF so it
  can never log in a second Discord or Telegram bot.

  If Claude cannot run (signed out, usage limit, crash) that failure itself is sent as an
  alert: a silent review would hide exactly the problem the heartbeat exists to catch.

  -NoSend   run the review and print the message without sending it
  Log: %USERPROFILE%\.claude\bot-box\logs\heartbeat-YYYYMMDD.log
#>
[CmdletBinding()]
param(
    [string]$WikiRoot = (Join-Path $env:USERPROFILE 'AI codes hub\jie_wiki'),
    [int]$TimeoutMinutes = 15,
    [switch]$NoSend
)

$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Import-Module (Join-Path $here 'lib\BotBoxPanel.psm1') -Force
Import-Module (Join-Path $here 'lib\BotBoxNotify.psm1') -Force
$paths = Get-BotBoxPaths
New-Item -ItemType Directory -Force -Path $paths.LogDir | Out-Null
function Write-HbLog { param([string]$Message)
    $line = '{0:yyyy-MM-dd HH:mm:ss} review {1}' -f (Get-Date), $Message
    Add-Content -Path (Join-Path $paths.LogDir ('heartbeat-{0:yyyyMMdd}.log' -f (Get-Date))) -Value $line
    Write-Host $line
}
function Send-Or-Print { param([string]$Text)
    if ($NoSend) { Write-Host "`n--- would send ---`n$Text"; return }
    foreach ($s in (Send-BotBoxAlert -Text $Text)) { Write-HbLog "sent $s" }
}

$marker = Join-Path $paths.StateDir 'designated-host.txt'
$designated = if (Test-Path $marker) { (Get-Content -Path $marker -TotalCount 1).Trim() } else { '' }
if ($designated -ne $env:COMPUTERNAME -and -not $NoSend) { Write-HbLog "not the designated bot box ($env:COMPUTERNAME); skipped"; exit 0 }

$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Send-Or-Print "Heartbeat review FAILED on $env:COMPUTERNAME: claude is not on PATH, so no Claude review ran."
    exit 1
}

$prompt = Get-Content -Raw -Path (Join-Path $here 'heartbeat-review-prompt.md')
$settings = Join-Path $here 'heartbeat-review.settings.json'
$out = Join-Path $env:TEMP ('bot-box-review-{0}.txt' -f [guid]::NewGuid())
$err = "$out.err"
Set-Location $WikiRoot
# Run as a child process so a hung turn can be stopped after the timeout. The native
# installer gives claude.exe; an npm install gives a .cmd shim, which needs cmd /c when
# output is redirected.
$claudeExe = (Get-Command claude).Source
$claudeArgs = @('-p', '--permission-mode', 'dontAsk', '--settings', "`"$settings`"", '--output-format', 'text')
if ($claudeExe -notmatch '\.exe$') { $claudeArgs = @('/c', "`"$claudeExe`"") + $claudeArgs; $claudeExe = 'cmd.exe' }
$proc = Start-Process -FilePath $claudeExe -ArgumentList $claudeArgs `
    -RedirectStandardInput (New-Item -ItemType File -Path "$out.in" -Value $prompt -Force).FullName `
    -RedirectStandardOutput $out -RedirectStandardError $err -NoNewWindow -PassThru
if (-not $proc.WaitForExit($TimeoutMinutes * 60 * 1000)) {
    try { $proc.Kill() } catch { }
    Send-Or-Print "Heartbeat review FAILED on $env:COMPUTERNAME: the Claude review did not finish in $TimeoutMinutes minutes."
    exit 1
}
$answer = if (Test-Path $out) { (Get-Content -Raw -Path $out).Trim() } else { '' }
$errText = if (Test-Path $err) { (Get-Content -Raw -Path $err).Trim() } else { '' }
Remove-Item -Path $out, $err, "$out.in" -Force -ErrorAction SilentlyContinue

if ($proc.ExitCode -ne 0 -or -not $answer) {
    # Keep only the first line of the error: it names the cause (signed out, usage limit)
    # and never contains a token.
    $why = (($errText -split "`n") | Where-Object { $_.Trim() } | Select-Object -First 1)
    Send-Or-Print ("Heartbeat review FAILED on {0} (exit {1}): {2}`nThe chat bot probably cannot answer either. Fix: sign in again on the bot box (claude setup-token for unattended use)." -f $env:COMPUTERNAME, $proc.ExitCode, $(if ($why) { $why } else { 'no output' }))
    exit 1
}
# Claude's sign-in expiry warning arrives on stderr even when the run succeeds; pass it on.
if ($errText -match 'sign-in ends|setup-token|auth login') {
    $answer += "`nNOTE: Claude sign-in is expiring on the bot box - run  claude setup-token  there."
}
Send-Or-Print $answer
exit 0
