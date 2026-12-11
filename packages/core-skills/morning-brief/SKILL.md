---
name: morning-brief
description: >
  Generate the daily morning market brief for Jie Sheng. Reads today's
  TradingView watchlist and screener results, generates a structured
  StructuredBrief JSON (mood, posture, indices, sectors, industry movers,
  trader lens, standout, watchlist, movers, calendar), and pushes the result
  to the live dashboard so all viewers see it immediately.
  TRIGGER whenever the user says: "run morning brief", "generate brief",
  "morning brief", "market brief", "run brief", "refresh brief", or
  anything implying they want today's market brief generated.
---

# Morning Brief Skill

## Journal artifact and invocation scope

`morning brief` means the latest market condition and sentiment at the current
session time. A bare request runs the market read and broker book; named tickers
or dated focus charts add ticker analysis and persisted verdicts.

Every run produces an HTML journal artifact from its persisted records and measured
inputs. Save the working copy at
`jie_wiki/evidence/trading/daily-runs/<YYYY-MM-DD>/desk.html`; freeze it at session
close as `jie_wiki/wiki/trading/journal/<YYYY-MM-DD>.html`. Later corrections must
be visible. Each ticker dossier includes a peer basket and seven-persona verdict
read-back. Market-only artifacts omit dossiers. Book state must come from broker
reconciliation; derived A-list or fill history alone cannot establish a holding.

The authoring contract is
`jie_wiki/skills/tradingview-daily-screener/references/journal-artifact.md`.
Read it for the full section, receipt, peer-basket and correction requirements.
These local journal requirements do not replace dashboard schema ingestion.

Generates today's market brief using live web data + the TV watchlist and screener results,
then pushes it to the dashboard so Jie and his viewers see it in real time.

---

## DAILY WORKFLOW — two paths

```
PATH A: Claude CLI itself generates the brief (populates the "Claude" tab)
   Step 1  Read TV watchlist via Chrome
   Step 2  Read TV screener top tickers
   Step 3  Claude CLI runs WebSearch against the prompt.md research sections
           → produces a single StructuredBrief JSON object in chat
   Step 4  Pipe the JSON through ingest_to_dashboard.py
           → lands on the Claude tab (provider="claude")

PATH B: python cli_run.py (API-driven, populates DeepSeek/Gemini tabs)
   Reads watchlist from dashboard DB + screener json
   Calls exactly one chosen API (DeepSeek or Gemini); never silently falls back
   Pushes to dashboard as that provider

PATH C: Dashboard refresh buttons
   DeepSeek/Gemini run their exact API lane
   Claude/Codex dispatch their subscription runner and fail closed if unavailable

PATH D: codex_brief_runner.mjs (Codex subscription, populates Codex tab)
```

---

## PATH A — Claude CLI (Claude Code subscription)

> **The push to the dashboard is MANDATORY — always run Step 4.**
> The brief is useless sitting in memory. Step 4 is what puts it live for viewers.

### Step 0.0-PRE — RUN PREFLIGHT. NO RECEIPT, NO BRIEF.

```bash
python preflight.py --broker-mode local    # operator PC; exit 1 = publication BLOCKED
python preflight.py --broker-mode local --themes-capture <run folder>/finviz_groups_capture.txt
```

In a full daily run, `collect_daily_run.py` (tradingview-daily-screener skill) runs
preflight for you and records `preflight_receipt` in the run's completion ledger; the
scheduled weekday 21:00 MYT run starts there.

**Finviz bot check (since 2026-10-20).** Finviz serves a Cloudflare challenge to Python,
so the live `themes` fetch fails with `bot_check`. Open
`https://finviz.com/groups?g=industry&v=210&o=name&st=d1` in a browser, run
`THEMES_CAPTURE_JS` from `preflight.py` on that page, save the returned text as
`finviz_groups_capture.txt` and pass it with `--themes-capture`. Preflight uses it only
when the live fetch fails, the file is under 6 h old and it came from `finviz.com/groups`;
the receipt names the capture and its age. Never hand-type the table.

Everything below used to be prose, and prose is advice an agent skips under time
pressure — which is how six consecutive empty GO lists shipped while cybersecurity was
the #1 industry. `preflight.py` makes the mandatory checks executable and writes
`preflight_receipt.json`. **If it exits non-zero, do not generate a brief. Report the
blocked checks to Jie instead.**

It enforces, in code:

| Check | Hard? | What it catches |
|---|---|---|
| `focus_list` | yes | Scans `jie_wiki/sources/trading/charts/user-captures` for **today/yesterday-dated** charts. **This is Jie's focus list — he snaps charts there deliberately.** Auto-merges them into `watchlist.json`. |
| `watchlist` | yes | Exists, and today's focus names were folded in |
| `themes` | yes | Finviz returns >100 industries. Fewer = **scraper broken, not a flat market** |
| `universe` | yes | Every focus ticker actually reached the classified universe, and flags `UNCLASSIFIED` liquid names |
| `empty_go` | warn | Counts consecutive empty GO lists. **3+ forces the brief to say it may be a broken gate**, name the leading theme, and list green-zone names |
| `broker_protection` | yes if local feed unavailable; warn if verified unprotected | Uses one read-only OpenD trade context for positions + active orders. A failed order query blocks local publication. `UNPROTECTED`/`PARTIALLY-PROTECTED` blocks new risk, not the warning brief. Non-US holdings (e.g. Bursa `MY.*`) and permanent holds are `HOLD-EXEMPT`: reported, never a block (Jie, 2026-10-20). |

Quote the receipt hash in the brief. A brief without one is unverified by definition.

