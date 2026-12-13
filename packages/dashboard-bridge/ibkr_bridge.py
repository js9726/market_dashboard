"""
ibkr_bridge.py — Interactive Brokers bridge for Market Dashboard.

Connects to IB Gateway / TWS via ib_insync and syncs positions, fills, and
equity to /api/bridge/sync — the same endpoint used by the MooMoo bridge.
Both brokers can sync independently; the server deduplicates by alias and
brokerFillId so running both simultaneously is safe.

Quick start:
    python ibkr_bridge.py                   # dry-run (no POST)
    python ibkr_bridge.py --post            # one-shot sync
    python ibkr_bridge.py --run             # polling loop (every sync.interval_sec)
    python ibkr_bridge.py --backfill        # backfill all fills (dry)
    python ibkr_bridge.py --backfill --months 24 --post   # backfill + POST
    python ibkr_bridge.py --flex            # Flex Web Service fills (dry; no TWS needed)
    python ibkr_bridge.py --flex-verify --receipt ibkr_book.json
                                            # is the IBKR book verified by a fresh Flex report?

The Flex Web Service is HTTPS to IBKR, not the local TWS/Gateway socket, so --flex and
--flex-verify run with TWS closed. Only the modes that read the socket (default sync,
--run, --backfill, and the positions snapshot that --flex --post needs) probe it.

Config file: ~/.config/dashboard-bridge.toml
    The [ibkr] section must be present (see dashboard-bridge.example.toml).
    All other sections ([dashboard], [sync]) are shared with the MooMoo bridge.

IB Gateway must be running and have API access enabled before running this.
See packages/dashboard-bridge/docs/IBKR_SETUP.md for step-by-step instructions.
"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import logging.handlers
import math
import re
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

LOG_PATH = Path.home() / ".ibkr-bridge.log"


# ── Logging ───────────────────────────────────────────────────────────────────

def setup_logging(file_log: bool = True) -> None:
    """stderr always; the rotating home-folder log only when `file_log` (daemon modes).

    --flex-verify passes file_log=False: the dailies collector captures stderr in the
    run folder, and a verification run must not write outside the paths it claimed.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)

    if not file_log:
        return
    try:
        fh = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass


log = logging.getLogger("ibkr_bridge")


# ── Config augmentation (IBKR-specific keys) ──────────────────────────────────

@dataclass(frozen=True)
class IBKRConfig:
    host: str
    port: int
    client_id: int
    fill_lookback_days: int
    # IBKR Flex Web Service (for full trade history — the socket API only serves
    # the current day's executions). Set both in the [ibkr] config to use --flex.
    flex_token: str | None = None
    flex_query_id: str | None = None


def _load_config_with_ibkr():
    """
    Load the shared dashboard-bridge config and attach an IBKRConfig to it.

    The [ibkr] section in dashboard-bridge.toml:
        [ibkr]
        host = "127.0.0.1"
        port = 4002            # 4002 = IB Gateway paper, 4001 = live, 7497 = TWS paper, 7496 = TWS live
        client_id = 10         # any unused clientId (1-32 recommended for bridges)
        account_alias = "IBKR main"   # must match a UserBrokerAccount.alias on the dashboard
        broker_type = "IBKR"
        fill_lookback_days = 1
    """
    try:
        from bridge.config import load_config
    except ImportError:
        # Allow running from outside the package dir with explicit path.
        sys.path.insert(0, str(Path(__file__).parent))
        from bridge.config import load_config

    try:
        import tomllib  # Python 3.11+
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore
        except ImportError:
            sys.exit("tomli not installed — `pip install tomli` (Python <3.11).")

    import os
    from bridge.config import DEFAULT_CONFIG_PATH

    config_path = (
        Path(os.environ["DASHBOARD_BRIDGE_CONFIG"])
        if "DASHBOARD_BRIDGE_CONFIG" in os.environ
        else DEFAULT_CONFIG_PATH
    )

    with config_path.open("rb") as f:
        raw = tomllib.load(f)

    ibkr_raw = raw.get("ibkr", {})
    if not ibkr_raw:
        sys.exit(
            "No [ibkr] section found in dashboard-bridge.toml.\n"
            "See dashboard-bridge.example.toml for a template."
        )

    # Override [broker] section values with IBKR-specific ones so the shared
    # DashboardClient POSTs the correct alias and brokerType.
    os_environ_backup = {}
    account_alias = ibkr_raw.get("account_alias", "IBKR main")
    broker_type = ibkr_raw.get("broker_type", "IBKR")

    # Monkey-patch the raw dict so load_config() picks up IBKR broker values.
    raw["broker"] = {
        "account_alias": account_alias,
        "type": broker_type,
    }
    # Write the patched config to a temp TOML in memory and pass as path.
    # Simpler: load_config() reads the same file, so we override via env vars
    # or just call load_config() normally and fix up the result.
    cfg = load_config(config_path)

    # Attach IBKRConfig as an extra attribute (dataclass is frozen, use object.__setattr__).
    fill_lookback = int(ibkr_raw.get("fill_lookback_days", cfg.sync.fill_lookback_days))
    ibkr_cfg = IBKRConfig(
        host=str(ibkr_raw.get("host", "127.0.0.1")),
        port=int(ibkr_raw.get("port", 4002)),
        client_id=int(ibkr_raw.get("client_id", 10)),
        fill_lookback_days=fill_lookback,
        flex_token=str(ibkr_raw["flex_token"]) if ibkr_raw.get("flex_token") else None,
        flex_query_id=str(ibkr_raw["flex_query_id"]) if ibkr_raw.get("flex_query_id") else None,
    )

    # Re-create a Config-like object with the broker alias/type replaced.
    # We use the existing dataclasses and just replace the broker section.
    from dataclasses import replace
    from bridge.config import BrokerConfig
    cfg = replace(cfg, broker=BrokerConfig(account_alias=account_alias, type=broker_type))

    # Attach ibkr sub-config as a plain attribute on the frozen dataclass.
    # Since Config is frozen we can't .ibkr = … so we wrap it.
    return cfg, ibkr_cfg


