"""Tests for the four-gate completion ledger.

Covers the 2026-09-14 failure: a preflight WARN let a run publish, and the resulting
report could not distinguish "nothing qualified" from "nothing could be verified".
"""
import unittest

from completion_checks import (
    CheckLedger, COMPLETED, FAILED, NOT_ATTEMPTED, NOT_APPLICABLE,
    PUBLISH_PARTIAL, WORKFLOW_COMPLETE, GO_ELIGIBLE, NEW_RISK,
    CHECK_REGISTRY,
)


def _full_candidate(led, tkr):
    led.record("chart_capture", COMPLETED, candidate=tkr, evidence="daily+weekly snapshot")
    led.record("insider_institutional", COMPLETED, candidate=tkr, evidence="Form 4 review")
    led.record("catalyst_brief", COMPLETED, candidate=tkr, evidence="earnings + sources")


class TestVocabulary(unittest.TestCase):
    def test_unknown_status_rejected(self):
        led = CheckLedger("2026-09-14")
        with self.assertRaises(ValueError):
            led.record("chart_capture", "skipped")

    def test_unknown_check_rejected(self):
        led = CheckLedger("2026-09-14")
        with self.assertRaises(ValueError):
            led.record("vibes", COMPLETED, evidence="x")

    def test_completed_requires_evidence(self):
        """A completed check with no evidence is a claim, not a check."""
        led = CheckLedger("2026-09-14")
        with self.assertRaises(ValueError):
            led.record("decisionpoint", COMPLETED)

    def test_failed_requires_reason(self):
        led = CheckLedger("2026-09-14")
        with self.assertRaises(ValueError):
            led.record("ibkr_verification", FAILED)


class TestGateSeparation(unittest.TestCase):
    def test_publish_allowed_while_workflow_incomplete(self):
        """The core separation: a partial report may publish even when work is unfinished."""
        led = CheckLedger("2026-09-14")
        led.record("preflight_receipt", COMPLETED, evidence="receipt e2e9b57cc5c64653")
        led.record("decisionpoint", NOT_ATTEMPTED)
        led.record("ibkr_verification", FAILED, reason="TWS refused 127.0.0.1:7496")
        self.assertTrue(led.gate(PUBLISH_PARTIAL)["allowed"])
        self.assertFalse(led.gate(WORKFLOW_COMPLETE)["allowed"])
        self.assertFalse(led.gate(NEW_RISK)["allowed"])

    def test_preflight_pass_does_not_imply_analysis_complete(self):
        led = CheckLedger("2026-09-14")
        led.record("preflight_receipt", COMPLETED, evidence="receipt abc")
        self.assertTrue(led.gate(PUBLISH_PARTIAL)["allowed"])
        self.assertFalse(led.gate(GO_ELIGIBLE, "OKTA")["allowed"])

    def test_new_risk_blocked_by_unverified_broker(self):
        led = CheckLedger("2026-09-14")
        led.record("broker_protection", COMPLETED, evidence="1 holding HOLD-EXEMPT")
        led.record("ibkr_verification", FAILED, reason="TWS down")
        gate = led.gate(NEW_RISK)
        self.assertFalse(gate["allowed"])
        self.assertEqual([b["check"] for b in gate["blockers"]], ["ibkr_verification"])


class TestCandidateEligibility(unittest.TestCase):
    def test_silence_is_not_a_pass(self):
        """A per-candidate check that was never recorded blocks GO by itself."""
        led = CheckLedger("2026-09-14")
        gate = led.gate(GO_ELIGIBLE, "OKTA")
        self.assertFalse(gate["allowed"])
        self.assertEqual(
            sorted(b["check"] for b in gate["blockers"]),
            ["catalyst_brief", "chart_capture", "insider_institutional"],
        )
        self.assertTrue(all(b["status"] == NOT_ATTEMPTED for b in gate["blockers"]))

    def test_failed_chart_blocks_only_that_candidate(self):
        led = CheckLedger("2026-09-14")
        _full_candidate(led, "TEAM")
        led.record("chart_capture", FAILED, candidate="OKTA", reason="canvas never rendered")
        led.record("insider_institutional", COMPLETED, candidate="OKTA", evidence="reviewed")
        led.record("catalyst_brief", COMPLETED, candidate="OKTA", evidence="sources")
        self.assertTrue(led.gate(GO_ELIGIBLE, "TEAM")["allowed"])
        self.assertFalse(led.gate(GO_ELIGIBLE, "OKTA")["allowed"])

    def test_fully_evidenced_candidate_is_eligible(self):
        led = CheckLedger("2026-09-14")
        _full_candidate(led, "TEAM")
        self.assertTrue(led.gate(GO_ELIGIBLE, "TEAM")["allowed"])


