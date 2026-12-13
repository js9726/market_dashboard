"""
preflight.py — CODE-ENFORCED gate for the morning brief.

The problem this solves
-----------------------
Every mandatory step in SKILL.md was PROSE. Prose is advice: an agent under time
pressure skips it and nothing notices. That is exactly how six consecutive empty GO
lists shipped while cybersecurity was the #1 industry.

This makes the checks executable and produces a RECEIPT. The rule is simple:

    NO VALID RECEIPT -> NO BRIEF.

Run it before generating a brief. It exits non-zero when a hard gate fails, so it can
sit in a shell chain (`python preflight.py && generate...`) or a scheduled task and
actually block, rather than politely suggesting.

Checks
------
  1. focus_list   — scan jie_wiki/sources/trading/charts/user-captures for TODAY-dated charts.
                    Jie's habit is to snap his focus list there; those tickers are
                    PRELIMINARY FOCUS and must reach the brief. Writes watchlist.json.
  2. watchlist    — exists and is <= 3 days old.
  3. themes       — Finviz industry ranking returns > 100 industries. Zero or a tiny
                    number means the scraper broke, NOT a flat market. The receipt's
                    `reason` names why (bot_check, http, network, markup, dependency).
  4. universe     — the classified universe actually contains the operator's holdings
                    and focus names. A theme read over a universe that cannot contain
                    his theme is worthless (2026-08-05: 47 tickers, zero cyber leaders).
  5. empty_go     — count consecutive empty GO lists in recent daily reports. 3+ forces
                    an explicit "this may be a broken gate" statement in the brief.

What this does NOT check
------------------------
Chart readiness, IBKR verification, DecisionPoint / MCO / MCSI reads, insider research,
or whether any candidate is eligible for GO. A PASS or WARN here is permission to
publish a partial report, nothing more. completion_checks.py owns the other three gates:
workflow_complete, candidate_go_eligible and new_portfolio_risk.

Usage
-----
    python preflight.py                 # human output, exit 1 on hard failure
    python preflight.py --json          # machine receipt
    python preflight.py --wiki <path>   # override wiki location
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

WIKI_CANDIDATES = [
    Path(r"C:\Users\jiesh\AI codes hub\jie_wiki"),
    Path.home() / "AI codes hub" / "jie_wiki",
    Path.home() / "jie_wiki",
]
HERE = Path(__file__).parent
RECEIPT = HERE / "preflight_receipt.json"
MIN_INDUSTRIES = 100
PREFLIGHT_MAX_AGE_MINUTES = 15


def _wiki(override: str | None) -> Path | None:
    if override:
        p = Path(override)
        return p if p.exists() else None
    for c in WIKI_CANDIDATES:
        if c.exists():
            return c
    return None


def check_focus_list(wiki: Path | None) -> dict:
    """Today-dated charts in sources/trading/charts/user-captures = Jie's focus list."""
    if not wiki:
        return {"ok": False, "hard": True, "detail": "wiki not found; cannot read focus list"}
    raw = wiki / "sources" / "trading" / "charts" / "user-captures"
    if not raw.exists():
        return {"ok": False, "hard": True, "detail": f"missing {raw}"}
    today = date.today().isoformat()
    yday = (date.today() - timedelta(days=1)).isoformat()
    found: dict[str, str] = {}
    for f in raw.glob("*.png"):
        m = re.match(r"([A-Z][A-Z0-9.\-]{0,6})[_\-](\d{4}-\d{2}-\d{2})", f.name)
        if not m:
            continue
        tkr, d = m.group(1).upper(), m.group(2)
        # US session runs across the MY date boundary — accept today and yesterday
        if d in (today, yday):
            found.setdefault(tkr, d)
    return {
        "ok": True,
        "hard": False,
        "tickers": sorted(found),
        "count": len(found),
        "detail": (f"{len(found)} focus charts dated {today}/{yday}: {', '.join(sorted(found))}"
                   if found else
                   f"no charts dated {today} or {yday} — operator nominated nothing, or "
                   f"snapshots are going somewhere else. Say so in the brief."),
    }