# ── Single sync cycle ─────────────────────────────────────────────────────────

def _sync_once(cfg, ibkr_cfg, dry: bool = False) -> bool:
    """Fetch from IBKR and POST to the dashboard. Returns True on success."""
    from bridge.ibkr_adapter import IBKRSync
    from bridge.client import DashboardClient

    # Temporarily attach ibkr_cfg to cfg so IBKRSync can read it.
    _attach_ibkr(cfg, ibkr_cfg)

    syncer = IBKRSync(cfg)
    try:
        snapshot = syncer.fetch()
    except Exception as e:
        log.exception("IBKR fetch failed: %s", e)
        return False

    positions = snapshot["positions"]
    fills = snapshot["fills"]
    equity = snapshot.get("equity")

    log.info(
        "Fetched %d positions, %d fills, equity=%s from IBKR",
        len(positions), len(fills),
        f"${equity['totalAssets']:.2f} {equity['currencyCode']}" if equity else "n/a",
    )

    if dry:
        log.info("Dry run — not posting to dashboard.")
        log.info("Broker alias: %s | brokerType: %s", cfg.broker.account_alias, cfg.broker.type)
        log.info("Sample position: %s", positions[0] if positions else "n/a")
        log.info("Sample fill: %s", fills[0] if fills else "n/a")
        log.info("Equity snapshot: %s", equity)
        return True

    client = DashboardClient(cfg)
    result = client.sync(positions, fills, equity=equity)
    log.info("Sync result: %s", result)
    try:
        from bridge.portfolio_quotes import maybe_refresh_portfolio_quotes

        quote_result = maybe_refresh_portfolio_quotes(cfg)
        if quote_result.get("skipped"):
            log.debug("Portfolio quote refresh skipped: %s", quote_result.get("skipped"))
        elif quote_result.get("ok"):
            log.info("Portfolio quote refresh result: %s", quote_result)
        else:
            log.warning("Portfolio quote refresh failed: %s", quote_result)
    except Exception as e:
        log.warning("Portfolio quote refresh failed (non-fatal): %s", e)
    return bool(result.get("ok"))


# ── Polling loop ──────────────────────────────────────────────────────────────

def _loop(cfg, ibkr_cfg) -> None:
    log.info("Starting IBKR bridge loop — interval %ds", cfg.sync.interval_sec)

    stop = {"stop": False}

    def handle(_signum: int, _frame: object) -> None:
        log.info("Stop signal received — exiting after current cycle.")
        stop["stop"] = True

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)

    while not stop["stop"]:
        try:
            _sync_once(cfg, ibkr_cfg)
        except Exception:
            log.exception("Sync cycle failed")
        for _ in range(cfg.sync.interval_sec):
            if stop["stop"]:
                break
            time.sleep(1)


# ── Backfill ──────────────────────────────────────────────────────────────────

def _backfill(cfg, ibkr_cfg, months: int, post: bool, out: str) -> None:
    """
    Pull all fills up to `months` months ago and optionally POST them.

    IBKR's reqExecutions / ib.fills() only returns executions from the current
    session (since the API connection was established). For a deep historical
    backfill we use reqHistoricalTrades (IB API 9.80+) via ib.reqHistoricalTrades().
    If that is unavailable (older GW), we fall back to ib.fills() and warn.
    """
    try:
        from ib_async import IB, ExecutionFilter
    except ImportError:
        try:
            from ib_insync import IB, ExecutionFilter
        except ImportError:
            sys.exit("No IBKR client lib installed. Run: pip install ib_async")

    log.info("Starting IBKR backfill — %d months", months)
    _attach_ibkr(cfg, ibkr_cfg)

    ib = IB()
    ib.connect(
        host=ibkr_cfg.host,
        port=ibkr_cfg.port,
        clientId=ibkr_cfg.client_id + 1,  # use a different clientId for backfill
        timeout=15,
        readonly=True,
    )

    rows: list[dict[str, Any]] = []
    try:
        rows = _fetch_backfill_fills(ib, months)
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass

    buys = sum(1 for r in rows if r["side"] == "BUY")
    total_fees = sum(r["fees"] for r in rows if r.get("fees") is not None)
    log.info(
        "[backfill] %d fills (buys=%d sells=%d) | fee coverage %d/%d | total fees $%.2f",
        len(rows), buys, len(rows) - buys,
        sum(1 for r in rows if r.get("fees") is not None), len(rows),
        total_fees,
    )

    if post:
        from bridge.client import DashboardClient
        client = DashboardClient(cfg)
        result = client.sync(positions=[], fills=rows)
        log.info("[backfill] POSTed %d fills → %s | result: %s", len(rows), cfg.dashboard.url, result)
    else:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2)
        log.info("[backfill] wrote %d rows → %s (use --post to ingest)", len(rows), out)