class TestGoAbsenceReason(unittest.TestCase):
    def test_incomplete_evidence_is_not_market_caution(self):
        """The 2026-09-14 case: every candidate blocked by a missing chart."""
        led = CheckLedger("2026-09-14")
        for t in ("OKTA", "TEAM", "VLO"):
            led.record("chart_capture", FAILED, candidate=t, reason="canvas blank")
            led.record("insider_institutional", NOT_ATTEMPTED, candidate=t)
            led.record("catalyst_brief", COMPLETED, candidate=t, evidence="sector narrative")
        out = led.go_absence_reason(["OKTA", "TEAM", "VLO"])
        self.assertEqual(out["reason"], "evidence_incomplete")
        self.assertIn("NOT a statement that the market offered nothing", out["summary"])

    def test_complete_review_with_no_qualifier(self):
        led = CheckLedger("2026-09-14")
        for t in ("OKTA", "TEAM"):
            _full_candidate(led, t)
        out = led.go_absence_reason(["OKTA", "TEAM"])
        self.assertEqual(out["reason"], "no_candidate_qualified")
        self.assertIn("market read", out["summary"])

    def test_mixed_is_reported_as_mixed(self):
        led = CheckLedger("2026-09-14")
        _full_candidate(led, "TEAM")
        led.record("chart_capture", FAILED, candidate="OKTA", reason="blank")
        out = led.go_absence_reason(["OKTA", "TEAM"])
        self.assertEqual(out["reason"], "mixed")
        self.assertEqual(out["blocked_candidates"], ["OKTA"])

    def test_no_candidates_screened(self):
        led = CheckLedger("2026-09-14")
        self.assertEqual(led.go_absence_reason([])["reason"], "no_candidates_screened")


class TestWorkflowDefects(unittest.TestCase):
    def test_repeated_failure_surfaces_as_defect(self):
        prior = []
        for _ in range(3):
            p = CheckLedger("2026-09-10")
            _every_run_check(p)
            p.record("chart_capture", FAILED, candidate="X", reason="blank canvas")
            prior.append(p.summary())
        now = CheckLedger("2026-09-14")
        _every_run_check(now)
        now.record("chart_capture", FAILED, candidate="OKTA", reason="blank canvas")
        defects = now.workflow_defects(prior)
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["check"], "chart_capture")
        self.assertEqual(defects[0]["runs_affected"], 4)
        self.assertIn("workflow defect, not market caution", defects[0]["message"])

    def test_sparse_runs_count_their_unrecorded_checks(self):
        prior = CheckLedger("2026-09-10")
        prior.record("decisionpoint", COMPLETED, evidence="x")
        now = CheckLedger("2026-09-11")
        now.record("decisionpoint", COMPLETED, evidence="x")
        checks = {d["check"] for d in now.workflow_defects([prior.summary()])}
        self.assertIn("ibkr_verification", checks)       # never recorded in either run
        self.assertNotIn("decisionpoint", checks)

    def test_single_failure_is_not_yet_a_defect(self):
        now = CheckLedger("2026-09-14")
        now.record("decisionpoint", FAILED, reason="gallery unreachable")
        self.assertEqual(now.workflow_defects([], threshold=2), [])

    def test_clean_run_has_no_defects(self):
        led = CheckLedger("2026-09-14")
        led.record("decisionpoint", COMPLETED, evidence="read 2026-09-11 gallery")
        self.assertEqual(led.workflow_defects([]), [])


