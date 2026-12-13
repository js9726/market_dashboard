"""
completion_checks.py — what was actually done, and what that permits.

The problem this solves
-----------------------
`preflight.py` answers one narrow question: may a market report be published at all?
On 2026-09-14 it returned WARN, the run proceeded, and the resulting report read as
though the whole daily workflow had been completed. It had not: no authenticated chart
was captured, the IBKR book was unreachable, DecisionPoint and MCO/MCSI were never read,
and no insider research was done. A preflight PASS/WARN says nothing about any of that.

Worse, the outcome — an empty GO list — is ambiguous in a way that matters. "Nothing
qualified after a complete review" is a market fact. "Nothing could be verified because
evidence collection never finished" is a workflow defect. Both printed the same empty
table for eight consecutive sessions.

Four separate questions
-----------------------
This module keeps them apart, because a single PASS/FAIL cannot answer all four:

  PUBLISH_PARTIAL   May a partial market report be published?
                    Usually yes — a partial report that states its gaps is useful.
  WORKFLOW_COMPLETE Was the requested daily workflow actually finished?
                    Independent of whether any trade was found.
  GO_ELIGIBLE       May a given candidate be promoted to GO?
                    Per candidate, not per run.
  NEW_RISK          May new portfolio risk be taken at all?
                    Regime, traction and broker protection live here.

Status vocabulary
-----------------
  completed       done, with evidence
  failed          attempted and did not succeed — the reason is recorded
  not_attempted   never tried (this is NOT "found nothing")
  not_applicable  genuinely does not apply to this run

`not_attempted` is deliberately distinct from `completed` with an empty result. A check
that was never run must never read as a cleared check.

Scheduled checks and silence
----------------------------
A check with `due_weekdays` is only owed on those session weekdays. On any other day it
is recorded `not_applicable` and restricts nothing.

The trend radar is weekly, on Mondays (Jie, 2026-12-10: "Other days record 'not
applicable', and it no longer blocks `workflow_complete`"). It gates nothing on any
day, Mondays included: a Monday without a radar is listed by `unrecorded_due()` and
counted by `workflow_defects()`, so the miss stays visible without blocking the run.

What a row restricts is always recomputed from CHECK_REGISTRY and the session date
(`restricts_for`), never trusted from a saved file: a ledger written under an older
registry (a Friday radar row that once restricted `workflow_complete`) is read under
today's rules.

The run-level gates (`publish_partial_report`, `workflow_complete`, `new_portfolio_risk`)
treat silence as GO does: a run-level check that restricts the gate, is due this
session, and was never recorded at all is a blocker (`not_attempted`, "never recorded
for this run"). Before 2026-12-11 a run that skipped recording a check read as complete,
and a ledger with no IBKR row allowed new risk.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

# ----------------------------------------------------------------- vocabulary
COMPLETED = "completed"
FAILED = "failed"
NOT_ATTEMPTED = "not_attempted"
NOT_APPLICABLE = "not_applicable"
STATUSES = (COMPLETED, FAILED, NOT_ATTEMPTED, NOT_APPLICABLE)

PUBLISH_PARTIAL = "publish_partial_report"
WORKFLOW_COMPLETE = "workflow_complete"
GO_ELIGIBLE = "candidate_go_eligible"
NEW_RISK = "new_portfolio_risk"
GATES = (PUBLISH_PARTIAL, WORKFLOW_COMPLETE, GO_ELIGIBLE, NEW_RISK)

# Which gates each check restricts when it is not `completed`.
# A check absent from this registry restricts nothing and is informational only.
CHECK_REGISTRY: dict[str, dict] = {
    "preflight_receipt": {
        "gates": (PUBLISH_PARTIAL,),
        "label": "Preflight receipt valid and fresh",
    },
    "chart_capture": {
        "gates": (GO_ELIGIBLE, WORKFLOW_COMPLETE),
        "label": "Authenticated TradingView daily + weekly chart",
        "per_candidate": True,
    },
    "insider_institutional": {
        "gates": (GO_ELIGIBLE,),
        "label": "Insider / institutional record reviewed",
        "per_candidate": True,
    },
    "catalyst_brief": {
        "gates": (GO_ELIGIBLE,),
        "label": "Source-backed catalyst brief",
        "per_candidate": True,
    },
    "broker_protection": {
        "gates": (NEW_RISK,),
        "label": "Live protective-order reconciliation",
    },
    "ibkr_verification": {
        "gates": (NEW_RISK, WORKFLOW_COMPLETE),
        "label": "IBKR book verified",
    },
    "decisionpoint": {
        "gates": (WORKFLOW_COMPLETE,),
        "label": "DecisionPoint gallery read",
    },
    "mco_mcsi": {
        "gates": (WORKFLOW_COMPLETE,),
        "label": "McClellan Oscillator / Summation read",
    },
    "trend_radar": {
        # Jie, 2026-12-10: weekly on Mondays; every other session records not_applicable,
        # and it no longer blocks workflow_complete (on any day).
        "gates": (),
        "label": "Pop-up trend radar sweep (weekly, Mondays)",
        "due_weekdays": (0,),
    },
    "carry_forward_reviewed": {
        "gates": (WORKFLOW_COMPLETE,),
        "label": "Recently-verdicted tickers carried forward",
    },
    "fear_greed": {
        "gates": (),
        "label": "CNN Fear & Greed",
    },
}

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


RUN_LEVEL_GATES = (PUBLISH_PARTIAL, WORKFLOW_COMPLETE, NEW_RISK)


def restricts_for(check: str, status: str, session_date: str) -> list[str]:
    """The gates a row restricts under today's registry: none once `completed`, none
    for a scheduled check on a day it is not due, none for a check the registry no
    longer knows."""
    meta = CHECK_REGISTRY.get(check)
    if meta is None or status == COMPLETED or not is_due(check, session_date):
        return []
    return list(meta["gates"])


def is_due(check: str, session_date: str) -> bool:
    """Is `check` owed in the session dated `session_date` (YYYY-MM-DD)?"""
    days = CHECK_REGISTRY[check].get("due_weekdays")
    if not days:
        return True
    return _session_day(session_date).weekday() in days


def unrecorded_due_for(entries: list[dict], session_date: str) -> list[str]:
    """Run-level checks owed in `session_date` that have no row in `entries` at all,
    gated or not. Recomputed from CHECK_REGISTRY, so an older saved summary is read
    under today's rules."""
    seen = {e["check"] for e in entries if e.get("candidate") is None}
    return [c for c, meta in CHECK_REGISTRY.items()
            if not meta.get("per_candidate") and c not in seen and is_due(c, session_date)]