def _fetch_backfill_fills(ib, months: int) -> list[dict[str, Any]]:
    """
    Pull historical executions from IBKR.

    Primary: reqExecutions with an ExecutionFilter covering the date range.
    IBKR only returns up to 7 days of executions via reqExecutions in a
    single call. We iterate in 7-day windows going back `months` months.

    Note: ib.fills() only returns executions for the current API session
    (since the last GW start). reqExecutions is persistent and returns up to
    7 days of history per call — we walk backwards in 7-day chunks.
    """
    try:
        from ib_async import ExecutionFilter
    except ImportError:
        from ib_insync import ExecutionFilter
    from bridge.ibkr_adapter import _normalize_ticker, execution_time_utc

    seen: dict[str, dict[str, Any]] = {}
    end = datetime.datetime.now(datetime.timezone.utc)
    total_days = max(7, months * 30)

    chunks = (total_days + 6) // 7
    for i in range(chunks):
        chunk_end = end - datetime.timedelta(days=7 * i)
        chunk_start = chunk_end - datetime.timedelta(days=7)

        ef = ExecutionFilter(
            clientId=0,  # 0 = all clients
            time=chunk_start.strftime("%Y%m%d %H:%M:%S"),
        )
        try:
            fills = ib.reqExecutions(ef)
        except Exception as e:
            log.warning("[backfill] reqExecutions chunk %d failed (non-fatal): %s", i, e)
            continue

        for fill in fills:
            ex = fill.execution
            cr = fill.commissionReport
            contract = fill.contract
            exec_id = str(ex.execId)
            if exec_id in seen:
                continue

            executed_at = execution_time_utc(ex.time)
            if executed_at is None:
                log.error("[backfill] unusable fill time %r for execId %s — skipping", ex.time, exec_id)
                continue

            side_raw = str(ex.side).upper()
            if side_raw in ("BOT", "BUY"):
                side = "BUY"
            elif side_raw in ("SLD", "SELL"):
                side = "SELL"
            else:
                continue

            fees: float | None = None
            if cr is not None:
                raw_comm = getattr(cr, "commission", None)
                if raw_comm is not None:
                    try:
                        c = float(raw_comm)
                        if c < 10_000.0:
                            fees = round(c, 4)
                    except (TypeError, ValueError):
                        pass

            currency = (getattr(contract, "currency", None) or "USD").upper()
            seen[exec_id] = {
                "brokerFillId": exec_id,
                "ticker": _normalize_ticker(contract),
                "side": side,
                "qty": float(ex.shares),
                "price": float(ex.price),
                "executedAt": executed_at.isoformat(),
                "fees": fees,
                "currency": currency,
            }

    rows = sorted(seen.values(), key=lambda r: r["executedAt"])
    return rows


# ── Flex Query backfill (full trade history) ─────────────────────────────────

# Flex reports trade times as New York wall-clock with no zone in the string.
# Checked 2026-10-22: Flex "20261020;125357" is the PLTR execution that
# reqExecutions reports at 16:53:57Z, and RBRK and CLOU line up the same way.
FLEX_TZ = ZoneInfo("America/New_York")