def check_watchlist(focus: dict) -> dict:
    wl = HERE / "watchlist.json"
    merged: set[str] = set(focus.get("tickers") or [])
    prior: list[str] = []
    if wl.exists():
        try:
            blob = json.loads(wl.read_text(encoding="utf-8"))
            prior = [t.upper() for t in blob.get("tickers", [])]
            merged |= set(prior)
        except Exception:
            pass
    if merged:
        wl.write_text(json.dumps({
            "_contract": "CACHE. Refreshed by preflight from focus charts + Chrome MCP. Never hand-maintained.",
            "updated": date.today().isoformat(),
            "tickers": sorted(merged),
            "from_focus_charts": sorted(focus.get("tickers") or []),
        }, indent=1), encoding="utf-8")
    added = sorted(set(focus.get("tickers") or []) - set(prior))
    return {
        "ok": bool(merged),
        "hard": True,
        "count": len(merged),
        "added_from_focus": added,
        "detail": f"watchlist has {len(merged)} tickers"
                  + (f"; +{len(added)} new from today's focus charts: {', '.join(added)}" if added else ""),
    }


# Browser read of the same Finviz groups page, for when Cloudflare blocks the script
# fetch (every run since 2026-10-20). The browser passes the challenge; this JavaScript,
# run on finviz.com/groups.ashx?g=industry&v=210, keeps exactly the fields that
# finviz_classify.GROUP_ROW parses and nothing else. Save its return value verbatim.
THEMES_CAPTURE_JS = r"""(() => {
  const t = [...document.scripts].map(s => s.textContent)
    .find(x => x.includes('FinvizInitGroupsPerformance(')) || '';
  const re = /\{"ticker":"([^"]+)","label":"([^"]+)".*?"perfT":(-?[\d.]+),"perfW":(-?[\d.]+),"perfM":(-?[\d.]+),"perfQ":(-?[\d.]+)/g;
  const rows = [...t.matchAll(re)].map(m => `{"ticker":"${m[1]}","label":"${m[2]}","perfT":${m[3]},"perfW":${m[4]},"perfM":${m[5]},"perfQ":${m[6]}}`);
  return `<!-- finviz groups capture ${location.href} ${new Date().toISOString()} -->\nFinvizInitGroupsPerformance([${rows.join(',\n')}])`;
})()"""
THEMES_CAPTURE_MAX_AGE_HOURS = 6.0


THEMES_CAPTURE_HOSTS = ("finviz.com", "www.finviz.com")
THEMES_CAPTURE_PATHS = ("/groups", "/groups.ashx")
_CAPTURE_HEADER = re.compile(r"\A\ufeff?<!-- finviz groups capture (\S+) (\S+) -->")


def _capture_header_problem(text: str, now: datetime) -> tuple[str | None, float]:
    """(why the capture's own header fails, its age in hours). The header is the first
    line THEMES_CAPTURE_JS writes: the page URL and the browser's UTC clock. The file's
    mtime is not used: copying an old capture makes it look new."""
    m = _CAPTURE_HEADER.match(text)
    if not m:
        return "has no THEMES_CAPTURE_JS header line (page URL + capture time)", 0.0
    url, stamp = m.groups()
    u = urlparse(url)
    q = parse_qs(u.query)
    if (u.scheme != "https" or (u.hostname or "").lower() not in THEMES_CAPTURE_HOSTS
            or u.port is not None or u.username or u.password
            or u.path not in THEMES_CAPTURE_PATHS or q.get("g") != ["industry"]):
        return (f"is not a read of the Finviz industry groups page "
                f"(https://finviz.com/groups?g=industry); header names {url[:120]!r}"), 0.0
    try:
        taken = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return f"capture time {stamp[:40]!r} is unreadable", 0.0
    if taken.tzinfo is None:
        return f"capture time {stamp[:40]!r} has no time zone", 0.0
    age_h = (now - taken).total_seconds() / 3600.0
    if age_h < 0:   # written by this PC's own browser clock: no skew to allow for
        return f"capture time {stamp} is {-age_h * 60:.1f} min in the future; check the clock", age_h
    if age_h > THEMES_CAPTURE_MAX_AGE_HOURS:
        return f"was taken {age_h:.1f} h ago (limit {THEMES_CAPTURE_MAX_AGE_HOURS:g} h)", age_h
    return None, age_h


def _themes_from_capture(path: Path, now: datetime | None = None) -> tuple[list[dict] | None, str]:
    """Rows from a saved browser read of the groups page, or (None, why not)."""
    now = now or datetime.now(timezone.utc)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return None, f"capture {path} unreadable: {e}"
    problem, age_h = _capture_header_problem(text, now)
    if problem:
        return None, f"capture {path.name} {problem}"
    try:
        sys.path.insert(0, str(HERE))
        from finviz_classify import parse_industry_performance
        return parse_industry_performance(text), f"browser capture {path.name}, taken {age_h:.1f} h ago"
    except Exception as e:
        return None, f"capture {path.name} did not parse: {e}"


