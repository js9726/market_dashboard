from __future__ import annotations

import hashlib
import json
import unittest
from datetime import datetime, timedelta
from unittest import mock

import holdings_review as hr
import preflight
import cli_run


def signed_receipt(broker: dict, generated: datetime) -> dict:
    receipt = {
        "generated_at": generated.isoformat(timespec="seconds"),
        "session_date": generated.date().isoformat(),
        "status": "PASS",
        "hard_failures": [],
        "warnings": [],
        "checks": {"broker_protection": broker},
    }
    receipt["receipt_hash"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    return receipt


class BrokerPreflightTests(unittest.TestCase):
    def test_local_order_feed_failure_is_a_hard_publication_block(self):
        with mock.patch.object(
            hr, "fetch_broker_snapshot",
            return_value={"positions": [{"ticker": "NET", "qty": 2}], "orders": None},
        ):
            result = preflight.check_broker_protection("local")
        self.assertFalse(result["ok"])
        self.assertTrue(result["hard"])
        self.assertFalse(result["publication_allowed"])
        self.assertEqual(result["feed_state"], "ORDER-FEED-UNVERIFIED")

    def test_verified_unprotected_position_warns_and_blocks_new_risk_not_brief(self):
        with mock.patch.object(
            hr, "fetch_broker_snapshot",
            return_value={"positions": [{"ticker": "NET", "qty": 2}], "orders": []},
        ):
            result = preflight.check_broker_protection("local")
        self.assertFalse(result["ok"])
        self.assertFalse(result["hard"])
        self.assertTrue(result["publication_allowed"])
        self.assertTrue(result["new_risk_block"])
        self.assertEqual(result["unprotected_tickers"], ["NET"])

    def test_verified_queued_net_stop_is_reported_without_identifiers(self):
        orders = [{
            "ticker": "NET", "side": "SELL", "order_type": "STOP_LIMIT",
            "order_status": "WAITING_SUBMIT", "remaining_qty": 2,
            "trigger_price": 268.22, "limit_price": 268.22,
            "order_id": "must-not-leak", "acc_id": "must-not-leak",
        }]
        with mock.patch.object(
            hr, "fetch_broker_snapshot",
            return_value={"positions": [{"ticker": "NET", "qty": 2}], "orders": orders},
        ):
            result = preflight.check_broker_protection("local")
        self.assertTrue(result["ok"])
        self.assertEqual(result["queued_tickers"], ["NET"])
        self.assertEqual(result["counts"]["PROTECTED-QUEUED"], 1)
        self.assertNotIn("must-not-leak", json.dumps(result))

    def test_ci_saas_mode_is_explicitly_unverified_without_false_protection(self):
        result = preflight.check_broker_protection("unavailable")
        self.assertEqual(result["feed_state"], "ORDER-FEED-UNVERIFIED")
        self.assertFalse(result["order_feed_verified"])
        self.assertTrue(result["publication_allowed"])
        self.assertTrue(result["new_risk_block"])


class PublicationReceiptTests(unittest.TestCase):
    def test_fresh_signed_receipt_with_publication_permission_passes(self):
        now = datetime.now()
        receipt = signed_receipt({"publication_allowed": True}, now)
        self.assertEqual(preflight.validate_receipt_for_publication(receipt, now=now)[0], True)

    def test_stale_or_tampered_or_feed_blocked_receipt_fails(self):
        now = datetime.now()
        stale = signed_receipt({"publication_allowed": True}, now - timedelta(minutes=16))
        self.assertFalse(preflight.validate_receipt_for_publication(stale, now=now)[0])

        tampered = signed_receipt({"publication_allowed": True}, now)
        tampered["checks"]["broker_protection"]["publication_allowed"] = False
        self.assertFalse(preflight.validate_receipt_for_publication(tampered, now=now)[0])

        blocked = signed_receipt({"publication_allowed": False}, now)
        self.assertFalse(preflight.validate_receipt_for_publication(blocked, now=now)[0])

    def test_cli_post_gate_rejects_missing_receipt_before_network(self):
        with self.assertRaises(SystemExit) as raised:
            cli_run._require_publication_preflight(None)
        self.assertEqual(raised.exception.code, 2)

    def test_prompt_block_never_upgrades_an_unverified_feed(self):
        block = cli_run._build_live_block(
            (None, None), {},
            broker_protection={
                "broker_scope": "NONE", "feed_state": "ORDER-FEED-UNVERIFIED",
                "order_feed_verified": False, "new_risk_block": True,
            },
        )
        self.assertIn("ORDER FEED UNVERIFIED", block)
        self.assertIn("new_risk_block=True", block)


def _capture_text(n: int, url: str = "https://finviz.com/groups?g=industry&v=210&o=name&st=d1",
                  age_hours: float = 0.0) -> str:
    """What THEMES_CAPTURE_JS returns from the live page, with n industries."""
    from datetime import datetime, timedelta, timezone
    taken = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    rows = ",\n".join(
        f'{{"ticker":"ind{i}","label":"Industry {i}","perfT":0.1,"perfW":{i / 10:.2f},'
        f'"perfM":{i / 5:.2f},"perfQ":1.5}}' for i in range(n))
    return f"<!-- finviz groups capture {url} {taken} -->\nFinvizInitGroupsPerformance([{rows}])"


class ThemesCaptureTests(unittest.TestCase):
    """Cloudflare blocks the script fetch; a fresh browser read of the same page counts."""

    def setUp(self):
        import tempfile
        from finviz_classify import FinvizUnavailable
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        blocked = mock.patch("finviz_classify.industry_performance",
                             side_effect=FinvizUnavailable("bot_check", "Just a moment..."))
        self.live = blocked.start()
        self.addCleanup(blocked.stop)

    def capture(self, text: str, age_hours: float = 0.0):
        import os
        import time
        from pathlib import Path
        p = Path(self.tmp.name) / "finviz_groups_capture.txt"
        p.write_text(text, encoding="utf-8")
        t = time.time() - age_hours * 3600
        os.utime(p, (t, t))
        return p

    def test_blocked_fetch_without_capture_fails_and_names_the_way_out(self):
        r = preflight.check_themes()
        self.assertFalse(r["ok"])
        self.assertIn("--themes-capture", r["detail"])

    def test_fresh_capture_passes_and_says_where_it_came_from(self):
        r = preflight.check_themes(self.capture(_capture_text(144)))
        self.assertTrue(r["ok"], r["detail"])
        self.assertEqual(r["count"], 144)
        self.assertIn("browser capture", r["source"])
        self.assertIn("live fetch failed: bot_check", r["source"])
        self.assertEqual(r["top"][0]["industry"], "Industry 143")   # ranked by 1M perf

    def test_stale_capture_fails(self):
        r = preflight.check_themes(self.capture(_capture_text(144, age_hours=7)))
        self.assertFalse(r["ok"])
        self.assertIn("h ago", r["detail"])

    def test_old_capture_copied_today_still_fails(self):
        # Codex round 2: a fresh mtime must not refresh an old capture.
        r = preflight.check_themes(self.capture(_capture_text(144, age_hours=30), age_hours=0))
        self.assertFalse(r["ok"])
        self.assertIn("30.0 h ago", r["detail"])

    def test_capture_a_minute_in_the_future_fails(self):
        # Codex round 3 #5: the header comes from this PC's own browser clock, so any
        # future time is refused (the old five-minute tolerance is gone).
        r = preflight.check_themes(self.capture(_capture_text(144, age_hours=-1 / 60)))
        self.assertFalse(r["ok"])
        self.assertIn("future", r["detail"])

    def test_future_capture_time_fails(self):
        r = preflight.check_themes(self.capture(_capture_text(144, age_hours=-2)))
        self.assertFalse(r["ok"])
        self.assertIn("future", r["detail"])

    def test_capture_without_header_fails(self):
        text = _capture_text(144).split("\n", 1)[1]
        r = preflight.check_themes(self.capture(text))
        self.assertFalse(r["ok"])
        self.assertIn("header", r["detail"])

    def test_lookalike_urls_fail(self):
        for url in ("https://example.com/?u=https://finviz.com/groups?g=industry",
                    "https://finviz.com.evil.example/groups?g=industry",
                    "http://finviz.com/groups?g=industry",
                    "https://finviz.com/screener?g=industry",
                    "https://finviz.com/groups?g=sector",
                    "https://user@finviz.com/groups?g=industry"):
            with self.subTest(url=url):
                r = preflight.check_themes(self.capture(_capture_text(144, url=url)))
                self.assertFalse(r["ok"])
                self.assertIn("industry groups page", r["detail"])

    def test_short_capture_fails_as_broken_not_flat(self):
        r = preflight.check_themes(self.capture(_capture_text(40)))
        self.assertFalse(r["ok"])
        self.assertIn("NOT a flat market", r["detail"])

    def test_capture_of_another_page_fails(self):
        r = preflight.check_themes(self.capture(_capture_text(144, url="https://example.com/x")))
        self.assertFalse(r["ok"])
        self.assertIn("industry groups page", r["detail"])

    def test_missing_capture_file_fails(self):
        from pathlib import Path
        r = preflight.check_themes(Path(self.tmp.name) / "absent.txt")
        self.assertFalse(r["ok"])
        self.assertIn("unreadable", r["detail"])

    def test_live_fetch_wins_when_it_works(self):
        self.live.side_effect = None
        self.live.return_value = [{"industry": f"I{i}", "perf_1m": float(i)} for i in range(120)]
        r = preflight.check_themes(self.capture(_capture_text(144)))
        self.assertTrue(r["ok"])
        self.assertEqual(r["source"], "live Finviz fetch")
        self.assertEqual(r["count"], 120)

    def test_capture_js_matches_the_python_parser(self):
        """The JS keeps the fields in the order finviz_classify.GROUP_ROW expects."""
        for key in ('"ticker"', '"label"', '"perfT"', '"perfW"', '"perfM"', '"perfQ"',
                    "FinvizInitGroupsPerformance(", "finviz groups capture", "location.href"):
            self.assertIn(key, preflight.THEMES_CAPTURE_JS)


if __name__ == "__main__":
    unittest.main()