**A preflight PASS or WARN answers ONE question: may a partial market report be published.**
It does not establish chart readiness, IBKR verification, completion of manual research, or
whether any candidate is eligible for GO. Those live in `completion_checks.CheckLedger`, which
tracks `publish_partial_report`, `workflow_complete`, `candidate_go_eligible` and
`new_portfolio_risk` separately, with every check recorded as `completed` / `failed` /
`not_attempted` / `not_applicable` plus timestamp and evidence. Record checks there as you go
and render the ledger into the brief's gap section. `not_attempted` is not `no activity found`.
One of those checks is `carry_forward_reviewed`, and it restricts `workflow_complete`. A
ticker that failed only a gate which re-rolls every session - volume, low-of-day distance,
extension above the 21EMA - is a pending candidate, not a rejection, and must be re-scored
in the next run; so must every live broker position. Run
`carry_forward.py` from the tradingview-daily-screener skill BEFORE scoring and record the
result. NTAP is why: it failed the volume gate four sessions running, was quietly dropped
from the next run's universe, and cleared the gate at 1.89x on the very session that run
was built on. A ticker that is never scored produces no finding, so nothing catches it.

In CI/GitHub/SaaS use `--broker-mode unavailable`: the brief may publish only with
`ORDER-FEED-UNVERIFIED` stated explicitly and may never claim a holding is protected.

**The agent does the clustering, not Jie.** He should never be asked to bucket names by
theme — that is the job this pipeline exists to do, and asking him to do it by eye
reintroduces the exact miss it was built to prevent.

### Step 0.0 — Open TradingView in Chrome — MANDATORY FIRST ACTION

**Do this before Step 0. Every run. No exceptions.**

Open Jie's authenticated TradingView through the Chrome MCP (`mcp__claude-in-chrome__*`,
his real Chrome with the logged-in session) — not the in-app browser, which has no
TradingView login:

```
mcp__claude-in-chrome__navigate  ->  https://www.tradingview.com/watchlists/169793207/
```

Load the core tool set in ONE ToolSearch call before starting:
`select:mcp__claude-in-chrome__tabs_context_mcp,mcp__claude-in-chrome__navigate,mcp__claude-in-chrome__computer,mcp__claude-in-chrome__read_page`

Why this is first and not optional:

- The authenticated chart panel is the ONLY source for `RS Rating`, `U/D Ratio`, `ADR%`,
  `Rel. Vol`, `LoD Price`, `Off 52W High`, and `ATR% Multiple From MA`. None of these exist
  in OpenD klines. On 2026-08-04 a brief scored AVGO from klines alone and missed
  `RS Rating 67.7` / `U/D 1.0` — the two facts that most argued against the trade.
- `tradingview-daily-screener/SKILL.md` already makes the authenticated daily+weekly chart a
  hard gate: **missing either chart caps the ticker at `WATCH`.** The same cap applies here.

Then scan `jie_wiki/sources/trading/charts/user-captures` with `scripts/scan_user_snapshots.py`. Every
newly indexed image is a **user-nominated `PRELIMINARY FOCUS`** candidate for the next US
session and MUST appear in the Focus List — a nomination is never an automatic GO, but it is
never silently dropped either. On 2026-08-04 RBRK and TOST were nominated and never made the
report.

If Chrome MCP cannot reach TradingView, say so explicitly in the brief and cap every affected
ticker at `WATCH`. Do not silently continue on klines alone.

**Charts: use the server-side snapshot route, not a local screenshot.** A screenshot of the
chart returns a blank canvas whenever the Chrome window is not composited - `requestAnimationFrame`
is suspended, so TradingView never sizes its canvases, while the DOM legend and the live price
keep working and make it look like a load failure. Use
`TradingViewApi.takeScreenshot()` plus `fetch_tv_snapshot.py`, per
`jie_wiki/skills/tradingview-daily-screener/references/chart-capture.md`. That route also
recovers `RS Rating`, which has no OpenD equivalent and which earlier runs wrongly recorded as
permanently unavailable.

### Step 0 — Fetch live prices from moomoo OpenD (preferred over yfinance)

Run `fetch_opend_live.py` to get real-time quotes, pre-market data, and RVOL from the
locally running OpenD instance before generating the brief. This replaces stale snapshot
prices with live data and adds pre-market context that yfinance cannot provide.

```powershell
cd "C:\Users\jiesh\AI codes hub\market_dashboard\packages\core-skills\morning-brief"

# Output to a file so Step 3 can read it directly into {live_data_block}
python fetch_opend_live.py --out opend_live.json

# Or: pipe directly and capture for use in the prompt
python fetch_opend_live.py
```

If OpenD is not running (CI / GitHub Actions): skip this step — `cli_run.py` falls back to
yfinance automatically. For manual Claude CLI runs, always do Step 0 first.

The script reads these extra fields for each ticker:
- `pre_price` / `pre_chg` — pre-market price and change % (before 9:30 AM ET)
- `after_price` / `after_chg` — after-hours price and change % (after 4:00 PM ET)
- `rvol` — relative volume vs 10-day average (key entry filter)

**Mid-session RVOL is not the full-day gate.** TradingView's `Rel. Vol` and any cumulative-so-far reading must be divided by the empirical intraday volume fraction before being compared to the 1.5x expansion requirement (at 10:30 ET that fraction is ~0.22, not the 0.15 clock time would suggest). Use the screener's `rvol_effective`. A completed session needs no projection. Before ~10:00 ET treat volume as unestablished. See `jie_wiki/skills/tradingview-daily-screener/references/rvol-normalization.md`.

Enrich the `$FULL_WATCHLIST` with the OpenD tickers if you have them, then proceed to Step 0.5.

### Step 0.5 — Compute index technicals (ATR / RSI / MACD / extension) — MANDATORY