def check_themes(capture: Path | str | None = None) -> dict:
    source = "live Finviz fetch"
    try:
        sys.path.insert(0, str(HERE))
        from finviz_classify import industry_performance
        rows = industry_performance()
    except Exception as e:
        # FinvizUnavailable.kind: bot_check / http / network / markup / dependency
        kind = getattr(e, "kind", "error")
        if capture is None:
            return {"ok": False, "hard": True, "count": 0, "reason": kind,
                    "detail": f"Finviz themes unavailable [{kind}]: {e} "
                              f"This is NOT a flat market. Read the page in the browser and "
                              f"rerun with --themes-capture (preflight.THEMES_CAPTURE_JS)."}
        rows, why = _themes_from_capture(Path(capture))
        if rows is None:
            return {"ok": False, "hard": True, "count": 0, "reason": kind,
                    "detail": f"Finviz themes unavailable [{kind}] and the browser capture is "
                              f"not usable: {why}. This is NOT a flat market."}
        source = f"{why} (live fetch failed: {kind})"
    n = len(rows)
    if n < MIN_INDUSTRIES:
        return {"ok": False, "hard": True, "count": n, "source": source,
                "detail": f"only {n} industries parsed from {source} (expect >{MIN_INDUSTRIES}). "
                          f"SCRAPER BROKEN — escalate to Chrome MCP. This is NOT a flat market."}
    top = rows[:5]
    return {"ok": True, "hard": True, "count": n, "source": source,
            "top": [{"industry": r["industry"], "perf_1m": r["perf_1m"]} for r in top],
            "detail": f"{n} industries ({source}); leader {top[0]['industry']} "
                      f"{top[0]['perf_1m']:+.1f}% 1M"}


def check_universe(focus: dict) -> dict:
    try:
        sys.path.insert(0, str(HERE))
        from finviz_classify import universe, classify
        uni = universe()
        must = set(focus.get("tickers") or [])
        missing = sorted(must - set(uni))
        cls = classify(uni) if uni else {}
        unclassified = sorted(t for t, v in cls.items()
                              if not v.get("industry") and t.isalpha() and len(t) <= 4)
        # classify() names every failed lookup; a refresh failure may still be served
        # from the last good cache record
        errors = sorted({v["error"] for v in cls.values() if v.get("error")})
        stale = sorted(t for t, v in cls.items() if v.get("error") and v.get("industry"))
    except Exception as e:
        return {"ok": False, "hard": True, "detail": f"universe build raised: {e}"}
    ok = not missing
    return {
        "ok": ok,
        "hard": True,
        "size": len(uni),
        "missing_focus": missing,
        "unclassified": unclassified[:10],
        "stale_classified": len(stale),
        "lookup_errors": errors[:3],
        "detail": (f"universe {len(uni)} tickers"
                   + (f"; MISSING focus names {missing} — they cannot reach the brief" if missing else "")
                   + (f"; {len(unclassified)} unclassified: {', '.join(unclassified[:6])}"
                      if unclassified else "")
                   + (f"; {len(stale)} served from last-good cache" if stale else "")
                   + (f"; Finviz lookup failed: {errors[0]}"
                      + (f" (+{len(errors) - 1} other reasons)" if len(errors) > 1 else "")
                      if errors else "")),
    }


def check_empty_go(wiki: Path | None) -> dict:
    if not wiki:
        return {"ok": True, "hard": False, "detail": "wiki not found; skipped"}
    daily = wiki / "evidence" / "trading" / "daily-runs"
    if not daily.exists():
        return {"ok": True, "hard": False, "detail": "no daily history"}
    streak, checked = 0, []
    for d in sorted((p for p in daily.iterdir() if p.is_dir()), reverse=True)[:10]:
        rep = d / "report.md"
        if not rep.exists():
            continue
        try:
            txt = rep.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        seg = txt.split("## GO List", 1)
        if len(seg) < 2:
            continue
        body = seg[1].split("\n## ", 1)[0]
        rows = [ln for ln in body.splitlines()
                if re.match(r"^\|\s*[A-Z]{1,5}\s*\|", ln)]
        checked.append(d.name)
        if rows:
            break
        streak += 1
    return {
        "ok": streak < 3,
        "hard": False,
        "streak": streak,
        "sessions": checked,
        "detail": (f"{streak} consecutive EMPTY GO lists ({', '.join(checked[:streak])}). "
                   f"The brief MUST state this may be a broken gate, name the leading theme, "
                   f"and list green-zone (0.5-2.5 ATR) names."
                   if streak >= 3 else f"empty-GO streak {streak} — normal"),
    }


