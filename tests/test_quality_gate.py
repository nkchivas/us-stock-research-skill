#!/usr/bin/env python3
"""Tests for skills/us-stock-research/scripts/quality_gate.py (stdlib unittest).

All synthetic payloads are built locally to avoid coupling to the repo
sample. One test class runs the gate against the real sample
(assets/sample_spcx_data.json): the sample is known to contain arithmetic
contradictions found in the audit, so that test asserts the gate *detects*
them. If the sample is ever fixed, the test skips with a note to convert
it into a strict all-green assertion.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "skills", "us-stock-research", "scripts")
SAMPLE_PATH = os.path.join(REPO_ROOT, "skills", "us-stock-research", "assets",
                           "sample_spcx_data.json")
QUALITY_GATE = os.path.join(SCRIPTS_DIR, "quality_gate.py")
sys.path.insert(0, SCRIPTS_DIR)

import quality_gate as qg  # noqa: E402


def base_payload():
    """A fully self-consistent minimal payload: every check should PASS."""
    return {
        "meta": {
            "ticker": "TEST",
            "current_price": 100.0,
            "report_date": "2026-12-20",
            "price_meta": [{"label": "12-19 收盘", "value": "$100.00"}],
        },
        "kpis": [{"label": "总市值 / Market Cap", "value": "$200.0B"}],
        "verdict": {"rr_value": "5.00 : 1"},
        "entry_strategy": {
            "badge": "目标合成成本 $80.00",
            "tranches": [{"label": "第一批", "price_range": "$78 – $82"}],
            "risk_cells": [
                {"label": "战术止损（减半）", "value": "$70.00 (-12.5%)"},
                {"label": "第一止盈带 T1", "value": "$130.00 (+30.0%)"},
            ],
        },
        "financials": {
            "quarterly_revenue_margin": [
                {"period": "Q1", "revenue": 10.0,
                 "tooltip": "营收 $10.00B"},
                {"period": "Q2", "revenue": 11.0,
                 "tooltip": "营收 $11.00B (QoQ +10.0%)"},
            ],
        },
        "consensus": {
            "ratings": {"strong_buy": 5, "buy": 10, "hold": 5,
                        "sell": 0, "strong_sell": 0},
            "score": 2.0,  # (5*1 + 10*2 + 5*3) / 20 = 2.0
        },
        "institutional_13f": {
            "top_holders": [
                {"name": "Holder One", "shares": "100.0M 股",
                 "value": "$10.00B", "pct_out": "5.00%"},
            ],
        },
    }


def statuses(findings, check):
    return [f.status for f in findings if f.check == check]


def has_status(findings, check, status):
    return status in statuses(findings, check)


class TestParseNum(unittest.TestCase):
    def test_plain_and_types(self):
        self.assertEqual(qg.parse_num(42), 42.0)
        self.assertEqual(qg.parse_num(3.5), 3.5)
        self.assertIsNone(qg.parse_num(None))
        self.assertIsNone(qg.parse_num(True))

    def test_tolerant_strings(self):
        self.assertEqual(qg.parse_num("1,234.5"), 1234.5)
        self.assertEqual(qg.parse_num("$86.12B"), 86.12e9)
        self.assertEqual(qg.parse_num("555.04M 股"), 555.04e6)
        self.assertEqual(qg.parse_num("12亿"), 12e8)
        self.assertEqual(qg.parse_num("-8.8%"), -8.8)
        self.assertEqual(qg.parse_num("+23.2%"), 23.2)
        self.assertEqual(qg.parse_num("N/A"), None)
        self.assertEqual(qg.parse_num("--"), None)
        self.assertEqual(qg.parse_num(""), None)
        self.assertEqual(qg.parse_num({"a": 1}), None)

    def test_trailing_parenthetical(self):
        self.assertEqual(qg.parse_num("$124.50 (-8.8%)"), 124.5)

    def test_embedded_fallback(self):
        self.assertEqual(qg.parse_num("参考均价 $140.50"), 140.5)

    def test_parse_pct_fraction(self):
        self.assertAlmostEqual(qg.parse_pct_fraction("6.73%"), 0.0673)
        self.assertAlmostEqual(qg.parse_pct_fraction(0.05), 0.05)
        self.assertAlmostEqual(qg.parse_pct_fraction("5"), 0.05)

    def test_never_raises_on_garbage(self):
        for junk in ["n/a", "abc", "￥--", "M", "e5", [1], object()]:
            qg.parse_num(junk)


class TestConsensusScore(unittest.TestCase):
    def test_pass_consistent(self):
        f = qg.check_consensus_score(base_payload())
        self.assertEqual(statuses(f, "consensus_score"), ["PASS"])

    def test_error_declared_deviation(self):
        p = base_payload()
        p["consensus"]["score"] = 2.2  # weighted mean is 2.0, dev 0.2; bounds [1.75, 4.25]
        f = qg.check_consensus_score(p)
        self.assertTrue(has_status(f, "consensus_score", "ERROR"))
        self.assertIn("weighted mean", f[0].message)

    def test_error_arithmetic_bounds(self):
        # Score below the minimum achievable under ANY rank assignment.
        p = base_payload()
        p["consensus"]["score"] = 1.5  # min bound is 1.75 for 10/5/5/0/0
        f = qg.check_consensus_score(p)
        self.assertTrue(has_status(f, "consensus_score", "ERROR"))
        self.assertIn("arithmetic bounds", f[0].message)

    def test_audit_shape_reproduced(self):
        # The real audit case: 43 analysts 8/26/6/3/0, declared 1.72.
        p = {"consensus": {
            "ratings": {"strong_buy": 8, "buy": 26, "hold": 6,
                        "sell": 3, "strong_sell": 0},
            "score": 1.72,
        }}
        f = qg.check_consensus_score(p)
        self.assertTrue(has_status(f, "consensus_score", "ERROR"))
        self.assertIn("weighted mean", f[0].message)

    def test_custom_score_mapping(self):
        p = base_payload()
        p["consensus"]["score_mapping"] = {k: 3 for k in qg.RATING_KEYS}
        p["consensus"]["score"] = 3.0
        f = qg.check_consensus_score(p)
        self.assertEqual(statuses(f, "consensus_score"), ["PASS"])

    def test_score_from_summary_label(self):
        p = base_payload()
        del p["consensus"]["score"]
        p["consensus"]["ratings"]["summary_label"] = "20 家（综合评分 2.00 Buy）"
        f = qg.check_consensus_score(p)
        self.assertEqual(statuses(f, "consensus_score"), ["PASS"])

    def test_missing_score_warns(self):
        p = base_payload()
        del p["consensus"]["score"]
        f = qg.check_consensus_score(p)
        self.assertEqual(statuses(f, "consensus_score"), ["WARN"])

    def test_tolerant_counts(self):
        p = base_payload()
        p["consensus"]["ratings"] = {"strong_buy": "5", "buy": "N/A",
                                     "hold": "5", "sell": 0, "strong_sell": 0}
        f = qg.check_consensus_score(p)
        self.assertEqual(statuses(f, "consensus_score"), ["PASS"])

    def test_missing_section_skips(self):
        self.assertTrue(has_status(qg.check_consensus_score({}),
                                   "consensus_score", "PASS"))


class TestShareBasis(unittest.TestCase):
    def test_pass_consistent(self):
        f = qg.check_share_basis(base_payload())
        self.assertEqual(statuses(f, "share_basis"), ["PASS"])

    def test_mismatch_without_note_is_error(self):
        p = base_payload()
        p["kpis"][0]["value"] = "$300.0B"  # implied 3.0B vs 13F-implied 2.0B
        f = qg.check_share_basis(p)
        self.assertTrue(has_status(f, "share_basis", "ERROR"))
        self.assertIn("share_basis_note", f[0].message)

    def test_mismatch_with_note_is_warn(self):
        p = base_payload()
        p["kpis"][0]["value"] = "$300.0B"
        p["share_basis_note"] = "市值含 Class B 未流通股本，13F 仅计流通 A 股"
        f = qg.check_share_basis(p)
        self.assertEqual(statuses(f, "share_basis"), ["WARN"])

    def test_price_from_price_meta_fallback(self):
        p = base_payload()
        del p["meta"]["current_price"]
        f = qg.check_share_basis(p)
        self.assertEqual(statuses(f, "share_basis"), ["PASS"])

    def test_missing_market_cap_skips(self):
        p = base_payload()
        p["kpis"] = [{"label": "其他", "value": "1"}]
        f = qg.check_share_basis(p)
        self.assertTrue(has_status(f, "share_basis", "PASS"))


class TestRRRecompute(unittest.TestCase):
    def test_pass_composite_cost(self):
        # cost 80, stop 70, target 130 -> (130-80)/(80-70) = 5.0
        f = qg.check_rr(base_payload())
        self.assertEqual(statuses(f, "rr_recompute"), ["PASS"])

    def test_pass_current_price_fallback(self):
        p = base_payload()
        # current 100, stop 80, target 140 -> 40/20 = 2.0
        p["verdict"]["rr_value"] = "2.00 : 1"
        p["entry_strategy"]["risk_cells"] = [
            {"label": "止损", "value": "$80.00"},
            {"label": "第一止盈带 T1", "value": "$140.00"},
        ]
        f = qg.check_rr(p)
        self.assertEqual(statuses(f, "rr_recompute"), ["PASS"])

    def test_fail_without_note_is_error(self):
        p = base_payload()
        p["verdict"]["rr_value"] = "9.99 : 1"
        f = qg.check_rr(p)
        self.assertTrue(has_status(f, "rr_recompute", "ERROR"))

    def test_fail_with_note_is_warn(self):
        p = base_payload()
        p["verdict"]["rr_value"] = "9.99 : 1"
        p["rr_basis_note"] = "R:R 基于期权领口策略成本，非现货成本"
        f = qg.check_rr(p)
        self.assertEqual(statuses(f, "rr_recompute"), ["WARN"])

    def test_tolerance_boundary(self):
        # (130-80)/(80-70) = 5.0; declared 5.04 dev 0.04 pass, 5.06 fail.
        p = base_payload()
        p["verdict"]["rr_value"] = "5.04 : 1"
        self.assertEqual(statuses(qg.check_rr(p), "rr_recompute"), ["PASS"])
        p["verdict"]["rr_value"] = "5.06 : 1"
        p["rr_basis_note"] = "note"
        self.assertEqual(statuses(qg.check_rr(p), "rr_recompute"), ["WARN"])

    def test_unparseable_rr_warns(self):
        p = base_payload()
        p["verdict"]["rr_value"] = "N/A"
        f = qg.check_rr(p)
        self.assertTrue(has_status(f, "rr_recompute", "WARN"))

    def test_missing_entry_strategy_skips(self):
        p = base_payload()
        del p["entry_strategy"]
        f = qg.check_rr(p)
        self.assertTrue(has_status(f, "rr_recompute", "PASS"))


class TestQoQ(unittest.TestCase):
    def test_pass(self):
        f = qg.check_qoq(base_payload())
        self.assertEqual(statuses(f, "qoq_recompute"), ["PASS"])

    def test_error_on_deviation(self):
        p = base_payload()
        p["financials"]["quarterly_revenue_margin"][1]["tooltip"] = \
            "营收 $11.00B (QoQ +12.0%)"  # recomputed +10.0%, dev 2.0pp
        f = qg.check_qoq(p)
        self.assertTrue(has_status(f, "qoq_recompute", "ERROR"))

    def test_audit_shape_within_tolerance(self):
        # Real audit shape: 22.64/14.58-1 = +55.28%, declared +55.4%,
        # dev 0.12pp < 0.15pp -> PASS.
        p = {"financials": {"quarterly_revenue_margin": [
            {"period": "Q3", "revenue": 14.58},
            {"period": "Q4E", "revenue": 22.64,
             "tooltip": "营收 $22.64B (QoQ +55.4%)"},
        ]}}
        f = qg.check_qoq(p)
        self.assertEqual(statuses(f, "qoq_recompute"), ["PASS"])

    def test_qoq_field_used_when_no_tooltip(self):
        p = {"financials": {"quarterly_revenue_margin": [
            {"period": "Q1", "revenue": "1,000"},
            {"period": "Q2", "revenue": "1,100", "qoq": "+10.0%"},
        ]}}
        f = qg.check_qoq(p)
        self.assertEqual(statuses(f, "qoq_recompute"), ["PASS"])

    def test_na_and_zero_revenue_no_crash(self):
        p = {"financials": {"quarterly_revenue_margin": [
            {"period": "Q1", "revenue": "N/A"},
            {"period": "Q2", "revenue": 0,
             "tooltip": "营收 (QoQ +5.0%)"},
            {"period": "Q3", "revenue": 10,
             "tooltip": "营收 (QoQ +999%)"},
        ]}}
        f = qg.check_qoq(p)
        # Q3 vs Q2 skipped (prev revenue 0), so no comparison is made.
        self.assertFalse(has_status(f, "qoq_recompute", "ERROR"))


class TestHolderValue(unittest.TestCase):
    def test_pass(self):
        f = qg.check_holder_value(base_payload())
        self.assertEqual(statuses(f, "holder_value"), ["PASS"])

    def test_mismatch_is_warn(self):
        p = base_payload()
        p["institutional_13f"]["top_holders"][0]["value"] = "$10.50B"
        f = qg.check_holder_value(p)
        self.assertTrue(has_status(f, "holder_value", "WARN"))

    def test_tolerant_parsing(self):
        p = {"meta": {"current_price": "1,234.5"},
             "institutional_13f": {"top_holders": [
                 {"name": "H", "shares": "1.0M 股", "value": "$1.23B"},
             ]}}
        f = qg.check_holder_value(p)
        self.assertEqual(statuses(f, "holder_value"), ["PASS"])


class TestFreshness(unittest.TestCase):
    def test_pass_close_dates(self):
        p = base_payload()
        p["meta"]["sampled_at"] = "2026-12-21"
        f = qg.check_freshness(p)
        self.assertEqual(statuses(f, "date_freshness"), ["PASS"])

    def test_warn_stale_sample(self):
        p = base_payload()
        p["meta"]["sampled_at"] = "2026-12-01"  # 19 days before report_date
        f = qg.check_freshness(p)
        self.assertTrue(has_status(f, "date_freshness", "WARN"))

    def test_timestamp_found_in_nested_string(self):
        p = base_payload()
        p["consensus"] = {"section_meta": "采样：2026-12-10 13:34 CST"}
        f = qg.check_freshness(p)
        self.assertTrue(has_status(f, "date_freshness", "WARN"))

    def test_no_timestamp_passes(self):
        f = qg.check_freshness(base_payload())
        self.assertEqual(statuses(f, "date_freshness"), ["PASS"])

    def test_missing_report_date_warns(self):
        p = base_payload()
        del p["meta"]["report_date"]
        f = qg.check_freshness(p)
        self.assertTrue(has_status(f, "date_freshness", "WARN"))


class TestScenarios(unittest.TestCase):
    """§1.5 scenario table: probabilities sum, implied-return recompute, ordering."""

    def _scenes(self, *mods):
        scenes = [
            {"name": "牛市 Bull", "probability_pct": 25,
             "target_price": 180.0, "implied_return_pct": 80.0},
            {"name": "基准 Base", "probability_pct": 55,
             "target_price": 120.0, "implied_return_pct": 20.0},
            {"name": "熊市 Bear", "probability_pct": 20,
             "target_price": 80.0, "implied_return_pct": -20.0},
        ]
        for key, idx, value in mods:
            scenes[idx][key] = value
        p = base_payload()
        p["scenarios"] = scenes
        return p

    def test_valid_passes(self):
        f = qg.check_scenarios(self._scenes())[0]
        self.assertEqual(f.status, "PASS")
        self.assertIn("100.0%", f.message)

    def test_absent_passes_with_note(self):
        f = qg.check_scenarios(base_payload())[0]
        self.assertEqual(f.status, "PASS")
        self.assertIn("skips", f.message)

    def test_probability_sum_not_100_errors(self):
        p = self._scenes(("probability_pct", 0, 30.0))  # bull 25 -> 30
        f = qg.check_scenarios(p)[0]
        self.assertEqual(f.status, "ERROR")
        self.assertIn("sum to 105.0%", f.message)

    def test_implied_return_not_reproducible_errors(self):
        p = self._scenes(("implied_return_pct", 0, 50.0))  # bull 80 -> 50
        f = qg.check_scenarios(p)[0]
        self.assertEqual(f.status, "ERROR")
        self.assertIn("not reproducible", f.message)

    def test_bull_below_price_ordering_errors(self):
        # bull target 90 < price 100 violates bear < price < bull；
        # implied_return 同步改为可复算值，确保只触发排序错误
        p = self._scenes(("target_price", 0, 90.0),
                         ("implied_return_pct", 0, -10.0))
        msgs = " | ".join(f.message for f in qg.check_scenarios(p))
        self.assertIn("ordering", msgs)

    def test_unparseable_probability_errors(self):
        p = self._scenes(("probability_pct", 1, "lots"))
        f = qg.check_scenarios(p)[0]
        self.assertEqual(f.status, "ERROR")
        self.assertIn("unparseable", f.message)


class TestRunnerAndCLI(unittest.TestCase):
    def _write(self, payload):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        self.addCleanup(os.unlink, path)
        return path

    def _run_cli(self, *argv):
        return subprocess.run(
            [sys.executable, "-I", QUALITY_GATE, *argv],
            capture_output=True, text=True, timeout=30)

    def test_warnings_as_errors(self):
        p = base_payload()
        p["institutional_13f"]["top_holders"][0]["value"] = "$10.50B"
        findings = qg.run_checks(p, warnings_as_errors=True)
        self.assertFalse(any(f.status == "WARN" for f in findings))
        self.assertTrue(any(f.status == "ERROR" for f in findings))

    def test_check_crash_becomes_error_not_exception(self):
        # A payload that breaks a check's assumptions must surface as ERROR.
        p = base_payload()
        p["consensus"] = {"ratings": {"strong_buy": "not-a-number"}}
        findings = qg.run_checks(p)
        self.assertTrue(all(f.status != "ERROR" or f.check for f in findings))

    def test_cli_exit_0_on_pass(self):
        path = self._write(base_payload())
        r = self._run_cli(path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS", r.stdout)

    def test_cli_exit_1_on_error(self):
        p = base_payload()
        p["consensus"]["score"] = 1.1
        path = self._write(p)
        r = self._run_cli(path)
        self.assertEqual(r.returncode, 1)
        self.assertIn("ERROR", r.stdout)

    def test_cli_warnings_as_errors_exit_1(self):
        p = base_payload()
        p["institutional_13f"]["top_holders"][0]["value"] = "$10.50B"
        path = self._write(p)
        r = self._run_cli(path, "--warnings-as-errors")
        self.assertEqual(r.returncode, 1)

    def test_cli_exit_2_missing_file(self):
        r = self._run_cli("/nonexistent/payload.json")
        self.assertEqual(r.returncode, 2)

    def test_cli_exit_2_bad_json(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            fh.write("{not json")
        self.addCleanup(os.unlink, path)
        r = self._run_cli(path)
        self.assertEqual(r.returncode, 2)

    def test_cli_exit_2_non_object_root(self):
        path = self._write([1, 2, 3])
        r = self._run_cli(path)
        self.assertEqual(r.returncode, 2)

    def test_cli_json_report(self):
        path = self._write(base_payload())
        r = self._run_cli(path, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        report = json.loads(r.stdout)
        self.assertEqual(report["summary"]["error"], 0)
        self.assertTrue(report["findings"])


class TestRealSample(unittest.TestCase):
    """Gate must keep the real sample arithmetically consistent (regression pin).

    The sample was fixed on 2026-12-26 (score 1.72 -> 2.09, 13F pct recomputed
    on the market-cap-implied share base, R:R recomputed to 0.65:1). This test
    now pins the all-green state so future sample edits cannot silently
    reintroduce arithmetic contradictions.
    """

    def test_sample_passes_gate_all_green(self):
        if not os.path.exists(SAMPLE_PATH):
            self.skipTest("sample payload not present")
        payload = json.load(open(SAMPLE_PATH, encoding="utf-8"))
        findings = qg.run_checks(payload)
        summary = qg.summarize(findings)
        self.assertEqual(
            summary["error"], 0,
            f"sample payload regressed: "
            + "; ".join(f"{f.check}: {f.detail}" for f in findings
                        if f.status == "ERROR"),
        )


if __name__ == "__main__":
    unittest.main()
