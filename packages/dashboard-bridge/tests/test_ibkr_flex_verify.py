"""--flex and --flex-verify must not need TWS; a Flex report verifies the IBKR book only
when it is fresh and actually lists open positions (Jie, 2026-12-10)."""
from __future__ import annotations

import datetime
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ibkr_bridge

UTC = datetime.timezone.utc
# 2026-12-11 02:00 ET == 07:00 UTC (EST, UTC-5)
NOW = datetime.datetime(2026, 12, 11, 7, 0, tzinfo=UTC)

POSITIONS = """
  <OpenPositions>
    <OpenPosition accountId="U0000000" symbol="RBRK" assetCategory="STK" position="40"
                  markPrice="80.5" costBasisPrice="71.2" currency="USD" levelOfDetail="SUMMARY"/>
    <OpenPosition accountId="U0000000" symbol="RBRK" assetCategory="STK" position="40"
                  markPrice="80.5" costBasisPrice="71.2" currency="USD" levelOfDetail="LOT"/>
  </OpenPositions>"""


def flex_xml(when="20261211;015907", to_date="20261210", positions=True, trades=1):
    trade = '<Trade accountId="U0000000" symbol="RBRK" buySell="BUY" quantity="10"/>'
    return ET.fromstring(f"""
<FlexQueryResponse queryName="market_dashboard" type="AF">
 <FlexStatements count="1">
  <FlexStatement accountId="U0000000" fromDate="{to_date}" toDate="{to_date}"
                 period="LastBusinessDay" whenGenerated="{when}">
   <AccountInformation accountId="U0000000"/>
   <EquitySummaryInBase/>
   <Trades>{trade * trades}</Trades>
   {POSITIONS if positions else ""}
  </FlexStatement>
 </FlexStatements>
</FlexQueryResponse>""")


