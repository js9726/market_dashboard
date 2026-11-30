# Making the standby PC the 24/7 bot box

Decided with Jie on 2026-11-30 (task `jie_wiki/agent-system/work/bot-box-standby-host-20261130/`):

- The standby PC becomes the **full 24/7 box**: moomoo OpenD, IBKR TWS, the six broker
  tasks, the private Claude bot (Discord **and** Telegram, Jie only) and the heartbeat.
- WALPLUS-ASUS goes back to being the work PC, with the broker tasks and the bot removed.
- Heartbeat: a no-AI check every 2 hours plus one Claude review every 3 hours; alerts go to
  both Telegram and Discord.

Do the phases in order. Two rules decide everything: **only one machine runs the six broker
tasks**, and **only one machine runs the bot token** (two would answer every message
twice). Disable on the old machine *before* enabling on the new one.

## Phase 0 - on WALPLUS-ASUS, before touching the standby

1. Commit and push `jie_wiki` and `market_dashboard` (the bootstrap clones from GitHub).
2. Export a fresh migration bundle (an old kit folder goes stale):
   `jie_wiki/scripts/migration/export-migration-bundle.ps1` - see that folder's README.
3. Note what only you can do on the new PC: moomoo and IBKR logins, the Claude sign-in,
   and the two bot tokens.

## Phase 1 - prepare the standby PC (nothing live yet)

1. Bootstrap from the migration kit: `bootstrap-new-pc.ps1` (repositories, Python, Node,
   Bun, Claude Code, secrets bundle). Do **not** run `-Only tasks` yet.
2. Claude Code: sign in, then make the sign-in suitable for unattended use:
   `claude setup-token` (a normal sign-in expires every few weeks and the bot would go
   silent; the heartbeat review now warns when it is close).
3. Power and Windows (the bot and both heartbeat tasks run only while you are signed in):
   - never sleep or hibernate on AC; turn off "turn off hard disk";
   - automatic sign-in (netplwiz or Autologon) so a reboot comes back by itself;
   - BIOS "restore on AC power loss" = on, if the board has it;
   - Windows Update active hours outside 21:00-05:00 MYT (US session).
4. Run the read-only check and fix what it reports:
   `powershell -NoProfile -ExecutionPolicy Bypass -File packages\bot-box\check-readiness.ps1`
5. If the Windows user name or Python path differs from `C:/Users/jiesh` and
   `C:/Python314`, update the two runner rules in `private-bot.settings.json` and
   `heartbeat-review.settings.json` (and the status line command) in one commit; the
   policy tests check both stay in step.

## Phase 2 - move the brokers (the dangerous overlap; do it in one sitting)

Full procedure: `jie_wiki/agent-system/archive/new-pc-migration/second-machine-brief.md`,
"Failover". In short:

1. **On WALPLUS-ASUS:** disable the six tasks `DashboardBridge`, `DashboardOpenDWatchdog`,
   `IBKRBridge`, `IBKRFlexDaily`, `PaperTraderDaily`, `MarketDashboardRefresh`; close
   OpenD and TWS.
2. **On the standby:** install OpenD and TWS, sign in, enable the TWS API on 7496
   (read-only is enough), confirm `~/.config/dashboard-bridge.toml`, then
   `bootstrap-new-pc.ps1 -Only deps -InstallDeps` and `-Only tasks -InstallScheduledTasks`.
3. Check the dashboard shows one coherent position set (no duplicates).

## Phase 3 - move the bot

1. **On WALPLUS-ASUS:** `install-private-bot.ps1 -Uninstall`, `configure-discord.ps1 -Clear`,
   `configure-telegram.ps1 -Clear` (if it was ever set there), `install-heartbeat.ps1 -Uninstall`.
2. **On the standby**, from `market_dashboard\packages\bot-box`:
   1. `install-private-bot.ps1` - designates this PC, installs the Discord and Telegram
      channel plugins (off for ordinary sessions) and the logon task.
   2. `configure-discord.ps1 -UserId <your Discord ID>` - paste the existing bot token at
      the hidden prompt (Developer Portal > Bot > Reset Token if you no longer have it).
   3. Telegram: @BotFather `/newbot` (copy the token), @userinfobot (your numeric ID), then
      `configure-telegram.ps1 -UserId <your Telegram ID>` and paste the token.
   4. Control panel (`control-panel.ps1`): set yourself as owner; keep any friends you had.
   5. `Start-ScheduledTask BotBoxPrivateClaude`, then DM "status" on Discord and on Telegram.
   6. `install-heartbeat.ps1 -Test` - you should get a "Bot box heartbeat" message on both
      apps. Then run `heartbeat-review.ps1` once by hand and check the Claude report arrives.

## Phase 4 - confirm and leave it

- Within 2 hours the script heartbeat has run once (it says nothing when all is well);
  within 3 hours you get the first Claude review.
- `heartbeat-check.ps1 -NoSend` prints every check on demand.
- Logs: `%USERPROFILE%\.claude\bot-box\logs\` (`private-bot-*.log`, `heartbeat-*.log`).

## What the heartbeat watches

| Check | FAIL / WARN means |
|---|---|
| Bot session, bot logon task | the Claude bot is down or would answer twice |
| moomoo OpenD (11111), IBKR TWS (7496/4001) | broker data and the bot's book answers are unavailable |
| The six broker tasks | missing, disabled or last run failed |
| Internet (Telegram API), dashboard, Command Hub (if hosted here) | the box is offline or a service is down |
| Disk C:, pending Windows restart, uptime | maintenance needed |
| Claude review failing | signed out, usage limit, or crash: the chat bot is probably down too |

Alerts fire on a new problem, on recovery, and as a reminder every 12 hours while a problem
lasts. A healthy run sends nothing. The Claude review always sends its short report.

## Failing back

Reverse Phase 2 and 3: disable and remove here first, push, and only then re-enable on
WALPLUS-ASUS. Never have both machines running the broker tasks or the bot.