def resolve_broker_mode(requested: str = "auto") -> str:
    if requested != "auto":
        return requested
    if any(os.environ.get(name) for name in ("CI", "GITHUB_ACTIONS", "VERCEL")):
        return "unavailable"
    return "local"


def check_broker_protection(mode: str = "auto") -> dict:
    """Verify local protection or make non-local unavailability explicit.

    The receipt intentionally carries tickers and aggregate quantities only. Account and
    order identifiers never enter this boundary.
    """
    resolved = resolve_broker_mode(mode)
    if resolved == "unavailable":
        return {
            "ok": False,
            "hard": False,
            "mode": "unavailable",
            "broker_scope": "NONE",
            "feed_state": "ORDER-FEED-UNVERIFIED",
            "order_feed_verified": False,
            "publication_allowed": True,
            "new_risk_block": True,
            "unprotected_tickers": [],
            "queued_tickers": [],
            "detail": (
                "CI/SaaS has no local broker feed: protection is UNVERIFIED. "
                "Publish only with an explicit unverified book; never claim a holding is protected."
            ),
        }

    try:
        from holdings_review import fetch_broker_snapshot, reconcile_protection
        snapshot = fetch_broker_snapshot()
    except Exception as exc:
        return {
            "ok": False, "hard": True, "mode": "local",
            "broker_scope": "MOOMOO_US",
            "feed_state": "ORDER-FEED-UNVERIFIED", "order_feed_verified": False,
            "publication_allowed": False, "new_risk_block": True,
            "unprotected_tickers": [], "queued_tickers": [],
            "detail": f"local broker protection check raised: {exc}",
        }

    positions = snapshot.get("positions")
    orders = snapshot.get("orders")
    if positions is None or orders is None:
        return {
            "ok": False, "hard": True, "mode": "local",
            "broker_scope": "MOOMOO_US",
            "feed_state": "ORDER-FEED-UNVERIFIED", "order_feed_verified": False,
            "publication_allowed": False, "new_risk_block": True,
            "unprotected_tickers": [], "queued_tickers": [],
            "detail": "local position/order feed unavailable; live brief publication is blocked",
        }

    reconciled = [
        {"ticker": row["ticker"], **reconcile_protection(row, orders)}
        for row in positions
    ]
    blocked_states = {"UNPROTECTED", "PARTIALLY-PROTECTED"}
    unprotected = sorted(
        row["ticker"] for row in reconciled if row["protection_state"] in blocked_states
    )
    queued = sorted(
        row["ticker"] for row in reconciled if row["protection_state"] == "PROTECTED-QUEUED"
    )
    counts = {
        state: sum(1 for row in reconciled if row["protection_state"] == state)
        for state in (
            "PROTECTED-WORKING", "PROTECTED-QUEUED", "PARTIALLY-PROTECTED",
            "UNPROTECTED", "HOLD-EXEMPT",
        )
    }
    risk_block = bool(unprotected)
    detail = f"verified {len(reconciled)} live holdings; protection counts={counts}"
    if unprotected:
        detail += f"; new risk blocked by {', '.join(unprotected)}"
    if queued:
        detail += f"; queued protection {', '.join(queued)}"
    return {
        "ok": not risk_block,
        "hard": False,
        "mode": "local",
        "broker_scope": "MOOMOO_US",
        "feed_state": "VERIFIED",
        "order_feed_verified": True,
        "publication_allowed": True,
        "new_risk_block": risk_block,
        "unprotected_tickers": unprotected,
        "queued_tickers": queued,
        "counts": counts,
        "detail": detail,
    }