Compute daily-bar technicals for SPY / QQQ / DIA so the brief can grade **entry-risk per index**.
The user needs to know whether chasing index breakouts is dangerous before any setup analysis.

```powershell
python compute_index_technicals.py --tickers SPY,QQQ,DIA
# Optional: include IWM, SMH, etc.
python compute_index_technicals.py --tickers SPY,QQQ,DIA,IWM,SMH
```

This writes `index_technicals.json` containing per-index:
- `atr14`, `ema21`, `ema50`, `ma200`
- `dist_21_atr` / `dist_50_atr` / `dist_200_atr` (distance in ATR units)
- `rsi14` + `overbought` (>70) / `oversold` (<30) flags
- `macd`, `macd_signal`, `macd_hist`, `macd_dir` (RISING/FALLING/FLAT)
- `curving_down` (histogram falling while line > signal — momentum cooling)
- `bear_cross_imminent` (line about to cross below signal)
- `entry_risk` classification per the rubric:

| `entry_risk` | Distance from 21EMA | Meaning |
|---|---|---|
| `EXTREME-EXTENDED` | ≥ +3 ATR | Don't chase — mean reversion ~70% within 5-10 sessions |
| `EXTENDED` | +2 to +3 ATR | Wait for first pullback |
| `FAIR` | +0.5 to +2 ATR | Normal mid-range entry zone |
| `AT-MA` | -0.5 to +0.5 ATR | Favourable entry zone |
| `OVERSOLD-PB` | ≤ -0.5 ATR | Potential reversal play |

The brief's `technicals` field and `technicalsNarrative` MUST cite these numbers and
classify each index. If QQQ shows EXTREME-EXTENDED + RSI > 70 + MACD curving down,
the brief's `posture` should reflect that — typically `WAIT` or `TRIM_TIGHTEN`, not `GO`.

### Step 0.6 — Classify market regime from price, breadth, and feedback — MANDATORY

```powershell
python market_edge.py
python breadth_ma.py --universe sp500 --json
```

`breadth_ma.py` measures TradingView's current `SP:SPX` membership and fails closed when
fewer than 450 names are classified. It is the 5/20/50-day breadth source. `$SPXA50R` is
only a 50-day cross-check; never use it as a 5-day series. Read MCO/MCSI from their actual
charts and do not invent an `x sigma` value unless the underlying series and calculation
window were measured.

Use only these labels:

- `EARLY RECOVERY`: MCO turns positive from an oversold/recent lower-tail condition and
  indices reclaim the 21-day average, but MCSI or broader participation is not confirmed.
- `RISK-ON / CONFIRMED UPTREND`: indices hold above rising key averages, MCSI is above
  zero/rising, and equal-weight breadth, leadership, follow-through and recent valid-trade
  feedback confirm participation.
- `EXTENDED`: structure remains bullish, but price is stretched while breadth or
  leadership stops expanding.
- `RISK-OFF / BREAKDOWN`: indices fail key averages and breadth deteriorates; all below
  the 8/21/50 stack is a hard defensive signal.
- `MIXED/SELECTIVE`: inputs conflict. Never manufacture a confident label.

MCO/MCSI and moving-average structure come mainly from Alex, SRxTrades and Steve Jacobs.
Clement's contribution is the feedback loop: recent valid setups must actually work, and a
shift to chop must reduce exposure immediately. Do not attribute the whole indicator model
to Clement. Source of truth: `jie_wiki/wiki/trading/concepts/market-timing.md`.

For the latest completed US session, inspect the official StockCharts DecisionPoint Chart
Gallery when reachable and apply the committed rules below. The local authoring source is
`jie_wiki/wiki/trading/concepts/decisionpoint-market-edge.md`; deployed runs must not require
that local path. Include this compact read in the market narrative:

`DP CONFIRMATION: <CONFIRMS|DIVERGES|UNAVAILABLE> | trend=<...> | participation=<...> | condition=<...> | asof=<date>`

Collect these images with `python fetch_market_internals.py --run-dir <dated run folder>`,
then OPEN each PNG and read it. Image-only is not unavailable; the DecisionPoint gallery and the
$NYMO/$NYSI charts are plain PNGs over HTTP. Record each chart's own as-of date: the free
McClellan series are END-OF-DAY and show the PREVIOUS session while the market is open.

This is a confirmation lane, not a new regime label or execution feed. Treat 20/50/200 as
slower structural evidence than 8/21/50, and treat overbought/sentiment extremes as warnings
rather than automatic sell signals. The free gallery is S&P 500-only. Daily readings are
confirmed only after the close; label intraday readings `PROVISIONAL`. Never invent or reuse
a stale gallery reading.

### Step 0.7 — Open Holdings Overnight Review — MANDATORY (operator-local)

The watchlist/screener cover **new** opportunities; this step covers the **book you
already hold** — the half the brief historically missed. Before researching new setups,
sweep the live positions for any stop that broke overnight (incl. after-hours) and any
extended winner to trim. Source of truth = **live broker positions**, not the sheet.

```powershell
cd "C:\Users\jiesh\AI codes hub\market_dashboard\packages\core-skills\morning-brief"
# Journaled stops provide plan/R context only. They NEVER prove a broker order exists.
# OPEND_ACC_ID is optional. If set, it narrows get_acc_list() and is never logged.
# If unset, exactly one REAL US account must resolve or the run fails closed.
python holdings_review.py --stops '{"VRT":326.48,"HUT":93.91,"TENB":22.99}'
```