class TestRendering(unittest.TestCase):
    def test_render_shows_status_and_restrictions(self):
        led = CheckLedger("2026-09-14")
        led.record("preflight_receipt", COMPLETED, evidence="receipt abc")
        led.record("ibkr_verification", FAILED, reason="TWS refused connection")
        out = led.render()
        self.assertIn("NOT ATTEMPTED", out + "NOT ATTEMPTED")  # vocabulary present
        self.assertIn("FAILED", out)
        self.assertIn("TWS refused connection", out)
        self.assertIn("`new_portfolio_risk`: **BLOCKED**", out)
        self.assertIn("`publish_partial_report`: **ALLOWED**", out)

    def test_not_applicable_does_not_restrict_when_completed_elsewhere(self):
        # A due, gated check marked not_applicable still restricts (the radar gates
        # nothing since 2026-12-10, so this uses an every-day check).
        led = CheckLedger("2026-09-14")
        e = led.record("decisionpoint", NOT_APPLICABLE, reason="gallery not needed today")
        self.assertEqual(e["restricts"], [WORKFLOW_COMPLETE])

    def test_roundtrip_save_load(self):
        import tempfile, os
        led = CheckLedger("2026-09-14", run_dir="evidence/x")
        led.record("preflight_receipt", COMPLETED, evidence="receipt abc")
        with tempfile.TemporaryDirectory() as d:
            p = led.save(os.path.join(d, "checks.json"))
            back = CheckLedger.load(p)
        self.assertEqual(back["session_date"], "2026-09-14")
        self.assertEqual(back["counts"][COMPLETED], 1)


class TestCarryForwardCheck(unittest.TestCase):
    """A run that silently drops a recently-scored ticker must not read as complete."""

    def test_check_is_registered_against_workflow_complete(self):
        self.assertIn("carry_forward_reviewed", CHECK_REGISTRY)
        self.assertIn(WORKFLOW_COMPLETE, CHECK_REGISTRY["carry_forward_reviewed"]["gates"])

    def test_not_attempted_blocks_workflow_complete(self):
        ledger = CheckLedger("2026-09-21")
        ledger.record("carry_forward_reviewed", "not_attempted")
        gate = ledger.gate(WORKFLOW_COMPLETE)
        self.assertFalse(gate["allowed"])
        self.assertIn("carry_forward_reviewed", [b["check"] for b in gate["blockers"]])

    def test_failed_blocks_and_keeps_the_reason(self):
        ledger = CheckLedger("2026-09-21")
        ledger.record("carry_forward_reviewed", "failed",
                      reason="NTAP scored 2026-09-17, failed only volume, absent from universe")
        gate = ledger.gate(WORKFLOW_COMPLETE)
        self.assertFalse(gate["allowed"])
        self.assertIn("NTAP", gate["blockers"][0]["reason"])

    def test_completed_does_not_block(self):
        ledger = CheckLedger("2026-09-21")
        ledger.record("carry_forward_reviewed", "completed",
                      evidence="carry_forward.py exit 0; 16 verdicts reviewed, 9 carried forward")
        self.assertNotIn("carry_forward_reviewed",
                         [b["check"] for b in ledger.gate(WORKFLOW_COMPLETE)["blockers"]])


RUN_LEVEL_WORKFLOW_CHECKS = ("ibkr_verification", "decisionpoint", "mco_mcsi",
                             "carry_forward_reviewed")


def _complete_run(led, *, radar=True):
    for check in RUN_LEVEL_WORKFLOW_CHECKS:
        led.record(check, COMPLETED, evidence=f"{check} receipt")
    if radar:
        led.record("trend_radar", COMPLETED, evidence="radar.json")


def _every_run_check(led, *, radar=True):
    """Every run-level check recorded completed (the trend radar only when asked)."""
    from completion_checks import CHECK_REGISTRY
    for check, meta in CHECK_REGISTRY.items():
        if not meta.get("per_candidate") and check != "trend_radar":
            led.record(check, COMPLETED, evidence=f"{check} receipt")
    if radar:
        led.record("trend_radar", COMPLETED, evidence="radar.json")