class FlexVerificationTests(unittest.TestCase):
    def test_fresh_report_with_positions_verifies(self):
        r = ibkr_bridge.flex_verification(flex_xml(), now=NOW)
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual(r["age_hours"], 0.01)          # 01:59:07 ET -> 02:00 ET (53 s)
        self.assertEqual(r["positions"], [{
            "symbol": "RBRK", "asset_category": "STK", "quantity": 40.0,
            "mark_price": 80.5, "cost_basis_price": 71.2, "currency": "USD"}])
        self.assertEqual(r["trades_in_period"], 1)
        self.assertNotIn("U0000000", json.dumps(r))      # account id never in the receipt

    def test_missing_positions_section_is_unverified_not_empty(self):
        r = ibkr_bridge.flex_verification(flex_xml(positions=False), now=NOW)
        self.assertFalse(r["verified"])
        self.assertFalse(r["positions_section"])
        self.assertEqual(r["positions"], [])
        self.assertIn("Open Positions", r["reason"])
        self.assertNotIn("market_dashboard", json.dumps(r))   # the query name is free text: never copied

    def test_report_older_than_a_day_fails(self):
        r = ibkr_bridge.flex_verification(flex_xml(when="20261210;015000"), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("24 h", r["reason"])

    def test_report_just_under_a_day_passes(self):
        r = ibkr_bridge.flex_verification(flex_xml(when="20261210;021000"), now=NOW)
        self.assertTrue(r["verified"], r["reason"])

    def test_when_generated_is_new_york_time_not_utc(self):
        # 01:59:07 read as UTC would look 5 h old at 07:00 UTC; it is two minutes old.
        r = ibkr_bridge.flex_verification(flex_xml(), now=NOW)
        self.assertEqual(r["generated_at_utc"], "2026-12-11T06:59:07+00:00")

    def test_monday_report_covering_friday_passes(self):
        monday_08_et = datetime.datetime(2026, 12, 14, 13, 0, tzinfo=UTC)
        r = ibkr_bridge.flex_verification(
            flex_xml(when="20261214;075500", to_date="20261211"), now=monday_08_et)
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual(r["data_lag_days"], 3)

    def test_old_data_fails_even_when_generated_now(self):
        r = ibkr_bridge.flex_verification(flex_xml(to_date="20261201"), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("2026-12-01", r["reason"])

    def test_missing_when_generated_fails(self):
        r = ibkr_bridge.flex_verification(flex_xml(when=""), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("age is unknown", r["reason"])

    def test_no_statement_fails(self):
        r = ibkr_bridge.flex_verification(ET.fromstring("<FlexQueryResponse/>"), now=NOW)
        self.assertFalse(r["verified"])


def statement(acct="U0000000", to_date="20261210", when="20261211;015907", rows=None):
    body = "" if rows is None else f"<OpenPositions>{rows}</OpenPositions>"
    return (f'<FlexStatement accountId="{acct}" fromDate="{to_date}" toDate="{to_date}" '
            f'period="LastBusinessDay" whenGenerated="{when}">{body}</FlexStatement>')


def row(symbol="RBRK", qty="40", detail="SUMMARY", report_date=None):
    rd = f' reportDate="{report_date}"' if report_date else ""
    return (f'<OpenPosition accountId="U0000000" symbol="{symbol}" assetCategory="STK" '
            f'position="{qty}" markPrice="1" costBasisPrice="1" currency="USD" '
            f'levelOfDetail="{detail}"{rd}/>')


def report(*statements):
    return ET.fromstring('<FlexQueryResponse queryName="market_dashboard" type="AF">'
                         f'<FlexStatements>{"".join(statements)}</FlexStatements>'
                         '</FlexQueryResponse>')


class FlexCoverageTests(unittest.TestCase):
    """Codex round 2: every account needs its own readable, dated Open Positions."""

    def test_one_account_without_positions_section_fails_the_whole_book(self):
        r = ibkr_bridge.flex_verification(
            report(statement(rows=row()), statement(acct="U0000001")), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("1 of 2", r["reason"])
        self.assertNotIn("U000000", json.dumps(r))

    def test_every_account_with_a_section_verifies(self):
        r = ibkr_bridge.flex_verification(
            report(statement(rows=row()), statement(acct="U0000001", rows=row("NVDA"))), now=NOW)
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual([p["symbol"] for p in r["positions"]], ["NVDA", "RBRK"])

    def test_empty_section_is_a_verified_empty_book(self):
        r = ibkr_bridge.flex_verification(report(statement(rows="")), now=NOW)
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual(r["positions"], [])

    def test_lot_only_rows_are_unreadable_not_empty(self):
        r = ibkr_bridge.flex_verification(report(statement(rows=row(detail="LOT"))), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("LOT", r["reason"])

    def test_row_without_numeric_position_fails(self):
        r = ibkr_bridge.flex_verification(report(statement(rows=row(qty=""))), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("finite position", r["reason"])

    def test_row_dated_after_its_statement_fails(self):
        r = ibkr_bridge.flex_verification(
            report(statement(rows=row(report_date="20261211"))), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("outside the statement window", r["reason"])

    def test_row_dated_on_its_statement_passes(self):
        r = ibkr_bridge.flex_verification(
            report(statement(rows=row(report_date="20261210"))), now=NOW)
        self.assertTrue(r["verified"], r["reason"])

    def test_one_stale_account_fails_the_book(self):
        r = ibkr_bridge.flex_verification(
            report(statement(rows=row()), statement(acct="U0000001", to_date="20261201",
                                                    rows=row("NVDA"))), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("2026-12-01", r["reason"])

    def test_exactly_24_hours_is_not_under_a_day(self):
        r = ibkr_bridge.flex_verification(flex_xml(when="20261210;020000"), now=NOW)
        self.assertFalse(r["verified"])
        self.assertIn("under 24 h", r["reason"])


def stmt_at(when, to_date="20261210", rows=None, from_date=None, acct="U0000000"):
    body = "" if rows is None else f"<OpenPositions>{rows}</OpenPositions>"
    return (f'<FlexStatement accountId="{acct}" fromDate="{from_date or to_date}" toDate="{to_date}" '
            f'period="LastBusinessDay" whenGenerated="{when}">{body}</FlexStatement>')


def row_attrs(**attrs):
    base = {"accountId": "U0000000", "symbol": "RBRK", "assetCategory": "STK", "position": "40",
            "markPrice": "1", "costBasisPrice": "1", "currency": "USD", "levelOfDetail": "SUMMARY"}
    base.update(attrs)
    return "<OpenPosition " + " ".join(f'{k}="{v}"' for k, v in base.items()) + "/>"


class FlexBoundsTests(unittest.TestCase):
    """Codex round 3: every statement's time and dates bounded; finite numbers; lot rows
    covered by a Summary row; no free text in the receipt."""

    def verify(self, *statements, query_name="market_dashboard"):
        root = ET.fromstring(f'<FlexQueryResponse queryName="{query_name}" type="AF">'
                             f'<FlexStatements>{"".join(statements)}</FlexStatements></FlexQueryResponse>')
        return ibkr_bridge.flex_verification(root, now=NOW)

    def test_future_generation_in_a_second_statement_fails(self):
        r = self.verify(stmt_at("20261211;015907", rows=row()), stmt_at("20261211;040000", rows=row("NVDA")))
        self.assertFalse(r["verified"])
        self.assertIn("statement 2 of 2", r["reason"])
        self.assertIn("future", r["reason"])

    def test_generation_within_clock_skew_passes(self):
        r = self.verify(stmt_at("20261211;020300", rows=row()))      # 3 min ahead of NOW
        self.assertTrue(r["verified"], r["reason"])

    def test_generation_beyond_clock_skew_fails(self):
        r = self.verify(stmt_at("20261211;020600", rows=row()))      # 6 min ahead of NOW
        self.assertFalse(r["verified"])
        self.assertIn("future", r["reason"])

    def test_age_is_the_oldest_statements(self):
        r = self.verify(stmt_at("20261211;015907", rows=row()), stmt_at("20261210;090000", rows=row("NVDA")))
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual(r["age_hours"], max(r["statement_age_hours"]))

    def test_statement_dated_after_today_fails(self):
        r = self.verify(stmt_at("20261211;015907", to_date="20261212", rows=row()))
        self.assertFalse(r["verified"])
        self.assertIn("after today", r["reason"])

    def test_statement_starting_after_it_ends_fails(self):
        r = self.verify(stmt_at("20261211;015907", from_date="20261211", rows=row()))
        self.assertFalse(r["verified"])
        self.assertIn("after its end", r["reason"])

    def test_row_dated_before_the_window_fails(self):
        r = self.verify(stmt_at("20261211;015907", rows=row(report_date="20261201")))
        self.assertFalse(r["verified"])
        self.assertIn("outside the statement window", r["reason"])

    def test_nonfinite_quantities_and_prices_fail(self):
        for attrs in ({"position": "NaN"}, {"position": "inf"}, {"position": "-Infinity"},
                      {"markPrice": "nan"}, {"costBasisPrice": "Infinity"}):
            with self.subTest(attrs=attrs):
                r = self.verify(stmt_at("20261211;015907", rows=row_attrs(**attrs)))
                self.assertFalse(r["verified"])
                json.dumps(r, allow_nan=False)   # the receipt itself stays valid JSON

    def test_lot_row_without_its_summary_row_fails(self):
        rows = row("RBRK") + row("NVDA", detail="LOT")
        r = self.verify(stmt_at("20261211;015907", rows=rows))
        self.assertFalse(r["verified"])
        self.assertIn("no Summary row", r["reason"])

    def test_lot_rows_matched_by_conid(self):
        rows = row_attrs(conid="111", symbol="BRK B") + row_attrs(conid="111", symbol="BRK B", levelOfDetail="LOT")
        r = self.verify(stmt_at("20261211;015907", rows=rows))
        self.assertTrue(r["verified"], r["reason"])
        self.assertEqual([p["symbol"] for p in r["positions"]], ["BRK B"])

    def test_summary_in_another_statement_does_not_cover_a_lot_row(self):
        r = self.verify(stmt_at("20261211;015907", rows=row("NVDA")),
                        stmt_at("20261211;015907", rows=row("RBRK") + row("NVDA", detail="LOT"), acct="U0000001"))
        self.assertFalse(r["verified"])
        self.assertIn("statement 2", r["reason"])

    def test_free_text_never_reaches_the_receipt(self):
        secret = "U7654321"
        for statements in ((stmt_at("20261211;015907", rows=row()),),
                           (stmt_at("20261211;015907"),),                       # no section: fail path
                           (stmt_at("20261211;015907", rows=row(symbol=f"{secret}!")),)):
            r = self.verify(*statements, query_name=f"book {secret}")
            self.assertNotIn(secret, json.dumps(r))
        root = ET.fromstring('<FlexQueryResponse queryName="x" type="AF"><FlexStatements>'
                             f'<FlexStatement accountId="{secret}" fromDate="20261210" toDate="20261210" '
                             f'period="custom {secret}" whenGenerated="20261211;015907"><OpenPositions/></FlexStatement>'
                             '</FlexStatements></FlexQueryResponse>')
        r = ibkr_bridge.flex_verification(root, now=NOW)
        self.assertTrue(r["verified"], r["reason"])
        self.assertIsNone(r["period"])
        self.assertNotIn(secret, json.dumps(r))


class FlexRound4Tests(unittest.TestCase):
    """Codex round 4: contract IDs decide coverage, metadata comes from fixed lists, the
    report's own account identifiers never reach the receipt, every row is dated."""

    def verify_xml(self, xml):
        return ibkr_bridge.flex_verification(ET.fromstring(xml), now=NOW)

    def wrap(self, *statements, qtype="AF"):
        return (f'<FlexQueryResponse queryName="q" type="{qtype}"><FlexStatements>'
                f'{"".join(statements)}</FlexStatements></FlexQueryResponse>')

    def test_lot_row_of_another_contract_is_not_covered(self):
        rows = row_attrs(conid="111", symbol="XYZ") + row_attrs(conid="222", symbol="XYZ", levelOfDetail="LOT")
        r = self.verify_xml(self.wrap(stmt_at("20261211;015907", rows=rows)))
        self.assertFalse(r["verified"])
        self.assertIn("no Summary row", r["reason"])

    def test_symbol_fallback_only_when_a_conid_is_missing(self):
        rows = row_attrs(conid="111", symbol="XYZ") + row_attrs(symbol="XYZ", levelOfDetail="LOT")
        r = self.verify_xml(self.wrap(stmt_at("20261211;015907", rows=rows)))
        self.assertTrue(r["verified"], r["reason"])

    def test_lot_row_dated_after_the_statement_fails(self):
        rows = row() + row(detail="LOT", report_date="20261220")
        r = self.verify_xml(self.wrap(stmt_at("20261211;015907", rows=rows)))
        self.assertFalse(r["verified"])
        self.assertIn("outside the statement window", r["reason"])

    def test_bare_account_id_in_any_copied_field_never_reaches_the_receipt(self):
        secret = "U7654321"
        cases = {
            "query type": self.wrap(stmt_at("20261211;015907", rows=row()), qtype=secret),
            "period": self.wrap(stmt_at("20261211;015907", rows=row()).replace(
                'period="LastBusinessDay"', f'period="{secret}"')),
            "section": self.wrap(stmt_at("20261211;015907", rows=row()).replace(
                "</FlexStatement>", f"<{secret}/></FlexStatement>")),
            "symbol": self.wrap(stmt_at("20261211;015907", rows=row(symbol=secret))),
        }
        for name, xml in cases.items():
            with self.subTest(field=name):
                r = self.verify_xml(xml)
                self.assertNotIn(secret, json.dumps(r))
                self.assertTrue(r["account_ids_omitted"])
        self.assertFalse(self.verify_xml(cases["symbol"])["verified"])
        self.assertTrue(self.verify_xml(cases["section"])["verified"])

    def test_alias_colliding_with_ordinary_receipt_content_still_verifies(self):
        # Codex round 5 #1: an alias equal to a currency, a JSON key, a word of the reason,
        # a quantity or a held symbol must not withhold a valid report.
        for alias in ("USD", "positions", "Flex", "40", "RBRK", "JIEMAIN"):
            with self.subTest(alias=alias):
                stmt = stmt_at("20261211;015907", rows=row_attrs(acctAlias=alias)).replace(
                    'accountId="U0000000" fromDate', f'accountId="U0000000" acctAlias="{alias}" fromDate')
                r = self.verify_xml(self.wrap(stmt))
                self.assertTrue(r["verified"], r["reason"])
                self.assertNotIn("U0000000", json.dumps(r))

    def test_account_id_in_category_or_currency_fails(self):
        for attrs in ({"assetCategory": "U7654321"}, {"currency": "U7654321"}):
            with self.subTest(attrs=attrs):
                r = self.verify_xml(self.wrap(stmt_at("20261211;015907", rows=row_attrs(**attrs))))
                self.assertFalse(r["verified"])
                self.assertNotIn("U7654321", json.dumps(r))

    def test_unshaped_account_id_equal_to_a_symbol_fails(self):
        stmt = stmt_at("20261211;015907", rows=row_attrs(symbol="ACCT", accountId="ACCT"), acct="ACCT")
        r = self.verify_xml(self.wrap(stmt))
        self.assertFalse(r["verified"])
        self.assertIn("account ID", r["reason"])

    def test_unlisted_metadata_is_withheld(self):
        xml = self.wrap(stmt_at("20261211;015907", rows=row()).replace(
            'period="LastBusinessDay"', 'period="Custom"'), qtype="Weird")
        r = self.verify_xml(xml)
        self.assertTrue(r["verified"], r["reason"])
        self.assertIsNone(r["period"])
        self.assertIsNone(r["query_type"])
        self.assertEqual(r["sections"], ["OpenPositions"])


class FlexPrivacyTests(unittest.TestCase):
    """Codex round 2: no query ID and no raw SDK text in logs or receipts."""

    def setUp(self):
        self.cfg = ibkr_bridge.IBKRConfig(
            host="127.0.0.1", port=7496, client_id=10, fill_lookback_days=1,
            flex_token="secret-token", flex_query_id="987654")

    def download_error(self, message):
        fake = mock.Mock(side_effect=RuntimeError(message))
        with mock.patch.dict("sys.modules", {"ib_async": SimpleNamespace(FlexReport=fake)}), \
             self.assertLogs("ibkr_bridge", level="INFO") as logs, \
             self.assertRaises(ibkr_bridge.FlexUnavailable) as cm:
            ibkr_bridge._download_flex(self.cfg)
        return str(cm.exception), "\n".join(logs.output)

    def test_known_ibkr_code_keeps_only_the_fixed_wording(self):
        reason, logs = self.download_error("Error 1019 for account U7777777: in progress")
        self.assertIn("IBKR error 1019", reason)
        for secret in ("U7777777", "987654", "secret-token"):
            self.assertNotIn(secret, reason + logs)

    def test_unknown_error_keeps_only_the_class_name(self):
        reason, logs = self.download_error("GET https://x/?t=secret-token&q=987654 acct U7777777")
        self.assertIn("RuntimeError", reason)
        for secret in ("U7777777", "987654", "secret-token", "https://"):
            self.assertNotIn(secret, reason + logs)

    def test_flex_verify_writes_no_home_folder_log(self):
        with mock.patch.object(ibkr_bridge, "setup_logging") as setup, \
             mock.patch.object(ibkr_bridge, "_load_config_with_ibkr",
                               return_value=(SimpleNamespace(), self.cfg)), \
             mock.patch.object(ibkr_bridge, "_download_flex",
                               side_effect=ibkr_bridge.FlexUnavailable("x")), \
             tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                ibkr_bridge.main(["--flex-verify", "--receipt", str(Path(tmp) / "b.json")])
        setup.assert_called_once_with(file_log=False)


class FlexRoutingTests(unittest.TestCase):
    """The socket probe used to run first and exit 2 before --flex was reached."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = SimpleNamespace()
        self.ibkr_cfg = ibkr_bridge.IBKRConfig(
            host="127.0.0.1", port=7496, client_id=10, fill_lookback_days=1,
            flex_token="secret-token", flex_query_id="123")
        patches = [
            mock.patch.object(ibkr_bridge, "setup_logging"),
            mock.patch.object(ibkr_bridge, "_load_config_with_ibkr",
                              return_value=(self.cfg, self.ibkr_cfg)),
            mock.patch.object(ibkr_bridge, "diagnose_ibkr_endpoint",
                              return_value={"ok": False, "detail": "TWS not running",
                                            "action": "start TWS"}),
        ]
        self.mocks = [p.start() for p in patches]
        self.addCleanup(mock.patch.stopall)
        self.probe = self.mocks[2]

    def path(self, name):
        return str(Path(self.tmp.name) / name)

    def test_flex_dry_run_reaches_flex_without_tws(self):
        report = SimpleNamespace(root=flex_xml(), topics=lambda: ["Trade"],
                                 extract=lambda *a, **k: [])
        with mock.patch.object(ibkr_bridge, "_download_flex", return_value=report):
            ibkr_bridge.main(["--flex", "--out", self.path("fills.json"),
                              "--receipt", self.path("receipt.json")])
        self.probe.assert_not_called()
        self.assertTrue(Path(self.path("fills.json")).exists())
        self.assertIn("verified", json.loads(Path(self.path("receipt.json")).read_text()))

    def test_flex_verify_exits_0_when_verified_without_tws(self):
        report = SimpleNamespace(root=flex_xml())
        real = ibkr_bridge.flex_verification
        with mock.patch.object(ibkr_bridge, "_download_flex", return_value=report), \
             mock.patch.object(ibkr_bridge, "flex_verification",
                               side_effect=lambda root: real(root, now=NOW)):
            with self.assertRaises(SystemExit) as cm:
                ibkr_bridge.main(["--flex-verify", "--receipt", self.path("book.json")])
        self.assertEqual(cm.exception.code, 0)
        self.probe.assert_not_called()
        self.assertTrue(json.loads(Path(self.path("book.json")).read_text())["verified"])

    def test_flex_verify_exits_3_and_names_download_failure(self):
        err = ibkr_bridge.FlexUnavailable("Flex download failed (FlexError: 1019: try again)")
        with mock.patch.object(ibkr_bridge, "_download_flex", side_effect=err):
            with self.assertRaises(SystemExit) as cm:
                ibkr_bridge.main(["--flex-verify", "--receipt", self.path("book.json")])
        self.assertEqual(cm.exception.code, 3)
        rec = json.loads(Path(self.path("book.json")).read_text())
        self.assertFalse(rec["verified"])
        self.assertIn("1019", rec["reason"])

    def test_flex_post_without_tws_downloads_then_refuses_to_post(self):
        trade = SimpleNamespace(symbol="RBRK", buySell="BUY", quantity=10, tradePrice=70.0,
                                ibCommission=-1.0, ibExecID="x1", currency="USD",
                                dateTime="20261210;101500")
        report = SimpleNamespace(root=flex_xml(), topics=lambda: ["Trade"],
                                 extract=lambda *a, **k: [trade])
        with mock.patch.object(ibkr_bridge, "_download_flex", return_value=report):
            with self.assertRaises(SystemExit) as cm:
                ibkr_bridge.main(["--flex", "--post", "--receipt", self.path("r.json")])
        self.assertEqual(cm.exception.code, 2)          # no positions snapshot -> no POST
        self.assertTrue(Path(self.path("r.json")).exists())  # but the receipt was written

    def test_socket_modes_still_probe(self):
        with self.assertRaises(SystemExit) as cm:
            ibkr_bridge.main([])
        self.assertEqual(cm.exception.code, 2)
        self.probe.assert_called_once()

    def test_download_failure_never_leaks_the_token(self):
        class Boom(Exception):
            pass
        fake = mock.Mock(side_effect=Boom("bad url ?t=secret-token&q=123"))
        with mock.patch.dict("sys.modules", {"ib_async": SimpleNamespace(FlexReport=fake)}):
            with self.assertRaises(ibkr_bridge.FlexUnavailable) as cm:
                ibkr_bridge._download_flex(self.ibkr_cfg)
        self.assertNotIn("secret-token", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