The broker-protection state is one of `PROTECTED-WORKING`, `PROTECTED-QUEUED`,
`PARTIALLY-PROTECTED`, `UNPROTECTED`, `ORDER-FEED-UNVERIFIED`, or `HOLD-EXEMPT`.
Only active sell `STOP`, `STOP_LIMIT`, `TRAILING_STOP`, or `TRAILING_STOP_LIMIT` orders
count. Normal sell limits and cancelled/failed/deleted orders do not. Coverage uses
remaining quantity (`qty - dealt_qty`) against the live position. `aux_price` is the
trigger and `price` is the stop-limit price. Planned R remains
`(last-entry)/(entry-planned_stop)` and is labelled plan math.
Moomoo account selection always calls `get_acc_list()` and passes the uniquely verified
`acc_id` to both read queries. Never fall back to `acc_index`: Moomoo documents that its
ordering can change when accounts are added or closed.

- **IBKR endpoint diagnosis.** `ibkr_bridge.py` now probes the configured host/port before
  connecting and exits 2 with a named cause: `not_running` (no listener on 7496/7497/4001/4002)
  or `wrong_port` (something is listening elsewhere). It connects `readonly=True` and never
  changes an API setting. A refusal means the IBKR book is **UNVERIFIED** - never empty, never
  unprotected, unknown. Starting and logging into TWS/Gateway is Jie's action; nothing else can
  substitute for it.
- **Sweep BOTH brokers (2026-07-09).** `holdings_review.py` covers moomoo only. Jie also
  holds positions at IBKR (account identifier intentionally omitted; e.g. RBRK; ONTO previously), which a moomoo-only
  sweep silently misses. Also run the read-only IBKR dry run:
  `cd "C:\Users\jiesh\AI codes hub\market_dashboard\packages\dashboard-bridge"; & ".venv\Scripts\python.exe" ibkr_bridge.py`
  (no `--post` = dry run; needs TWS at 127.0.0.1:7496). If TWS is down, fail-closed:
  report the IBKR book as UNVERIFIED — never state "no other positions".
- **IBKR Flex verification (Jie, 2026-12-10).** A Flex report under 24 h old counts as
  IBKR verification, and Flex needs no TWS:
  `& ".venv\Scripts\python.exe" ibkr_bridge.py --flex-verify --receipt <run folder>\ibkr_book.json`
  exits 0 only when the report is fresh, its data reaches within 4 days and the query has
  an Open Positions section (exit 3 names what is missing; account IDs are omitted from
  the receipt). Record the result as `ibkr_verification`. Before 2026-12-11 `--flex` exited
  2 at the TWS probe before downloading anything; it no longer probes, and `--flex --post`
  without TWS still refuses to post fills (a positions-less sync would wipe the dashboard).
- **CI / GitHub Actions / SaaS has no broker.** Do not skip the state: run preflight in
  `unavailable` mode and surface `ORDER-FEED-UNVERIFIED`; never infer protection.
- If any holding is `CUT` / `CUT-ON-OPEN` / `WARN`, or you want the full per-holding
  **HOLD / TRIM / CUT** call with the overnight news catalyst and wiki citations, run the
  **trade-analyser skill → Mode C (Open-Holdings Daily/Overnight Review)**, which adds the
  day-by-day + news + verdict and refreshes each held trade on the dashboard.
- Surface a one-line holdings line in the brief's narrative (e.g. "Book: VRT stop broken
  AH on the Broadcom sell-the-news → cut/cut-on-open; HUT/TENB extended, trail") so viewers
  see position risk alongside the market posture. Never place or modify orders — give the
  levels; the operator executes.

### Step 0.8 — THEME RADAR — MANDATORY (this step exists because it was missed)

**Failure this prevents (2026-08-05).** Cybersecurity ran **+40% to +102% over three months**
while SPY did +7.3%. It is the operator's single largest thematic exposure — OKTA, NET, CRWD,
PANW, ZS, TENB, RBRK all appear in his journal. The brief never named it once across **six
consecutive sessions (2026-07-21 -> 2026-08-04), every one of which produced an EMPTY GO list.**
`CIBR` was in `_DEFAULT_TICKERS` the entire time. The quote was fetched every morning and
discarded, because `sectorsThemes` was only ever populated with sector ETFs. This was an
analysis gap, not a data gap. Do not let it recur.

**Sector ETF != theme.** XLK does not tell you cybersecurity is leading. Neither does the
screener's `industry` field — `Packaged Software` covers VEEV, TOST, CRWD and ZS, which trade
nothing alike. Compute the theme explicitly.

**0.8a — Rank themes by relative strength.** For each theme below pull the proxy ETF plus 2-4
constituents, and compute 1W / 1M / 3M return **relative to SPY**. Rank descending. A theme is
LEADING when its 1M and 3M both beat SPY and its proxy ETF is above a rising 21EMA.

| Theme | Proxy | Constituents |
|---|---|---|
| Cybersecurity | `CIBR`, `HACK` | CRWD, PANW, ZS, OKTA, NET, FTNT, S, CYBR, TENB, RBRK |
| Semis / AI silicon | `SMH` | NVDA, AVGO, AMD, MRVL, ALAB, CRDO, ARM |
| Software / SaaS | `IGV` | SNOW, DDOG, MDB, VEEV, TOST, U |
| Nuclear / power | `NLR` | CEG, LEU, SMR, TLN, VRT |
| Crypto-adjacent | `WGMI` | HUT, CIFR, GLXY, CRCL, IREN |
| Quantum / space | — | IONQ, RGTI, ASTS, RKLB |
| Biotech / health | `XBI`, `IBB`, `XLV` | **INDICATOR ONLY - see 0.8c** |

**0.8b — Derive the theme of HIS OWN book — AUTOMATICALLY, never from a hand-typed list.**

```bash
python theme_radar.py --book OKTA,FFIV,MTLS      # Finviz auto-classifies every ticker
python finviz_classify.py --industries           # all 144 industries ranked by 1M
```