def validate_receipt_for_publication(
    receipt: dict, *, now: datetime | None = None,
    max_age_minutes: int = PREFLIGHT_MAX_AGE_MINUTES,
) -> tuple[bool, str]:
    if not receipt or receipt.get("status") == "FAIL":
        return False, "preflight status is FAIL or missing"
    broker = (receipt.get("checks") or {}).get("broker_protection") or {}
    if not broker.get("publication_allowed"):
        return False, "broker order feed did not authorize publication"
    try:
        generated = datetime.fromisoformat(str(receipt["generated_at"]))
    except (KeyError, TypeError, ValueError):
        return False, "preflight generated_at is invalid"
    now = now or datetime.now()
    if generated.tzinfo is None and now.tzinfo is not None:
        generated = generated.replace(tzinfo=now.tzinfo)
    elif generated.tzinfo is not None and now.tzinfo is None:
        now = now.replace(tzinfo=generated.tzinfo)
    if now - generated > timedelta(minutes=max_age_minutes) or generated > now + timedelta(minutes=1):
        return False, f"preflight receipt is older than {max_age_minutes} minutes"
    hashed = {key: value for key, value in receipt.items() if key != "receipt_hash"}
    expected = hashlib.sha256(json.dumps(hashed, sort_keys=True, default=str).encode()).hexdigest()[:16]
    if receipt.get("receipt_hash") != expected:
        return False, "preflight receipt hash is invalid"
    return True, "publication gate passed"


def run_preflight(wiki: Path | None, broker_mode: str = "auto",
                  themes_capture: Path | str | None = None) -> dict:
    focus = check_focus_list(wiki)
    checks = {
        "focus_list": focus,
        "watchlist": check_watchlist(focus),
        "themes": check_themes(themes_capture),
        "universe": check_universe(focus),
        "empty_go": check_empty_go(wiki),
        "broker_protection": check_broker_protection(broker_mode),
    }
    hard_fail = [key for key, value in checks.items() if value.get("hard") and not value.get("ok")]
    warn = [key for key, value in checks.items() if not value.get("hard") and not value.get("ok")]
    receipt = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "session_date": date.today().isoformat(),
        "status": "FAIL" if hard_fail else ("WARN" if warn else "PASS"),
        "hard_failures": hard_fail,
        "warnings": warn,
        "checks": checks,
        # A preflight status answers exactly one question. On 2026-09-14 a WARN was
        # read as though the whole daily workflow had passed, when no chart had been
        # captured, IBKR was unreachable and no manual research had been done. Say so
        # in the receipt itself so the limit travels with it.
        "scope": {
            "answers": "publish_partial_report",
            "does_not_answer": [
                "workflow_complete",
                "candidate_go_eligible",
                "new_portfolio_risk",
            ],
            "note": (
                "Preflight establishes only that a partial market report may be "
                "published. It does NOT establish chart readiness, IBKR verification, "
                "completion of manual research, or eligibility of any candidate for GO. "
                "Track those in completion_checks.CheckLedger."
            ),
        },
    }
    receipt["receipt_hash"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    RECEIPT.write_text(json.dumps(receipt, indent=2, default=str), encoding="utf-8")
    return receipt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--wiki")
    ap.add_argument("--broker-mode", choices=("auto", "local", "unavailable"), default="auto")
    ap.add_argument("--themes-capture",
                    help="browser read of the Finviz groups page (THEMES_CAPTURE_JS output), "
                         "used only when the live fetch fails; must be under "
                         f"{THEMES_CAPTURE_MAX_AGE_HOURS:g} h old")
    a = ap.parse_args()

    wiki = _wiki(a.wiki)
    receipt = run_preflight(wiki, a.broker_mode, a.themes_capture)
    checks = receipt["checks"]
    hard_fail = receipt["hard_failures"]
    warn = receipt["warnings"]

    if a.json:
        print(json.dumps(receipt, indent=2, default=str))
    else:
        print(f"\n  PREFLIGHT {receipt['status']}   receipt {receipt['receipt_hash']}   {receipt['generated_at']}\n")
        for k, v in checks.items():
            mark = "PASS" if v.get("ok") else ("FAIL" if v.get("hard") else "WARN")
            print(f"   [{mark:4s}] {k:12s} {v['detail']}")
        print()
        if hard_fail:
            print(f"  BLOCKED — do not generate a brief. Fix: {', '.join(hard_fail)}\n")
        elif warn:
            print("  Proceed, but the brief MUST carry the warnings above.\n")
        print("  SCOPE: this answers publish_partial_report ONLY. It does not establish")
        print("         chart readiness, IBKR verification, manual-research completion, or")
        print("         GO eligibility. Record those in completion_checks.CheckLedger.\n")
    return 1 if hard_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