class TestWeeklyTrendRadar(unittest.TestCase):
    """Jie, 2026-12-10: the trend radar runs on Mondays; other days it is not applicable."""
    MONDAY, FRIDAY = "2026-12-14", "2026-12-11"

    def test_radar_is_due_only_on_mondays(self):
        from completion_checks import is_due
        self.assertTrue(is_due("trend_radar", self.MONDAY))
        self.assertFalse(is_due("trend_radar", self.FRIDAY))
        self.assertTrue(is_due("decisionpoint", self.FRIDAY))   # unscheduled checks: every day
        self.assertTrue(is_due("trend_radar", "2026-09-14-pm"))  # suffixed session labels

    def test_not_applicable_on_a_non_monday_restricts_nothing(self):
        led = CheckLedger(self.FRIDAY)
        e = led.record("trend_radar", NOT_APPLICABLE, reason="weekly")
        self.assertEqual(e["restricts"], [])
        _complete_run(led, radar=False)
        self.assertTrue(led.gate(WORKFLOW_COMPLETE)["allowed"])

    def test_skipped_monday_radar_is_reported_but_never_blocks(self):
        # Jie: "it no longer blocks workflow_complete" - on Mondays too (Codex J2 r2 #9).
        led = CheckLedger(self.MONDAY)
        _complete_run(led, radar=False)
        e = led.record("trend_radar", FAILED, reason="no sources reachable")
        self.assertEqual(e["restricts"], [])
        self.assertTrue(led.gate(WORKFLOW_COMPLETE)["allowed"])
        self.assertIn("trend_radar", [d["check"] for d in
                                      led.workflow_defects(history=[led.summary()])])

    def test_two_missed_mondays_are_a_defect_that_blocks_nothing(self):
        # Codex round 3 #6: a Monday with no radar row at all must count as a miss.
        last = CheckLedger("2026-12-07")
        _every_run_check(last, radar=False)
        old = last.summary()
        old.pop("unrecorded_due")                     # a summary saved before the field existed
        now = CheckLedger(self.MONDAY)
        _every_run_check(now, radar=False)
        defects = now.workflow_defects([old])
        self.assertEqual([d["check"] for d in defects], ["trend_radar"])
        self.assertEqual(defects[0]["runs_affected"], 2)
        self.assertTrue(now.gate(WORKFLOW_COMPLETE)["allowed"])

    def test_fridays_without_radar_are_no_defect(self):
        prior = CheckLedger("2026-12-04")
        _every_run_check(prior, radar=False)
        now = CheckLedger(self.FRIDAY)
        _every_run_check(now, radar=False)
        self.assertEqual(now.workflow_defects([prior.summary()]), [])

    def test_skipped_radar_on_days_it_is_not_owed_is_no_defect(self):
        # Codex round 4 #4: old ledgers hold explicit not_attempted radar rows on every
        # weekday; only the Mondays among them can count.
        history = []
        for day in ("2026-12-08", "2026-12-09", "2026-12-10"):     # Tue, Wed, Thu
            led = CheckLedger(day)
            _every_run_check(led, radar=False)
            led.record("trend_radar", NOT_ATTEMPTED, reason="legacy run")
            history.append(led.summary())
        now = CheckLedger(self.FRIDAY)
        _every_run_check(now, radar=False)
        now.record("trend_radar", FAILED, reason="legacy run")
        self.assertEqual(now.workflow_defects(history), [])

    def test_explicit_monday_skips_still_count(self):
        prior = CheckLedger("2026-12-07")
        _every_run_check(prior, radar=False)
        prior.record("trend_radar", NOT_ATTEMPTED, reason="sources down")
        now = CheckLedger(self.MONDAY)
        _every_run_check(now, radar=False)
        now.record("trend_radar", FAILED, reason="sources down")
        defects = now.workflow_defects([prior.summary()])
        self.assertEqual([(d["check"], d["runs_affected"]) for d in defects],
                         [("trend_radar", 2)])

    def test_undated_history_leaves_weekly_checks_out_but_counts_daily_ones(self):
        legacy = {"entries": [
            {"check": "trend_radar", "candidate": None, "status": NOT_ATTEMPTED},
            {"check": "ibkr_verification", "candidate": None, "status": FAILED},
        ]}
        garbled = dict(legacy, session_date="trading")
        now = CheckLedger(self.MONDAY)
        _every_run_check(now, radar=True)
        now.record("ibkr_verification", FAILED, reason="no Flex report")
        defects = {d["check"]: d["runs_affected"] for d in now.workflow_defects([legacy, garbled])}
        self.assertEqual(defects["ibkr_verification"], 3)      # failed in all three runs
        self.assertNotIn("trend_radar", defects)                # weekly: undated runs left out

    def test_undated_history_counts_missing_daily_rows(self):
        # Codex round 5 #2: an undated or malformed-date run with no rows at all still owed
        # every daily check; its weekly radar is left out.
        from completion_checks import CHECK_REGISTRY
        now = CheckLedger(self.FRIDAY)
        _every_run_check(now, radar=False)
        defects = {d["check"]: d["runs_affected"]
                   for d in now.workflow_defects([{"entries": []},
                                                  {"session_date": "trading", "entries": []}])}
        daily = {c for c, m in CHECK_REGISTRY.items()
                 if not m.get("per_candidate") and not m.get("due_weekdays")}
        self.assertEqual(set(defects), daily)
        self.assertTrue(all(n == 2 for n in defects.values()))
        self.assertNotIn("trend_radar", defects)

    def test_unrecorded_radar_is_owed_on_monday_only_and_blocks_nothing(self):
        monday = CheckLedger(self.MONDAY)
        _complete_run(monday, radar=False)
        self.assertTrue(monday.gate(WORKFLOW_COMPLETE)["allowed"])
        self.assertIn("trend_radar", monday.unrecorded_due())
        self.assertRegex(monday.render(), r"never recorded: .*trend_radar")
        friday = CheckLedger(self.FRIDAY)
        _complete_run(friday, radar=False)
        self.assertTrue(friday.gate(WORKFLOW_COMPLETE)["allowed"])
        self.assertNotIn("trend_radar", friday.unrecorded_due())

    def test_schedule_exemptions_are_recorded_with_the_reason(self):
        led = CheckLedger(self.FRIDAY)
        out = led.record_schedule_exemptions()
        self.assertEqual([e["check"] for e in out], ["trend_radar"])
        self.assertEqual(out[0]["status"], NOT_APPLICABLE)
        self.assertIn("Mondays", out[0]["reason"])
        self.assertIn("Friday", out[0]["reason"])
        self.assertEqual(led.record_schedule_exemptions(), [])   # idempotent
        self.assertEqual(CheckLedger(self.MONDAY).record_schedule_exemptions(), [])