`finviz_classify.py` pulls sector/industry per ticker from Finviz (30-day cache) and joins it
to the live 144-industry performance ranking. **A hardcoded theme->ticker dict is forbidden as
the primary classifier** — Jie flagged 2026-08-05 that any ticker missing from such a map falls
through as "unthemed", which is the identical stale-list failure that caused the original
cyber blind spot. The curated `THEMES` map in `theme_radar.py` is an OVERLAY that only adds
resolution (e.g. "cybersecurity" is finer than Finviz's `Software - Infrastructure`); it never
gates coverage. Report each holding's industry, its **rank out of 144**, and its 1M performance.

Also read live holdings (Step 0.7) plus the journal's
recent tickers and bucket them by theme. Report: *"Your book is currently N% <theme>; that theme
is <LEADING|LAGGING> at <x>% 1M vs SPY <y>%."* If his largest exposure sits in a lagging theme,
say so plainly. If a LEADING theme has zero representation in his book, say that too - that is
the miss that generates FOMO.

**0.8b-ii — Chrome MCP Finviz read is a DEFAULT SECOND SOURCE, not just a fallback.**

Every run, in parallel with the scripts, open Finviz in the operator's authenticated Chrome
and capture it — `mcp__claude-in-chrome__navigate` then `get_page_text`, plus a
`computer{action:"screenshot"}` saved alongside the run artifacts:

```
https://finviz.com/groups.ashx?g=industry&v=210&o=-perf1m     # industry leadership
https://finviz.com/quote.ashx?t=<TICKER>                      # per-name confirmation
```

Two independent reads of the same fact. **If the scripted number and the Chrome read
disagree, trust Chrome** (it sees the page after JS runs) and report the divergence — that
disagreement is itself the early warning that the parser has broken again. The screenshot is
the audit trail: a claim about industry leadership should be provable from a saved image, not
only from a regex that may have silently started returning nothing.

**Also mandatory: refresh `watchlist.json` from the live TradingView watchlist in Step 0.0.**
It is a CACHE, never a maintained list. On 2026-08-05 the screener universe held 47 tickers
and **none** of CRWD/NET/DDOG/PANW/ZS/OKTA/TENB/S/HPE/FFIV while cybersecurity was the #1
industry — holdings + screener alone **cannot see the operator's theme**. The file warns when
it is >3 days stale; a stale watchlist is a reported gap, never a silent one.

**Red flags that mean the scraper broke — escalate to Chrome immediately:**
`parsed 0 industries`, or `UNCLASSIFIED` on a liquid common stock. Never substitute a sector
ETF for missing industry data — that is the exact lens error that hid cybersecurity for six
sessions. A zero-row parse is a BROKEN SCRAPER, not a flat market.

**Legacy note (kept deliberately):**

Finviz changed its markup **twice on 2026-08-05** — the quote page moved to
`a.quote-header_category`, and the groups table moved to a client-rendered JSON blob.
The scripts parse the JSON and **fail loudly** rather than returning blanks. If you see
`parsed 0 industries` or `UNCLASSIFIED` on liquid common stock, the scraper is broken:

1. **Escalate to Chrome MCP** — open `https://finviz.com/groups.ashx?g=industry&v=210`
   and `https://finviz.com/quote.ashx?t=<TICKER>` in the operator's authenticated Chrome
   (`mcp__claude-in-chrome__navigate` + `get_page_text`) and read the rendered values.
   Chrome sees the page after JS runs, so it survives markup changes that break regex.
2. **Never substitute a sector ETF** for the missing industry data — that is the exact
   lens error that hid cybersecurity for six sessions.
3. **Say so in the brief.** A missing industry read is a stated gap, never a silent blank.

A zero-row parse is a BROKEN SCRAPER, not a flat market. `build_data.py` returned empty
industry lists for an unknown period before this was caught, and downstream that is
indistinguishable from a quiet tape.

**0.8c — Health/biotech is an indicator, never an auto-theme.** Defensive pharma leading is a
risk-off tell. Exclude health from theme-driven GO promotion unless the operator explicitly
opts in, per `wiki/` medical-theme doctrine. (Verified 2026-08-05: XLV +0.1% 1M vs cyber +5.4%
to +21.7% - the exclusion was correct.)

**0.8d — Extension gate on every theme name.** Compute `(price - EMA21) / ATR14`. Operator's own
216-trade record:

| Zone | Verdict | Evidence |
|---|---|---|
| `< 0.5 ATR` (at/below MA) | HALF SIZE, requires volume expansion + close confirmation | n=17, PF **0.31** |
| `0.5 - 2.5 ATR` | GREEN - full size | n=35, PF **1.69 - 4.31** |
| `> 2.5 ATR` | **BLOCKED** | n=6, **0 wins** |

A LEADING theme whose names are all `>2.5 ATR` is a theme to WAIT on, not chase. Say that
explicitly rather than promoting an extended name because the theme is hot.

**0.8d-ii — the gate is SETUP-SCOPED, not universal (2026-08-05).** The table above governs
`BO-CB` / `BO-VCP` / `PB-21EMA` / `MA-PULLBACK` / `CONTINUATION`. It does **NOT** apply to
`EP-FRESH` / `EP-SECOND` / `ORH-INTRADAY` / `POST-GAP-VCP`. An EP is *defined* as a 10%+
catalyst gap, which lands price 3-5 ATR above the 21EMA on the gap bar **every time** — the
gate returns BLOCKED for every EP that meets its own entry criteria, so it is a constant, not
a filter. The `n=6, 0 wins` bucket also contains exactly one EP-FRESH trade, so the statistic
does not transfer. For an EP use: **trigger = opening-range high (1m/5m/60m), stop = low of
day**. Two related mis-applications to avoid on an EP: the **RS-Rating floor** (an EP creates
RS; the rating lags — it is a SEPA/VCP filter) and the **$250M / $1B average-dollar-volume
tiers** (position-size filters — judge liquidity against the intended size, not an absolute
floor). What still refuses an EP is its own quality filters (gap size, volume surge, catalyst
quality, gapping into resistance, fresh-vs-late) plus the **setup-agnostic regime / traction /
portfolio caps** — an `EXTENDED` regime's 0% new-risk cap binds an EP exactly as it binds a
breakout, and that is the correct place to say no. Source of truth:
`jie_wiki/wiki/trading/concepts/entry-methods.md` § "The 21EMA extension gate is setup-scoped, not universal".
Origin: INTA 2026-08-05 was scored PASS 35/100 by stacking three gates that do not govern EPs;
re-scored correctly as EP-FRESH it was 67/100 WATCH.

**0.8d-iii — INDUSTRY PROXY BOARD — MANDATORY, print it in every brief.**

```bash
python industry_proxies.py
python industry_proxies.py --tickers IGV,SMH,CIBR
```

A one-month industry rank cannot distinguish a broken group from a group consolidating
before a reclaim. For every industry in play, report its chartable proxy, price and ATR
distance versus the 21dma, five-session 21dma slope, and state (`HOLDING`, `UNDERCUT`,
`LOST`, or `EXTENDED`). Industry rank may cap the Theme score, but it cannot by itself veto
an `MA-RECLAIM`, `PB-21EMA`, or undercut-and-reclaim entry. A pullback into a rising 21dma
on contracting volume is constructive.

When no clean ETF exists (currently Computer Hardware and Communication Equipment), mark
the proxy `loose`, name the constituents, and do not silently substitute a broad sector ETF.
Source of truth: `jie_wiki/wiki/trading/concepts/entry-methods.md` and `industry_proxies.py`.

**0.8e — Market-edge confluence (operator's A+ setup).** Flag a name only when ALL FOUR hold:

1. Pullback **holds the moving averages** (launchpad intact)
2. **Volume dries up on the pullback** - contraction, not distribution
3. **RS holds or rises while the market drops** - the deciding tell
4. **Theme is performing** (ex-health)

Absent any one, it is WATCH, not GO.

**0.8f — Empty-GO-list self-check - HARD REQUIREMENT.** If the GO list is empty for a
**third consecutive session**, the brief MUST state:

> "GO list empty N sessions running. This may be a broken gate rather than a quiet tape.
> Leading theme is <X> at <y>% 1M. Names in the 0.5-2.5 ATR green zone right now: <list>."

Six straight empty GO lists while cyber ran +40-102% is a system defect, not selectivity.
Never present a persistently empty GO list as market caution without this check.

**0.8g — Honesty contract.** End every brief with what was NOT verified: charts not opened,
feeds stale, catalysts unconfirmed, themes not scanned. An unstated gap reads as a cleared
check. Never imply coverage that did not happen.

### Step 1 — Read Jie's TV Watchlist via Chrome

Navigate Chrome to the watchlist URL. The user must be logged in to TradingView in Chrome.

```
URL: https://www.tradingview.com/watchlists/169793207/
```

Use `get_page_text` or `read_page` to extract all visible ticker symbols from the watchlist panel.
Parse them into a clean comma-separated list, e.g. `NVDA, TSLA, AAPL, ...`.

Store as `$WATCHLIST_TICKERS`.

If Chrome is unavailable or the page requires login (Step 0.0 should already have established the session — treat a failure here as a data gap to report, not a silent fallback):
- Fall back to the dashboard DB: `GET https://market-dashboard-ivory.vercel.app/api/watchlist/export`
  with `Authorization: Bearer <BRIEF_INGEST_KEY>` (key is in `.env.local`).
- If still unavailable, proceed with the screener tickers only (Step 2).

### Step 2 — Read today's TV Screener top tickers

Navigate Chrome to each screener and note the top 5 tickers visible:

| Screener | URL |
|---|---|
| Top Gainer | https://www.tradingview.com/screener/1R7JpXRD/ |
| Best Winners | https://www.tradingview.com/screener/CE7LsGK3/ |
| Premarket Movers | https://www.tradingview.com/screener/BDYpp0Ef/ |
| VCP USA 200MA | https://www.tradingview.com/screener/491EL1gR/ |

Combine top tickers from all screeners, deduplicate, and merge with `$WATCHLIST_TICKERS`.
Store the merged list as `$FULL_WATCHLIST` (personal + screener extras, deduplicated).

Before promoting any screener ticker to `GO`, apply the catalyst-source gate from `jie_wiki/wiki/trading/concepts/ticker-catalyst-analysis.md`: recent events, insider/institutional activity, peer/sector trend, next catalysts, analyst actions, and source gaps must be present or explicitly unavailable. Medical/biotech/healthcare/FDA-driven names are rotation/speculation indicators first and stay `WAIT` unless company stage, catalyst, peer confirmation, binary risk, and insider read are clear.

If Chrome is unavailable, fall back to the cached `tv_screeners.json` from the last daily run — but state in the brief that the screener read was cached, and cap any ticker whose authenticated chart was never opened at `WATCH`.

### Step 3 — Claude CLI generates the StructuredBrief itself

This step is what makes PATH A populate the **Claude** tab on the dashboard.
Claude CLI is the generator here — not Gemini, not DeepSeek. `cli_run.py` calls
external provider APIs and is used in PATH B; do NOT use it in this step.

1. **Read the prompt template** at `packages/core-skills/morning-brief/prompt.md`.
2. **Read the trader profiles** at `packages/core-skills/_shared/trader-profiles.json`
   so the `traderLens` and `movers[].traderLens` fields use the correct seven names.
3. **Fill the prompt slots locally:**
   - `{date_str}` — today's date in Malaysia time (MYT = UTC+8).
   - `{watchlist_str}` — `$FULL_WATCHLIST` from Steps 1–2.
   - `{live_data_block}` — **use OpenD output from Step 0 if available** (read `opend_live.json`
     or the stdout from `fetch_opend_live.py`). If Step 0 was skipped, call the EXISTING helper `build_data.fetch_cnn_fear_greed()` (or
     `cli_run._fetch_fear_and_greed()`) - never hand-roll the request. CNN returns
     HTTP 418 to a bare User-Agent; both helpers already send the Referer/Origin
     header set that passes the bot check and call yfinance as
     fallback, OR leave a brief "unavailable" stub. Do not hold up Step 3 on data fetching —
     the WebSearch in Step 4 will fill any gaps.
4. **Use your WebSearch tool** to research the sections enumerated in `prompt.md`
   (indices/breadth/sectors/industry movers/earnings/economic calendar/Fear & Greed).
   Every numeric value you emit must be traceable to a citation you actually fetched.
5. **Emit a single JSON object** matching the StructuredBrief schema (the schema is
   described inline in `prompt.md`). No prose, no markdown — JSON only.

### Step 4 — Push the Claude-generated JSON to the Claude tab

`ingest_to_dashboard.py` defaults `BRIEF_PROVIDER` to `"claude"`, so a plain pipe lands
on the Claude tab. Save the JSON from Step 3 to disk first (so the push is reproducible
and the JSON is auditable), then ingest:

```powershell
cd "C:\Users\jiesh\AI codes hub\market_dashboard\packages\core-skills\morning-brief"

# write the JSON Claude produced in Step 3 to a file (PowerShell heredoc):
@'
{ "mood": {...}, "breadth": {...}, ... full StructuredBrief ... }
'@ | Out-File -Encoding utf8 brief_output.json

# push as provider=claude (the default)
python ingest_to_dashboard.py brief_output.json
```

Bash / WSL equivalent:

```bash
cd "/c/Users/jiesh/AI codes hub/market_dashboard/packages/core-skills/morning-brief"
cat > brief_output.json <<'EOF'
{ "mood": {...}, "breadth": {...}, ... full StructuredBrief ... }
EOF
python ingest_to_dashboard.py brief_output.json
```

**Confirm in chat:**
> `✓ Ingested as provider='claude', bucketAt=<ISO>`

Dashboard viewers see the updated **Claude** chip within ~60 seconds (the poll interval).

If you only need to refresh DeepSeek/Gemini, jump to PATH B. For Codex, use PATH D.

---

## PATH B — `cli_run.py` (refreshes DeepSeek / Gemini API tabs)

Use this for the approved paid API lanes. Each invocation calls exactly one
provider and pushes the result under that provider. A missing key or failed call
stops that run; it never spends through a different vendor. Claude and Codex are
subscription-only and are not available through this command.

```bash
cd "C:\Users\jiesh\AI codes hub\market_dashboard\packages\core-skills\morning-brief"

# DeepSeek — fast, cheap intraday refresh (no web search)
python cli_run.py --provider deepseek --post

# Gemini — pre-market run, Search Grounding gives richer citations
python cli_run.py --provider gemini --post --tv-watchlist "NVDA,TSLA,AAPL,..."

# Override watchlist with specific tickers
python cli_run.py --provider deepseek --post --watchlist "NVDA,TSLA,AAPL,COIN"
```

Watchlist resolution order:
1. `--watchlist` flag (if provided)
2. `--tv-watchlist` flag (tickers extracted from Chrome, passed by Claude CLI)
3. `WATCHLIST=...` in `.env.local`
4. Dashboard DB (`/api/watchlist/export` — your saved watchlist)
5. Top tickers from `tv_screeners.json` (always merged in as extras)

---

## PATH C — Dashboard "Refresh" button (no terminal needed)

Log in as owner → Conviction Desk → click **"Refresh DeepSeek"** (or Gemini/Codex/Claude).

DeepSeek/Gemini use their exact paid API lane. Claude/Codex dispatch their
subscription runner. If dispatch is unavailable or the Codex computer is offline,
the button reports that condition and does not fall back to a paid API.

## PATH D — Codex subscription runner

Run `node codex_brief_runner.mjs` (or `npm run brief:codex`) on the operator
computer. It uses the logged-in Codex subscription, writes provider=`openai` for
the existing Codex tab identity, and never reads `OPENAI_API_KEY`.

---

## What viewers (friends) see

Anyone you promote to `allowed` role in `/admin` can:
- Open the dashboard URL
- See the live brief, indices, trader lens, standout, breadth panels, TV screener hits
- See live quotes (updated every 5 min by GitHub Actions Yahoo fallback)

They do NOT see the Watchlist Editor (owner-only panel).
They cannot trigger re-runs.

---

## Full pre-market routine (recommended order)

```bash
# 1. Generate fresh breadth scan (5-10 min, optional — GitHub Actions does this too)
cd apps/market_dashboard_backend
python scripts/breadth_scan.py --out-dir data

# 2. Fetch TV screener results + auto-score top 5
python scripts/tv_screener_fetch.py --out-dir data

# 3. Sync data to Next.js public folder
cd ../../apps/market_dashboard
npm run sync:market

# 4. Refresh the approved API tabs via PATH B
cd ../../packages/core-skills/morning-brief
python cli_run.py --provider gemini --post
python cli_run.py --provider deepseek --post
```

Then run Claude CLI to refresh the **Claude** tab via PATH A:
```
run morning brief
```
Claude CLI uses its own WebSearch tool, emits a StructuredBrief JSON, and pipes
it through `ingest_to_dashboard.py` (which defaults to provider=claude).

To refresh Codex too, run `npm run brief:codex` on the logged-in operator computer.

---

## Journal v2 contract — the brief MUST comply

Source of truth: `jie_wiki/evidence/trading/journal-backfills/ai-managed-trading-journal-v2/spec.md`
(approved by Jie 2026-08-04). The morning brief feeds the journal, so it uses the same
vocabulary and the same caps. Divergence here is a defect, not a style choice.

**Regime labels — use these exact five. No invented labels.**

`EARLY RECOVERY` | `RISK-ON / CONFIRMED UPTREND` | `EXTENDED` | `RISK-OFF / BREAKDOWN` | `MIXED/SELECTIVE`

Conflicting signals produce `MIXED/SELECTIVE`. Never a confident-sounding hybrid.
(Observed defect 2026-08-04: a brief shipped `CAUTIOUSLY-RISK-ON`, which is not a valid label.)

**Personal Traction overlay — always state it; it is separate from the regime.**

`YELLOW` is the default (max 0.5% new trade risk). `GREEN` needs 2 of the last 3 compliant
trades at +1R or protected with positive combined R (0.75–1.0%). `RED` halves risk
0.5% -> 0.25% -> 0.125%. A -5% month-to-date drawdown blocks new risk entirely while GO
candidates stay visible. Rule-breaking trades cannot prove positive traction.
(Observed defect 2026-08-04: the brief carried no traction label at all.)

**Portfolio caps — the allowed risk is the LOWEST of conviction tier, setup cap, regime,
traction, portfolio, and event caps.**

| Regime | Total new/open risk |
|---|---|
| Risk-Off | 0 |
| Early Recovery | 0.5% |
| Risk-On | up to 3.0% |
| Extended | 0 new |

Conviction 70-84 -> max 0.5%; 85-89 -> 0.75%; 90-100 -> 1.0%. A PROBE (65-69) takes **half the GO allocation, 0.25%**. Bands recalibrated 2026-09-22 - the old GO >= 75 fired once in 46 verdicts while 16 of 18 calls went up; see wiki/trading/traders/trader-styles.md. The regime cap above and the 7-8% single-name stop cap both bind before the band does.

**GO lifecycle.** An early scan produces `PRELIMINARY FOCUS` only. An execution GO needs a
refresh within 60 minutes before the open or during the session, and deterministic gates
revalidated every 15 minutes in Jie's active window. Untriggered signals expire at the close;
no new paper entries after 00:00 MYT; no automated premarket paper entries at all.

**Owner / validator.** The first of Claude or Codex to complete the full brief owns the
session; the other validates later. One owner GO is sufficient. A factual error or hard-gate
failure blocks it — a judgment difference alone is recorded as `JUDGMENT_DIFFERS` and does
NOT cancel the owner's GO.

**Broker protection.** Any live position without full remaining active protective-order
quantity is `UNPROTECTED` or `PARTIALLY-PROTECTED` and blocks new live risk — except
`HOLD-EXEMPT` holdings, which are reported but never fail anything closed: permanent holds
(currently MTLS; see `jie_wiki/wiki/trading/companies/materialise.md`) and every non-US
holding, identified by the broker code's market prefix (e.g. `MY.5306`), never by a dot in
the ticker, since US symbols such as `BRK.B` contain dots too. Jie decided this on
2026-10-20: the Malaysian holdings sit outside the US swing book. A queued full-quantity stop is
`PROTECTED-QUEUED`, never mislabeled broker-working. A journal/planned stop cannot change
any of these states. An unavailable local order feed blocks publication; CI/SaaS renders
`ORDER-FEED-UNVERIFIED` and never makes a protected claim. The OpenD check covers the
moomoo US book only; the separate IBKR dry run remains required before describing the
whole book.

## Files

| File | Purpose |
|------|---------|
| `prompt.md` | Prompt template — `{date_str}` and `{watchlist_str}` slots |
| `handler.py` | `build_prompt()` — renders the prompt |
| `handler.ts` | TypeScript version — used by Next.js server routes |
| `cli_run.py` | End-to-end CLI runner (generate + push) |
| `compute_index_technicals.py` | Daily-bar EMA8/21/50 + ATR + extension + entry-risk (get_cur_kline; reused by holdings_review) |
| `holdings_review.py` | **Step 0.7** — one-snapshot live positions + protective-order reconciliation, separate planned-stop R, quotes and after-hours review (operator-local) |
| `ingest_to_dashboard.py` | Standalone push — reads JSON file → POST to ingest API |
| `_env_loader.py` | Auto-loads `.env.local` so no shell profile setup needed |
| `schema.json` | JSON-schema for skill inputs |
| `knowledge.md` | Editorial format notes |

---

## Trader-style framework (7 lenses)

| Handle | Style |
|---|---|
| @markminervini | SEPA/VCP — Stage 2 uptrend only |
| @Clement_Ang17 | 21EMA pullbacks — liquid leaders only |
| @jfsrev (Jeff) | Mechanical — RVOL + tight LoD required |
| @TedHZhang | Institutional — three-pillar thesis |
| @SRxTrades | Technical swing — breakout or MA pullback |
| @PrimeTrading_ | Momentum — 21dma pullbacks only |
| @Qullamaggie | Breakouts + Episodic Pivots — LOD stop |
| Composite | Synthesised actionable verdict |

Full `styleShort` definitions are in `apps/market_dashboard/src/lib/brief/trader-profiles.ts`.
