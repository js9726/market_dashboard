# Making the standby PC the 24/7 bot box

Decided with Jie on 2026-11-30 (task `jie_wiki/agent-system/work/bot-box-standby-host-20261130/`):

- The standby PC becomes the **full 24/7 box**: moomoo OpenD, IBKR TWS, the six broker
  tasks, the private Claude bot (Discord **and** Telegram, Jie only) and the heartbeat.
- WALPLUS-ASUS goes back to being the work PC, with the broker tasks and the bot removed.
- Heartbeat: a no-AI check every 2 hours plus one Claude review every 3 hours; alerts go to
  both Telegram and Discord.

Added with Jie on 2026-12-03 (task `jie_wiki/agent-system/work/content-station-20261203/`):

- The standby PC is signed in with its **own Claude subscription**, not Jie's main account.
- It is also the **content station**: a Claude desktop session that stays open, with screen
  control (CapCut), Chrome and that account's connectors. The bot hands content jobs to it.
  Approved Telegram IDs and Discord friends may use it, so the standby holds **no Walplus
  secrets**, and screen control is **never** granted to TWS or moomoo.
- **Brokers are installed on both PCs.** The six broker tasks run enabled on the standby
  only. WALPLUS-ASUS keeps OpenD, TWS and the tasks installed but **disabled**, for manual
  checks (see "Manual broker runs on WALPLUS-ASUS").
- Jie works on both PCs at the same time. Keep them in step with
  `jie_wiki/scripts/sync-workspace.ps1` (see "Working on both PCs").

Do the phases in order. Two rules decide everything: **only one machine runs the six broker
tasks**, and **only one machine runs the bot token** (two would answer every message
twice). Disable on the old machine *before* enabling on the new one.

## Phase 0 - on WALPLUS-ASUS, before touching the standby

1. Commit and push every repository (the bootstrap clones from GitHub). Check with
   `powershell -NoProfile -ExecutionPolicy Bypass -File jie_wiki\scripts\sync-workspace.ps1 -Mode end`:
   every row must show Ahead 0. Unsaved files stay behind on this PC.
2. Export a fresh migration bundle **without Walplus secrets** (an old kit folder goes stale):
   `powershell -NoProfile -ExecutionPolicy Bypass -File jie_wiki\scripts\migration\export-migration-bundle.ps1 -Profile content-station`.
   Leave `-IncludeAgentAuth` off: the standby signs in with its own Claude subscription.
   Move the `.jiebundle` and the `-kit` folder by USB, never through Drive or chat, and send
   the passphrase separately.
3. Note what only you can do on the new PC: moomoo and IBKR logins, the Claude sign-in
   (the standby's own subscription), and the two bot tokens.

## Phase 1 - prepare the standby PC (nothing live yet)

1. Install Git (`winget install Git.Git`), then bootstrap from the migration kit without
   the broker tasks:
   `powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap-new-pc.ps1 -BundlePath <bundle> -Skip tasks`,
   then the content-station tools (Claude desktop, Chrome, ffmpeg, CapCut, Google Drive):
   `powershell -NoProfile -ExecutionPolicy Bypass -File .\bootstrap-new-pc.ps1 -Only tools -InstallDeps`.
   Do **not** run `-Only tasks` yet.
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

1. **On WALPLUS-ASUS:** disable (do not delete) the six tasks `DashboardBridge`,
   `DashboardOpenDWatchdog`, `IBKRBridge`, `IBKRFlexDaily`, `PaperTraderDaily`,
   `MarketDashboardRefresh`; close OpenD and TWS. They stay installed for manual runs.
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

## Phase 5 - content station (after Phase 3 works)

1. **Claude desktop app:** sign in with the standby's own subscription. Connect only what
   content work needs (for example Higgsfield, Magnific, Google Drive). Do not connect Jie's
   work Gmail, Notion or BigQuery on this account: friends can drive it.
2. **Chrome:** create a profile called `Content Bot` with no personal sign-ins, and add the
   Claude in Chrome extension signed in with the standby's account.
3. **CapCut:** sign in once. CapCut updates itself; `winget upgrade ByteDance.CapCut` also
   works. Screen control may be granted to CapCut and File Explorer only, never to TWS,
   moomoo, a terminal or a password manager.
4. **Google Drive for desktop:** sign in and mirror a `Content Studio` folder with `Inbox`,
   `People/<telegram-or-discord-id>`, `Out`, `Music` (royalty-free only) and `Templates`.
   Mirror the same folder on WALPLUS-ASUS.
5. **Windows:** screen control needs the desktop signed in and unlocked (no lock screen, no
   screen-saver lock). Keep the PC somewhere private.
6. Open Claude Code in `AI codes hub\jie_wiki` and say: "Read
   `agent-system/work/content-station-20261203/handoff.md` and continue." The content lane
   (Telegram/Discord -> bot -> desktop session -> CapCut) is built there, from that task.

## Working on both PCs

- **Start of every session, on either PC:**
  `powershell -NoProfile -ExecutionPolicy Bypass -File jie_wiki\scripts\sync-workspace.ps1 -Mode start`.
  It fast-forwards clean repositories, records the session guard and lists the task records
  the other PC holds. Do not edit those paths.
- **Claiming work:** put `machine: <COMPUTERNAME>` and `paths: <exact paths>` in the task's
  front matter, then commit and push the task record before editing anything else. The
  runtime claims in `agent_control.py` are per machine; the pushed record is what the other
  PC sees.
- **End of every session:** commit, then
  `powershell -NoProfile -ExecutionPolicy Bypass -File jie_wiki\scripts\sync-workspace.ps1 -Mode end -Push`.
  Unsaved files and unpushed commits are invisible to the other PC.
- **Media** (photos, videos, outputs, music) lives in Google Drive `Content Studio`, never in
  git. **Secrets** move only in a re-exported bundle.
- Claude memory, connectors and artifacts belong to each Claude account and are not shared
  between the two subscriptions.

## Manual broker runs on WALPLUS-ASUS

OpenD and TWS stay installed on WALPLUS-ASUS for checks. moomoo allows one OpenD session per
account, and two bridges would post duplicate state, so:

- Read-only checks (the OpenD client, the TWS window, the dashboard) are always fine.
- To run a broker task here by hand: disable it on the standby first, then here
  `Enable-ScheduledTask <name>`, `Start-ScheduledTask <name>`, wait for it to finish,
  `Disable-ScheduledTask <name>`; then re-enable it on the standby. Never leave both enabled.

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