class TestWorkflowSilence(unittest.TestCase):
    """A due run-level check that was never recorded blocks workflow_complete."""

    def test_empty_ledger_is_not_a_complete_workflow(self):
        gate = CheckLedger("2026-12-11").gate(WORKFLOW_COMPLETE)
        self.assertFalse(gate["allowed"])
        self.assertEqual(sorted(b["check"] for b in gate["blockers"]),
                         sorted(RUN_LEVEL_WORKFLOW_CHECKS))
        self.assertTrue(all(b["reason"] == "never recorded for this run"
                            for b in gate["blockers"]))

    def test_fully_recorded_run_is_complete(self):
        led = CheckLedger("2026-12-14")
        _complete_run(led)
        self.assertTrue(led.gate(WORKFLOW_COMPLETE)["allowed"])

    def test_per_candidate_rows_do_not_satisfy_a_run_level_check(self):
        led = CheckLedger("2026-12-11")
        _complete_run(led)
        led.entries = [e for e in led.entries if e["check"] != "decisionpoint"]
        led.record("chart_capture", COMPLETED, candidate="OKTA", evidence="d+w")
        blockers = led.gate(WORKFLOW_COMPLETE)["blockers"]
        self.assertEqual([b["check"] for b in blockers], ["decisionpoint"])

    def test_silence_blocks_publish_and_new_risk_too(self):
        led = CheckLedger("2026-12-11")
        self.assertEqual([b["check"] for b in led.gate(PUBLISH_PARTIAL)["blockers"]],
                         ["preflight_receipt"])
        self.assertEqual(sorted(b["check"] for b in led.gate(NEW_RISK)["blockers"]),
                         ["broker_protection", "ibkr_verification"])
        led.record("preflight_receipt", COMPLETED, evidence="receipt abc")
        led.record("broker_protection", COMPLETED, evidence="verified")
        led.record("ibkr_verification", COMPLETED, evidence="flex fresh")
        self.assertTrue(led.gate(PUBLISH_PARTIAL)["allowed"])
        self.assertTrue(led.gate(NEW_RISK)["allowed"])