def _readable_session_date(raw) -> str | None:
    """A saved run's session label if its first ten characters are a date, else None."""
    if not isinstance(raw, str):
        return None
    try:
        date.fromisoformat(raw[:10])
    except ValueError:
        return None
    return raw


def _session_day(session_date: str) -> date:
    """The calendar date of a session label; "2026-09-14-pm" is still 2026-09-14."""
    return date.fromisoformat(session_date[:10])


def schedule_note(check: str, session_date: str) -> str:
    days = CHECK_REGISTRY[check].get("due_weekdays") or range(7)
    due = "/".join(_WEEKDAYS[d] + "s" for d in days)
    today = _WEEKDAYS[_session_day(session_date).weekday()]
    return f"weekly check, due {due} (Jie 2026-12-10); {session_date} is a {today}"


class CheckLedger:
    """Records what was attempted, what it proved, and what that restricts."""

    def __init__(self, session_date: str, run_dir: str | None = None):
        self.session_date = session_date
        self.run_dir = run_dir
        self.entries: list[dict] = []

    @classmethod
    def resume(cls, path: str | Path) -> "CheckLedger":
        """Continue a saved ledger (the collector writes it; the analyst adds to it)."""
        data = cls.load(path)
        led = cls(data["session_date"], data.get("run_dir"))
        led.entries = [dict(e) for e in data.get("entries") or []]
        for e in led.entries:  # re-derive under today's registry; never trust the file
            e["restricts"] = restricts_for(e.get("check"), e.get("status"), led.session_date)
        return led

    def record_schedule_exemptions(self) -> list[dict]:
        """Record `not_applicable` for every scheduled check that is not due today."""
        out = []
        for check in CHECK_REGISTRY:
            if not is_due(check, self.session_date):
                already = any(e["check"] == check and e["candidate"] is None for e in self.entries)
                if not already:
                    out.append(self.record(check, NOT_APPLICABLE,
                                           reason=schedule_note(check, self.session_date)))
        return out

    # -------------------------------------------------------------- recording
    def record(self, check: str, status: str, *, evidence: str = "",
               candidate: str | None = None, reason: str = "",
               timestamp: str | None = None) -> dict:
        if status not in STATUSES:
            raise ValueError(f"unknown status {status!r}; expected one of {STATUSES}")
        if check not in CHECK_REGISTRY:
            raise ValueError(f"unknown check {check!r}; add it to CHECK_REGISTRY")
        if status == COMPLETED and not evidence:
            # A completed check with no evidence is indistinguishable from a claim.
            raise ValueError(f"check {check!r} marked completed without evidence")
        if status == FAILED and not reason:
            raise ValueError(f"check {check!r} marked failed without a reason")
        # A scheduled check on a day it is not due restricts nothing, whatever happened.
        restricts = restricts_for(check, status, self.session_date)
        entry = {
            "check": check,
            "label": CHECK_REGISTRY[check]["label"],
            "status": status,
            "candidate": candidate,
            "evidence": evidence,
            "reason": reason,
            "restricts": restricts,
            "timestamp": timestamp or datetime.now().isoformat(timespec="seconds"),
        }
        self.entries.append(entry)
        return entry

    def _for(self, candidate: str | None) -> list[dict]:
        """Run-level entries, plus the entries for one candidate."""
        return [e for e in self.entries
                if e["candidate"] is None or e["candidate"] == candidate]

    # ----------------------------------------------------------------- gates
    def gate(self, name: str, candidate: str | None = None) -> dict:
        """Is `name` permitted? Returns the decision and everything blocking it."""
        if name not in GATES:
            raise ValueError(f"unknown gate {name!r}")
        # A candidate turns a run-level question into a different one (and used to skip
        # the silence check below), so the two forms are not interchangeable.
        if name == GO_ELIGIBLE and not candidate:
            raise ValueError(f"{GO_ELIGIBLE} is decided per candidate; pass the ticker")
        if name != GO_ELIGIBLE and candidate is not None:
            raise ValueError(f"{name} is a run-level gate; it takes no candidate")
        blockers = [
            {"check": e["check"], "status": e["status"],
             "candidate": e["candidate"], "reason": e["reason"] or e["evidence"]}
            for e in self._for(candidate)
            if name in restricts_for(e["check"], e["status"], self.session_date)
        ]
        # A per-candidate check that was never recorded at all is itself a blocker:
        # silence is not a pass.
        if name == GO_ELIGIBLE:
            seen = {e["check"] for e in self.entries if e["candidate"] == candidate}
            for check, meta in CHECK_REGISTRY.items():
                if meta.get("per_candidate") and GO_ELIGIBLE in meta["gates"] and check not in seen:
                    blockers.append({"check": check, "status": NOT_ATTEMPTED,
                                     "candidate": candidate,
                                     "reason": "never recorded for this candidate"})
        # Same rule for the run-level gates: a due run-level check that restricts this
        # gate and was never recorded is not a pass (an empty ledger allows nothing).
        else:
            seen = {e["check"] for e in self.entries if e["candidate"] is None}
            for check, meta in CHECK_REGISTRY.items():
                if (name in meta["gates"] and not meta.get("per_candidate")
                        and check not in seen and is_due(check, self.session_date)):
                    blockers.append({"check": check, "status": NOT_ATTEMPTED,
                                     "candidate": None,
                                     "reason": "never recorded for this run"})
        return {"gate": name, "candidate": candidate,
                "allowed": not blockers, "blockers": blockers}

    # ------------------------------------------------------------- reporting
    def unrecorded_due(self) -> list[str]:
        """Run-level checks owed this session that have no row at all, gated or not
        (a Monday without a trend radar shows up here, not as a blocker)."""
        return unrecorded_due_for(self.entries, self.session_date)

    def go_absence_reason(self, candidates: list[str]) -> dict:
        """Why is the GO list empty? The two reasons are not interchangeable.

        `evidence_incomplete` means the workflow could not answer the question.
        `no_candidate_qualified` means it answered, and the answer was no.
        """
        if not candidates:
            return {"reason": "no_candidates_screened",
                    "summary": "No candidate reached the review stage."}
        blocked = {c: self.gate(GO_ELIGIBLE, c) for c in candidates}
        unevaluable = {c: g for c, g in blocked.items() if not g["allowed"]}
        if len(unevaluable) == len(candidates):
            checks = sorted({b["check"] for g in unevaluable.values() for b in g["blockers"]})
            return {
                "reason": "evidence_incomplete",
                "summary": (
                    f"No verified GO because evidence collection was incomplete for every "
                    f"one of the {len(candidates)} candidates reviewed. Blocking checks: "
                    f"{', '.join(checks)}. This is NOT a statement that the market offered "
                    f"nothing."
                ),
                "blocked_candidates": sorted(unevaluable),
            }
        if unevaluable:
            return {
                "reason": "mixed",
                "summary": (
                    f"{len(candidates) - len(unevaluable)} candidate(s) were fully reviewed "
                    f"and did not qualify; {len(unevaluable)} could not be evaluated because "
                    f"evidence collection was incomplete."
                ),
                "blocked_candidates": sorted(unevaluable),
            }
        return {
            "reason": "no_candidate_qualified",
            "summary": (
                f"All {len(candidates)} candidates were reviewed against complete evidence "
                f"and none cleared the gates. This is a market read, not a workflow gap."
            ),
            "blocked_candidates": [],
        }

    def workflow_defects(self, history: list[dict] | None = None,
                         threshold: int = 2) -> list[dict]:
        """Surface repeated collection failures as defects rather than market caution.

        `history` is a list of prior ledger summaries (oldest or newest order does not
        matter). A check that failed, was skipped, or was owed and never recorded at all
        in `threshold` or more runs including this one is a workflow defect that needs
        fixing, not a caveat to repeat. Only runs in which the check was owed count:
        each run's session date decides that under today's schedule, for explicit
        failed or skipped rows and for missing rows alike (a summary saved before
        `unrecorded_due` existed counts too). A run with no readable session date
        cannot say whether a weekly check such as the trend radar was owed, so its
        weekly checks are left out; checks owed every day still count, missing rows
        included. A check that
        gates nothing, such as the trend radar, still counts here.
        """
        runs = list(history or []) + [self.summary()]
        counts: dict[str, int] = {}
        for run in runs:
            entries = run.get("entries", [])
            bad = {e["check"] for e in entries if e["status"] in (FAILED, NOT_ATTEMPTED)}
            session_date = _readable_session_date(run.get("session_date"))
            if session_date:
                bad = {c for c in bad if c not in CHECK_REGISTRY or is_due(c, session_date)}
                bad |= set(unrecorded_due_for(entries, session_date))
            else:
                # No readable date: weekly checks cannot be judged, daily ones are owed on
                # any date, so a missing daily run-level row counts just as a dated one.
                seen = {e["check"] for e in entries if e.get("candidate") is None}
                bad = {c for c in bad if not CHECK_REGISTRY.get(c, {}).get("due_weekdays")}
                bad |= {c for c, meta in CHECK_REGISTRY.items()
                        if not meta.get("per_candidate") and not meta.get("due_weekdays")
                        and c not in seen}
            for check in bad:
                counts[check] = counts.get(check, 0) + 1
        return [
            {"check": check, "runs_affected": n,
             "message": (
                 f"{CHECK_REGISTRY[check]['label']} has failed, been skipped or gone "
                 f"unrecorded in {n} "
                 f"runs. Repeated collection failure is a workflow defect, not market "
                 f"caution — fix the collection path."
             )}
            for check, n in sorted(counts.items(), key=lambda kv: -kv[1])
            if n >= threshold
        ]

    def summary(self) -> dict:
        by_status: dict[str, int] = {}
        for e in self.entries:
            by_status[e["status"]] = by_status.get(e["status"], 0) + 1
        return {
            "session_date": self.session_date,
            "run_dir": self.run_dir,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "counts": by_status,
            "gates": {g: self.gate(g) for g in RUN_LEVEL_GATES},
            "unrecorded_due": self.unrecorded_due(),
            "entries": self.entries,
        }

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.summary(), indent=2), encoding="utf-8", newline="\n")
        return p

    @staticmethod
    def load(path: str | Path) -> dict:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    # ------------------------------------------------------------ rendering
    def render(self) -> str:
        """Human-readable block for report.md. Never collapses to a single verdict."""
        mark = {COMPLETED: "done", FAILED: "FAILED",
                NOT_ATTEMPTED: "NOT ATTEMPTED", NOT_APPLICABLE: "n/a"}
        lines = ["| Check | Candidate | Status | Evidence / reason | Restricts |",
                 "|---|---|---|---|---|"]
        for e in self.entries:
            restricts = ", ".join(restricts_for(e["check"], e["status"], self.session_date)) or "-"
            detail = e["evidence"] or e["reason"] or "-"
            lines.append(
                f"| {e['label']} | {e['candidate'] or '-'} | **{mark[e['status']]}** "
                f"| {detail} | {restricts} |"
            )
        lines.append("")
        owed = self.unrecorded_due()
        if owed:
            lines.append(f"- Owed this session and never recorded: {', '.join(owed)}")
        for g in RUN_LEVEL_GATES:
            d = self.gate(g)
            state = "ALLOWED" if d["allowed"] else "BLOCKED"
            why = "" if d["allowed"] else (
                " — blocked by " + ", ".join(sorted({b["check"] for b in d["blockers"]})))
            lines.append(f"- `{g}`: **{state}**{why}")
        return "\n".join(lines)