def _flex_datetime(t) -> str | None:
    """ISO-8601 UTC timestamp from a Flex <Trade>'s date/time fields, or None.

    Reading Flex times as UTC put fills 4-5 h early. A record with no time of
    day returns None rather than a guessed time: the server never rewrites a
    stored fill, so a wrong time would stick.
    """
    raw = getattr(t, "dateTime", None) or getattr(t, "tradeDateTime", None)
    date = getattr(t, "tradeDate", None) or getattr(t, "reportDate", None)
    tm = getattr(t, "tradeTime", None)
    s = None
    if raw:
        s = str(raw).replace(";", " ").replace("T", " ")
    elif date and tm is not None:
        # FlexReport.extract(parseNumbers=True) turns "093523" into 93523.
        tm = str(tm)
        s = f"{date} {tm.zfill(6) if tm.isdigit() else tm}"
    if s:
        for fmt in ("%Y%m%d %H%M%S", "%Y%m%d %H:%M:%S",
                    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H%M%S"):
            try:
                d = datetime.datetime.strptime(s.strip(), fmt)
            except ValueError:
                continue
            return d.replace(tzinfo=FLEX_TZ).astimezone(datetime.timezone.utc).isoformat()
    return None


def _flex_trade_to_fill(t):
    """Map an IBKR Flex <Trade>/<TradeConfirm> record to the bridge fill shape."""
    def g(*names):
        for n in names:
            v = getattr(t, n, None)
            if v not in (None, ""):
                return v
        return None

    symbol = g("symbol", "underlyingSymbol")
    raw_side = str(g("buySell", "side") or "").upper()
    side = "BUY" if raw_side.startswith("BUY") else "SELL" if raw_side.startswith("SELL") else None
    if not symbol or side is None:
        return None
    try:
        qty = abs(float(g("quantity", "shares") or 0))
        price = float(g("tradePrice", "price") or 0)
    except (TypeError, ValueError):
        return None
    if qty == 0:
        return None
    fees_raw = g("ibCommission", "commission")
    try:
        fees = abs(float(fees_raw)) if fees_raw is not None else None
    except (TypeError, ValueError):
        fees = None
    fill_id = g("ibExecID", "tradeID", "transactionID", "ibOrderID")
    executed_at = _flex_datetime(t)
    if executed_at is None:
        log.error("[flex] no usable trade time for %s %s (execId %s) — skipping", symbol, side, fill_id)
        return None
    return {
        "brokerFillId": str(fill_id) if fill_id else None,
        "ticker": str(symbol).upper(),
        "side": side,
        "qty": qty,
        "price": price,
        "executedAt": executed_at,
        "fees": fees,
        "currency": str(g("currency") or "USD"),
    }


class FlexUnavailable(RuntimeError):
    """The Flex report could not be fetched; the message names why (never the token)."""


DEFAULT_FLEX_RECEIPT = Path.home() / ".ibkr-flex-receipt.json"

# Jie, 2026-12-10: a Flex report counts as IBKR verification when it is under a day old.
FLEX_MAX_AGE_HOURS = 24.0
# A report whose data ends more than this many calendar days ago describes an old book,
# however recently it was generated (long weekends + one holiday fit inside four days).
FLEX_MAX_DATA_LAG_DAYS = 4
# whenGenerated comes from IBKR's clock, not this PC's: a statement up to this many minutes
# ahead of now is clock skew; further ahead is refused as a future-dated report.
FLEX_CLOCK_SKEW_MINUTES = 5.0


def _download_flex(ibkr_cfg: IBKRConfig):
    """Fetch the configured Flex query. Raises FlexUnavailable with a token-free reason."""
    if not ibkr_cfg.flex_token or not ibkr_cfg.flex_query_id:
        raise FlexUnavailable(
            "no flex_token + flex_query_id in the [ibkr] config (docs/IBKR_SETUP.md, Flex Query setup)")
    try:
        from ib_async import FlexReport
    except ImportError:
        try:
            from ib_insync import FlexReport
        except ImportError:
            raise FlexUnavailable("no IBKR client lib installed (pip install ib_async)") from None

    # The query ID and token identify Jie's account setup: neither goes in a log line.
    log.info("Downloading the configured IBKR Flex report ...")
    try:
        return FlexReport(token=ibkr_cfg.flex_token, queryId=ibkr_cfg.flex_query_id)
    except Exception as e:  # network, IBKR error code, malformed XML
        raise FlexUnavailable(f"Flex download failed ({_flex_error_reason(e)})") from None


# IBKR Flex Web Service error codes (Flex Web Service guide). Only these codes and their
# fixed wording reach a receipt or log; the SDK's own message text never does, because it
# can echo the request URL, the token, the query ID or account details.
FLEX_ERROR_CODES = {
    "1001": "statement could not be generated at this time",
    "1003": "statement is not available",
    "1004": "statement is incomplete at this time",
    "1005": "settlement data is not ready at this time",
    "1006": "FIFO P/L data is not ready at this time",
    "1007": "MTM P/L data is not ready at this time",
    "1008": "MTM and FIFO P/L data is not ready at this time",
    "1009": "the server is under heavy load",
    "1010": "legacy Flex queries are no longer supported",
    "1011": "service account is inactive",
    "1012": "token has expired",
    "1013": "IP restriction",
    "1014": "query is invalid",
    "1015": "token is invalid",
    "1016": "account is invalid",
    "1017": "reference code is invalid",
    "1018": "too many requests",
    "1019": "statement generation in progress, try again shortly",
    "1020": "invalid request or unable to validate request",
    "1021": "statement could not be retrieved at this time",
}


def _flex_error_reason(e: BaseException) -> str:
    """An allowlisted, identifier-free reason for a Flex download failure."""
    found = re.findall(r"(?<!\d)(10\d\d)(?!\d)", str(e))
    for code in found:
        if code in FLEX_ERROR_CODES:
            return f"IBKR error {code}: {FLEX_ERROR_CODES[code]}"
    # Only the exception's class name: a safe, fixed identifier (TimeoutError, ...).
    return f"{type(e).__name__}; IBKR message withheld"


def _flex_when_generated(raw: str | None) -> datetime.datetime | None:
    """FlexStatement whenGenerated ("20261211;015907", New York wall clock) as UTC."""
    if not raw:
        return None
    s = str(raw).replace(";", " ").replace("T", " ").strip()
    for fmt in ("%Y%m%d %H%M%S", "%Y%m%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            d = datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
        return d.replace(tzinfo=FLEX_TZ).astimezone(datetime.timezone.utc)
    return None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _finite(v) -> float | None:
    """A finite float, or None (NaN and Infinity are not numbers here)."""
    x = _num(v)
    return x if x is not None and math.isfinite(x) else None


# Receipt metadata copied from the Flex XML comes from fixed lists; anything else (a query
# name, a custom period, free text that could carry an account identifier) is withheld.
FLEX_QUERY_TYPES = frozenset({"AF", "TCF"})
FLEX_PERIODS = frozenset({
    "Today", "LastBusinessDay", "LastWeek", "LastMonth", "LastQuarter", "LastYear",
    "Last7CalendarDays", "Last30CalendarDays", "Last90CalendarDays", "Last365CalendarDays",
    "WeekToDate", "MonthToDate", "QuarterToDate", "YearToDate",
})
FLEX_SECTIONS = frozenset({
    "AccountInformation", "ChangeInNAV", "EquitySummaryInBase", "CashReport", "OpenPositions",
    "Trades", "TradeConfirms", "Transfers", "CashTransactions", "CorporateActions",
    "InterestAccruals", "OpenDividendAccruals", "ChangeInDividendAccruals",
    "MTMPerformanceSummaryInBase", "FIFOPerformanceSummaryInBase", "SecuritiesInfo",
    "ConversionRates", "OptionEAE", "PriorPeriodPositions", "NetStockPositionSummary",
    "StmtFunds", "UnbundledCommissionDetails", "ChangeInPositionValues", "ComplexPositions",
    "SalesTaxes", "TransactionTaxes", "FxPositions", "UnsettledTransfers", "SLBActivities",
    "TierInterestDetails", "HardToBorrowDetails", "RoutingCommissions",
})
# Position fields keep their own patterns (the book needs its symbols), and every retained
# string is also checked against the report's own account identifiers and their shape.
_SAFE_SYMBOL = re.compile(r"^[A-Za-z0-9 .\-/+&]{1,40}$")
_SAFE_CATEGORY = re.compile(r"^[A-Z]{2,8}$")
_SAFE_CURRENCY = re.compile(r"^[A-Z]{3}$")
_ACCOUNT_SHAPE = re.compile(r"\b[A-Z]{1,3}\d{5,9}\b")


def _safe(raw, pattern: re.Pattern) -> str | None:
    s = str(raw or "").strip()
    return s if pattern.match(s) else None


def _listed(raw, allowed: frozenset) -> str | None:
    s = str(raw or "").strip()
    return s if s in allowed else None


def _account_strings(root) -> set:
    """Every account identifier or alias the report carries, to keep out of the receipt."""
    out = set()
    for el in root.iter():
        for k, v in el.attrib.items():
            if k in ("accountId", "acctAlias", "account", "accountAlias") and str(v).strip():
                out.add(str(v).strip())
    return out


def _covers(summary: list, detail) -> bool:
    """Is lot/detail row `detail` the same instrument as some Summary row? Contract IDs
    decide when both rows carry one (a different conid is a different contract); symbol +
    asset category is the fallback only when either side lacks a conid."""
    conid = str(detail.get("conid") or "").strip()
    key = (str(detail.get("symbol") or "").strip(), str(detail.get("assetCategory") or "").strip())
    for a in summary:
        sc = str(a.get("conid") or "").strip()
        if conid and sc:
            if conid == sc:
                return True
            continue
        if key[0] and key == (str(a.get("symbol") or "").strip(), str(a.get("assetCategory") or "").strip()):
            return True
    return False


def flex_verification(root, now: datetime.datetime | None = None,
                      max_age_hours: float = FLEX_MAX_AGE_HOURS) -> dict:
    """Does this Flex report verify the IBKR book? Returns the receipt; never raises.

    Verified needs all of these, for EVERY FlexStatement (one per account):

    - generated under ``max_age_hours`` ago and not after now (FLEX_CLOCK_SKEW_MINUTES of
      IBKR-versus-PC clock skew allowed);
    - data ending between FLEX_MAX_DATA_LAG_DAYS ago and today (New York dates);
    - its own Open Positions section (one account's section never covers another);
    - that section at Summary level: a book of LOT rows only, a lot row whose instrument
      has no Summary row, or a row without a readable symbol and a finite position is
      unreadable, not empty; prices, where given, are finite;
    - every row that carries a reportDate dated inside the statement window.

    Without its section an account says nothing about what it holds, so the book stays
    UNVERIFIED - an absent section is never "no positions". Account identifiers, the query
    name and other free text are left out of the receipt on purpose: metadata comes from
    fixed lists, position fields match fixed patterns, and a receipt in which any of the
    report's account identifiers (or an account-shaped string) still appears is withheld.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    statements = list(root.iter("FlexStatement"))
    receipt: dict[str, Any] = {
        "source": "ibkr_flex",
        "checked_at": now.isoformat(timespec="seconds"),
        "query_type": _listed(root.attrib.get("type"), FLEX_QUERY_TYPES),
        "statements": len(statements),
        "max_age_hours": max_age_hours,
        "clock_skew_allowance_minutes": FLEX_CLOCK_SKEW_MINUTES,
        "max_data_lag_days": FLEX_MAX_DATA_LAG_DAYS,
        "account_ids_omitted": True,
        "free_text_omitted": True,
    }

    account_strings = _account_strings(root)

    def scrubbed(rec: dict) -> dict:
        """Last guard: no account identifier or account-shaped string in any retained
        value. A hit withholds the whole receipt rather than redacting around it."""
        text = json.dumps(rec, default=str)
        if any(re.search(rf"(?<![A-Za-z0-9]){re.escape(a)}(?![A-Za-z0-9])", text)
               for a in account_strings) or _ACCOUNT_SHAPE.search(text):
            return {"source": "ibkr_flex", "checked_at": rec["checked_at"], "verified": False,
                    "reason": "an account identifier appeared in a field copied from the report; "
                              "receipt withheld",
                    "account_ids_omitted": True, "free_text_omitted": True, "positions": []}
        return rec

    def fail(reason: str) -> dict:
        receipt.update(verified=False, reason=reason)
        return scrubbed(receipt)

    if not statements:
        return fail("Flex response has no FlexStatement (query returned no account data)")

    with_section = [s.find("OpenPositions") is not None for s in statements]
    tags = {str(child.tag) for s in statements for child in s}
    first_from = _flex_date(statements[0].attrib.get("fromDate"))
    receipt.update(
        period=_listed(statements[0].attrib.get("period"), FLEX_PERIODS),
        from_date=first_from.strftime("%Y%m%d") if first_from else None,
        sections=sorted(tags & FLEX_SECTIONS),
        other_sections=len(tags - FLEX_SECTIONS),
        positions_section=all(with_section),
        statements_with_positions_section=sum(with_section),
        positions=[],
        trades_in_period=sum(1 for s in statements for _ in s.iter("Trade")),
    )

    k = len(statements)
    generated = [_flex_when_generated(s.attrib.get("whenGenerated")) for s in statements]
    if any(g is None for g in generated):
        return fail("whenGenerated missing or unreadable, so the report's age is unknown")
    ages = [(now - g).total_seconds() / 3600.0 for g in generated]
    oldest = min(generated)
    receipt.update(generated_at_utc=oldest.isoformat(timespec="seconds"),
                   age_hours=round(max(ages), 2),
                   statement_generated_at_utc=[g.isoformat(timespec="seconds") for g in generated],
                   statement_age_hours=[round(a, 2) for a in ages])
    for n, a in enumerate(ages, 1):
        if a < -FLEX_CLOCK_SKEW_MINUTES / 60.0:
            return fail(f"statement {n} of {k} is dated {-a * 60:.0f} min in the future "
                        f"(clock skew allowance {FLEX_CLOCK_SKEW_MINUTES:g} min); check the clock")
        if a >= max_age_hours:  # "under a day old" (Jie): exactly 24 h is not under
            return fail(f"statement {n} of {k} is {a:.1f} h old (must be under {max_age_hours:g} h)")
    age_h = max(ages)

    today_ny = now.astimezone(FLEX_TZ).date()
    earliest = today_ny - datetime.timedelta(days=FLEX_MAX_DATA_LAG_DAYS)
    stmt_dates = []
    for n, s in enumerate(statements, 1):
        d = _flex_date(s.attrib.get("toDate"))
        if d is None:
            return fail(f"statement {n} of {k} has no readable toDate, "
                        "so its data's as-of date is unknown")
        if d > today_ny:
            return fail(f"statement {n} of {k} has data to {d.isoformat()}, after today "
                        f"({today_ny.isoformat()}, New York)")
        if d < earliest:
            return fail(f"statement {n} of {k}: report data ends {d.isoformat()}, "
                        f"{(today_ny - d).days} days ago (limit {FLEX_MAX_DATA_LAG_DAYS})")
        f = _flex_date(s.attrib.get("fromDate"))
        if f is not None and f > d:
            return fail(f"statement {n} of {k} starts {f.isoformat()}, after its end {d.isoformat()}")
        stmt_dates.append(d)
    to_date = min(stmt_dates)
    receipt.update(to_date=to_date.strftime("%Y%m%d"), data_lag_days=(today_ny - to_date).days)

    if not any(with_section):
        return fail(
            "fresh Flex report, but the query has no Open Positions section, so it cannot "
            "show what is held. Jie: add 'Open Positions' (Summary) to the bridge's Flex "
            "query (Client Portal > Performance & Reports > Flex Queries)")
    if not all(with_section):
        return fail(
            f"only {sum(with_section)} of {k} account statements carry an Open "
            "Positions section; an account without one is unverified, not empty")

    positions = []
    for n, (s, stmt_date) in enumerate(zip(statements, stmt_dates), 1):
        rows = [p.attrib for p in s.find("OpenPositions").iter("OpenPosition")]
        for a in rows:   # every row, Summary or lot, inside the statement window
            if a.get("reportDate"):
                rd = _flex_date(a.get("reportDate"))
                if rd is None or rd > stmt_date or rd < earliest:
                    return fail(f"statement {n} has an Open Positions row dated outside the "
                                f"statement window ({earliest.isoformat()} to {stmt_date.isoformat()})")
        summary = [a for a in rows if a.get("levelOfDetail") in (None, "", "SUMMARY")]
        detail = [a for a in rows if a.get("levelOfDetail") not in (None, "", "SUMMARY")]
        if rows and not summary:
            return fail(
                f"statement {n}'s Open Positions has only LOT rows; set the section's level "
                "of detail to Summary (a lot-only book cannot be read as positions)")
        uncovered = [a for a in detail if not _covers(summary, a)]
        if uncovered:
            return fail(f"statement {n} has {len(uncovered)} lot row(s) whose instrument has no "
                        "Summary row; that position would be missing from the book")
        for a in summary:
            qty = _finite(a.get("position"))
            symbol = _safe(a.get("symbol"), _SAFE_SYMBOL)
            if not symbol or qty is None:
                return fail(f"statement {n} has an Open Positions row without a readable symbol "
                            "and a finite position")
            if symbol in account_strings or _ACCOUNT_SHAPE.search(symbol):
                return fail(f"statement {n} has an Open Positions row whose symbol looks like an "
                            "account identifier")
            prices = {}
            for key, attr in (("mark_price", "markPrice"), ("cost_basis_price", "costBasisPrice")):
                raw = a.get(attr)
                if raw in (None, ""):
                    prices[key] = None
                    continue
                prices[key] = _finite(raw)
                if prices[key] is None:
                    return fail(f"statement {n} has an Open Positions row whose {attr} is not "
                                "a finite number")
            category, currency = a.get("assetCategory"), a.get("currency")
            if category not in (None, "") and _safe(category, _SAFE_CATEGORY) is None:
                return fail(f"statement {n} has an Open Positions row with an unreadable asset category")
            if currency not in (None, "") and _safe(currency, _SAFE_CURRENCY) is None:
                return fail(f"statement {n} has an Open Positions row with an unreadable currency")
            positions.append({
                "symbol": symbol,
                "asset_category": _safe(category, _SAFE_CATEGORY),
                "quantity": qty,
                "mark_price": prices["mark_price"],
                "cost_basis_price": prices["cost_basis_price"],
                "currency": _safe(currency, _SAFE_CURRENCY),
            })
    receipt["positions"] = sorted(positions, key=lambda p: p["symbol"])
    receipt.update(verified=True,
                   reason=f"Flex report {age_h:.1f} h old, data to {to_date.isoformat()}, "
                          f"{k} statement(s), {len(positions)} open position(s)")
    return scrubbed(receipt)


def _flex_date(raw: str | None) -> datetime.date | None:
    """A Flex date ("20261210" or "2026-12-10"; a ";time" suffix is ignored)."""
    s = str(raw or "").split(";")[0].strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def write_flex_receipt(receipt: dict, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(receipt, indent=2, default=str) + "\n", encoding="utf-8")
    return p


def _flex_verify(ibkr_cfg: IBKRConfig, receipt_path: str | Path) -> int:
    """--flex-verify: write the receipt; exit 0 when verified, 3 when not."""
    try:
        report = _download_flex(ibkr_cfg)
        rec = flex_verification(report.root)
    except FlexUnavailable as e:
        rec = {"source": "ibkr_flex", "verified": False, "reason": str(e),
               "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
               "account_ids_omitted": True}
    write_flex_receipt(rec, receipt_path)
    (log.info if rec["verified"] else log.error)(
        "[flex-verify] IBKR book %s: %s (receipt %s)",
        "VERIFIED" if rec["verified"] else "UNVERIFIED", rec["reason"], receipt_path)
    return 0 if rec["verified"] else 3


def _flex_backfill(cfg, ibkr_cfg: IBKRConfig, post: bool, out: str,
                   receipt_path: str | Path | None = None) -> None:
    """Pull full trade history via the IBKR Flex Web Service and POST as fills.

    The live socket API only returns the current day's executions, so Flex is
    the only way to recover older trades. Needs flex_token + flex_query_id in
    the [ibkr] config (create an Activity Flex Query with a Trades section in
    IBKR Account Management + a Flex Web Service token). See docs/IBKR_SETUP.md.

    The download never needs TWS. Posting does: the sync endpoint replaces the
    account's positions, so fills go up only with a live positions snapshot.
    """
    try:
        report = _download_flex(ibkr_cfg)
    except FlexUnavailable as e:
        log.error("%s", e)
        sys.exit(f"{e}")
    if receipt_path:
        rec = flex_verification(report.root)
        write_flex_receipt(rec, receipt_path)
        log.info("[flex] verification receipt %s: %s - %s", receipt_path,
                 "VERIFIED" if rec["verified"] else "UNVERIFIED", rec["reason"])

    try:
        topics = set(report.topics())
    except Exception:
        topics = set()
    log.info("[flex] report topics: %s", ", ".join(sorted(topics)) or "(none)")

    trades = []
    for topic in ("Trade", "TradeConfirm"):
        if topic in topics:
            try:
                recs = list(report.extract(topic, parseNumbers=True))
            except Exception:
                recs = []
            if recs:
                trades = recs
                log.info("[flex] using topic '%s' (%d records)", topic, len(recs))
                break
    if not trades:
        log.warning("[flex] no Trade records found. Add a 'Trades' section to the Flex Query "
                    "and confirm its date range covers your trades.")

    rows = [r for r in (_flex_trade_to_fill(t) for t in trades) if r]
    buys = sum(1 for r in rows if r["side"] == "BUY")
    log.info("[flex] parsed %d trade fills (buys=%d sells=%d); tickers: %s",
             len(rows), buys, len(rows) - buys,
             ", ".join(sorted({r["ticker"] for r in rows})) or "(none)")

    if not post:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, default=str)
        log.info("[flex] wrote %d fills to %s (dry-run; add --post to send)", len(rows), out)
        return

    if not rows:
        log.info("[flex] nothing to post.")
        return

    # Include current positions + equity so the server's position "full replace"
    # doesn't wipe the live snapshot. Requires the gateway to be up.
    probe = diagnose_ibkr_endpoint(ibkr_cfg.host, ibkr_cfg.port)
    if not probe["ok"]:
        log.error("[flex] %d fill(s) parsed but NOT posted: the sync endpoint replaces "
                  "positions, and no live positions snapshot is available. %s",
                  len(rows), probe["detail"])
        log.error("ACTION: %s", probe["action"])
        sys.exit(2)
    from bridge.ibkr_adapter import IBKRSync
    from bridge.client import DashboardClient
    _attach_ibkr(cfg, ibkr_cfg)
    try:
        snap = IBKRSync(cfg).fetch()
    except Exception as e:
        log.exception("Flex --post needs IB Gateway running to preserve positions: %s", e)
        sys.exit("Start IB Gateway (so positions aren't wiped), then retry --flex --post.")
    result = DashboardClient(cfg).sync(snap.get("positions", []), rows, equity=snap.get("equity"))
    log.info("[flex] Sync result: %s", result)
    if not result.get("ok"):
        sys.exit(1)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _attach_ibkr(cfg, ibkr_cfg: IBKRConfig) -> None:
    """
    Attach ibkr_cfg onto the frozen Config object so IBKRSync can read it
    via cfg.ibkr. Python's object.__setattr__ bypasses dataclass frozen checks
    on the instance (but not in __init__). This is intentional — we don't want
    to modify the shared Config dataclass definition just for IBKR.
    """
    try:
        object.__setattr__(cfg, "ibkr", ibkr_cfg)
    except (AttributeError, TypeError):
        # If that somehow fails (some Python versions may differ), fall back to
        # storing on a mutable wrapper.  In practice object.__setattr__ always
        # works on dataclass instances regardless of frozen=True.
        pass


# ── Entry point ───────────────────────────────────────────────────────────────


# Known IBKR API endpoints, so a refusal can name what the operator needs to start.
_IBKR_PORTS = {
    7496: "TWS (live)",
    7497: "TWS (paper)",
    4001: "IB Gateway (live)",
    4002: "IB Gateway (paper)",
}


def diagnose_ibkr_endpoint(host: str, port: int, timeout: float = 2.0) -> dict:
    """Probe the configured API endpoint and say exactly what is wrong.

    A bare ``ConnectionRefusedError`` traceback (what the 2026-09-14 run produced)
    does not distinguish "TWS is not running" from "TWS is running with the API
    disabled" from "wrong port configured". Those need different actions from the
    operator, so name which one it is.

    Read-only: this opens a TCP socket and closes it. It never logs in, never
    changes an API setting, and never infers anything about the book. A refused
    probe means the book is UNVERIFIED, never empty.
    """
    import socket

    def _open(p: int) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            return sock.connect_ex((host, p)) == 0
        except OSError:
            return False
        finally:
            sock.close()

    expected = _IBKR_PORTS.get(port, f"port {port}")
    if _open(port):
        return {"ok": True, "host": host, "port": port, "expected": expected,
                "detail": f"{expected} is listening on {host}:{port}"}

    alternatives = [p for p in _IBKR_PORTS if p != port and _open(p)]
    if alternatives:
        names = ", ".join(f"{p} ({_IBKR_PORTS[p]})" for p in alternatives)
        return {
            "ok": False, "host": host, "port": port, "expected": expected,
            "reason": "wrong_port",
            "detail": (
                f"Nothing on {host}:{port} ({expected}), but {names} is listening. "
                f"Either point [ibkr].port at it, or start {expected}."
            ),
            "action": f"Set [ibkr].port to one of: {names}",
        }
    return {
        "ok": False, "host": host, "port": port, "expected": expected,
        "reason": "not_running",
        "detail": (
            f"No IBKR API listener on {host} at any of "
            f"{', '.join(str(p) for p in sorted(_IBKR_PORTS))}. "
            f"{expected} is not running, or its API is not enabled."
        ),
        "action": (
            f"Jie: start {expected} and log in, then enable "
            "Configure > API > Settings > 'Enable ActiveX and Socket Clients' "
            f"with socket port {port}. Read-only API is sufficient; this bridge "
            "connects with readonly=True. Until then the IBKR book is UNVERIFIED "
            "- it is NOT empty."
        ),
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="ibkr_bridge",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--post", action="store_true",
        help="POST data to /api/bridge/sync (default: dry-run, prints only)",
    )
    ap.add_argument(
        "--run", action="store_true",
        help="Run the polling loop indefinitely (implies --post)",
    )
    ap.add_argument(
        "--backfill", action="store_true",
        help="Backfill historical fills (walks reqExecutions in 7-day chunks)",
    )
    ap.add_argument(
        "--flex", action="store_true",
        help="Backfill FULL trade history via the IBKR Flex Web Service "
             "(needs flex_token + flex_query_id in [ibkr]). The only way to get "
             "trades older than the current day.",
    )
    ap.add_argument(
        "--flex-verify", action="store_true",
        help="Download the Flex report and write a verification receipt: exit 0 when it "
             f"verifies the IBKR book (under {FLEX_MAX_AGE_HOURS:g} h old, with an Open "
             "Positions section), 3 when it does not. Never posts; never needs TWS.",
    )
    ap.add_argument(
        "--receipt", default=str(DEFAULT_FLEX_RECEIPT),
        help=f"Where --flex / --flex-verify write the verification receipt "
             f"(default: {DEFAULT_FLEX_RECEIPT})",
    )
    ap.add_argument(
        "--months", type=int, default=3,
        help="How many months back to backfill (default: 3)",
    )
    ap.add_argument(
        "--out", default="ibkr_backfill.json",
        help="Output file for backfill dry run (default: ibkr_backfill.json)",
    )
    args = ap.parse_args(argv)
    setup_logging(file_log=not args.flex_verify)

    cfg, ibkr_cfg = _load_config_with_ibkr()

    # The Flex Web Service is HTTPS to IBKR; it does not use the TWS/Gateway socket,
    # so the socket probe must not stand in front of it (it used to exit 2 here first).
    if args.flex_verify:
        sys.exit(_flex_verify(ibkr_cfg, args.receipt))
    if args.flex:
        _flex_backfill(cfg, ibkr_cfg, post=args.post, out=args.out, receipt_path=args.receipt)
        return

    probe = diagnose_ibkr_endpoint(ibkr_cfg.host, ibkr_cfg.port)
    if not probe["ok"]:
        log.error("IBKR endpoint unreachable: %s", probe["detail"])
        log.error("ACTION: %s", probe["action"])
        log.error("IBKR book state: UNVERIFIED (not empty, not unprotected - unknown).")
        sys.exit(2)
    log.info("IBKR endpoint OK: %s", probe["detail"])

    if args.backfill:
        _backfill(cfg, ibkr_cfg, months=args.months, post=args.post, out=args.out)
        return

    if args.run:
        _loop(cfg, ibkr_cfg)
        return

    # Default: one-shot (dry unless --post)
    ok = _sync_once(cfg, ibkr_cfg, dry=not args.post)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