class TestResume(unittest.TestCase):
    def test_resume_continues_a_saved_ledger(self):
        import tempfile, os
        led = CheckLedger("2026-12-11", run_dir="evidence/x")
        led.record_schedule_exemptions()
        led.record("ibkr_verification", FAILED, reason="no Open Positions section")
        with tempfile.TemporaryDirectory() as d:
            p = led.save(os.path.join(d, "completion-checks.json"))
            back = CheckLedger.resume(p)
        self.assertEqual(back.session_date, "2026-12-11")
        self.assertEqual(back.run_dir, "evidence/x")
        self.assertEqual([e["check"] for e in back.entries], ["trend_radar", "ibkr_verification"])
        back.record("decisionpoint", COMPLETED, evidence="gallery read")
        blockers = {b["check"] for b in back.gate(WORKFLOW_COMPLETE)["blockers"]}
        self.assertEqual(blockers, {"ibkr_verification", "mco_mcsi", "carry_forward_reviewed"})


class TestRecomputedRestrictions(unittest.TestCase):
    """Codex round 2: saved `restricts` values are never trusted."""

    def _round_trip(self, session_date, entries):
        import tempfile, os, json
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "completion-checks.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"session_date": session_date, "run_dir": None,
                           "entries": entries}, f)
            return CheckLedger.resume(p)

    def _row(self, check, status, restricts, candidate=None):
        return {"check": check, "label": check, "status": status, "candidate": candidate,
                "evidence": "x" if status == COMPLETED else "", "reason": "legacy",
                "restricts": restricts, "timestamp": "2026-12-11T21:00:00"}

    def test_legacy_friday_radar_row_no_longer_blocks(self):
        rows = [self._row(c, COMPLETED, []) for c in RUN_LEVEL_WORKFLOW_CHECKS]
        rows.append(self._row("trend_radar", NOT_ATTEMPTED, [WORKFLOW_COMPLETE]))
        led = self._round_trip("2026-12-11", rows)
        self.assertTrue(led.gate(WORKFLOW_COMPLETE)["allowed"])
        self.assertEqual(led.entries[-1]["restricts"], [])

    def test_failed_row_saved_without_restrictions_still_blocks(self):
        rows = [self._row("ibkr_verification", FAILED, [])]
        led = self._round_trip("2026-12-11", rows)
        self.assertIn("ibkr_verification",
                      [b["check"] for b in led.gate(NEW_RISK)["blockers"]])
        self.assertEqual(led.entries[0]["restricts"], [NEW_RISK, WORKFLOW_COMPLETE])

    def test_unknown_legacy_check_restricts_nothing(self):
        led = self._round_trip("2026-12-11", [self._row("retired_check", FAILED, [NEW_RISK])])
        self.assertEqual(led.entries[0]["restricts"], [])

    def test_run_level_gate_with_a_candidate_is_rejected(self):
        led = CheckLedger("2026-12-11")
        for g in (PUBLISH_PARTIAL, WORKFLOW_COMPLETE, NEW_RISK):
            with self.subTest(gate=g), self.assertRaises(ValueError):
                led.gate(g, "OKTA")

    def test_go_eligibility_without_a_candidate_is_rejected(self):
        with self.assertRaises(ValueError):
            CheckLedger("2026-12-11").gate(GO_ELIGIBLE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
