"""reconcile_financials.py 单元测试 — 全部使用合成 bundle，不发任何网络请求。"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills", "us-stock-research", "scripts"))

import reconcile_financials as rf  # noqa: E402

E1 = "2025-09-27"
E2 = "2025-06-28"


def sec_entry(end: str, val: float, filed: str = "2025-11-01", form: str = "10-Q") -> dict:
    return {"end": end, "val": val, "fy": 2025, "fp": "Q3", "filed": filed, "form": form, "accn": "acc-1"}


def make_sec_bundle(scale_mismatch: bool = False) -> dict:
    """SEC bundle：美元口径。scale_mismatch=True 时制造 ERROR/WARN 场景。"""
    if scale_mismatch:
        # 净利偏差 3%（WARN）；总资产偏差 50%（ERROR，即使缩放到百万口径也对不上）
        ni_e1, assets_e1 = 24.25e9, 150e9
    else:
        ni_e1, assets_e1 = 25e9, 350e9
    return {
        "ok": True,
        "ticker": "TEST",
        "cik": "0000123456",
        "sampled_at_utc": "2026-12-26T10:00:00Z",
        "facts": {
            "revenue_q": [sec_entry(E1, 100e9), sec_entry(E2, 95e9, filed="2025-08-01")],
            "net_income_q": [sec_entry(E1, ni_e1), sec_entry(E2, 24e9, filed="2025-08-01")],
            "assets_q": [sec_entry(E1, assets_e1), sec_entry(E2, 340e9, filed="2025-08-01")],
            "liabilities_q": [sec_entry(E1, 200e9), sec_entry(E2, 195e9, filed="2025-08-01")],
            "stockholders_equity_q": [sec_entry(E1, 150e9), sec_entry(E2, 145e9, filed="2025-08-01")],
            "ocf_q": [sec_entry(E1, 30e9), sec_entry(E2, 28e9, filed="2025-08-01")],
            "capex_q": [sec_entry(E1, -5e9), sec_entry(E2, -4e9, filed="2025-08-01")],
            "revenue_a": [],
        },
    }


def make_bp_bundle(million_units: bool = True, missing_end: str | None = None) -> dict:
    """Backpack bundle。million_units=True 时数值为百万美元口径。

    净利润与总资产字段仅在 E1 提供（E2 行缺字段 -> 验证 SKIP）。
    """
    f = 1e-6 if million_units else 1.0  # 百万口径：值 = 美元 / 1e6
    rev1, rev2 = 100.5e9 * f, 95.2e9 * f
    rows_income = [
        {"date": E1, "fiscalYear": 2025, "period": "Q4", "revenue": rev1, "netIncome": 25e9 * f},
        {"date": E2, "fiscalYear": 2025, "period": "Q3", "revenue": rev2},  # 缺 netIncome -> SKIP
    ]
    if missing_end:
        rows_income = [r for r in rows_income if r["date"] != missing_end]
    rows_bs = [
        {"date": E1, "fiscalYear": 2025, "period": "Q4", "totalAssets": 350.5e9 * f,
         "totalLiabilities": 200.5e9 * f, "totalStockholdersEquity": 150.1e9 * f},
        {"date": E2, "fiscalYear": 2025, "period": "Q3", "totalAssets": 340e9 * f,
         "totalLiabilities": 195e9 * f, "totalStockholdersEquity": 145e9 * f},
    ]
    rows_cf = [
        {"date": E1, "fiscalYear": 2025, "period": "Q4", "operatingCashFlow": 30e9 * f,
         "capitalExpenditure": -5e9 * f},
        {"date": E2, "fiscalYear": 2025, "period": "Q3", "operatingCashFlow": 28e9 * f,
         "capitalExpenditure": -4e9 * f},
    ]
    return {
        "ticker": "TEST",
        "statement_period": "quarter",
        "sampled_at_utc": "2026-12-26T09:00:00Z",
        "source": "https://api.backpack.exchange",
        "data": {"income_quarter": rows_income, "balance_sheet": rows_bs, "cash_flow": rows_cf},
        "errors": {},
    }


def comparisons_by_metric_end(report: dict) -> dict:
    return {(c["metric"], c.get("end")): c for c in report["comparisons"]}


class DetectScaleTest(unittest.TestCase):
    def test_same_magnitude_returns_one(self):
        self.assertEqual(rf.detect_scale(1e9, 1.5e9), 1.0)
        self.assertEqual(rf.detect_scale(1e9, 8e8), 1.0)  # 数量级差 1 < 2
        self.assertEqual(rf.detect_scale(-25e9, -24.25e9), 1.0)

    def test_million_scale_detected(self):
        # SEC 美元 vs Backpack 百万美元（差 6 个数量级）-> 1e6
        self.assertEqual(rf.detect_scale(100e9, 100_500.0), 1e6)

    def test_thousand_scale_detected(self):
        self.assertEqual(rf.detect_scale(100e9, 100_500_000.0), 1e3)

    def test_bp_larger_scale_detected(self):
        # Backpack 为千美元级放大值：sec 1e9 vs bp 1e12（bp 单位为千分之一美元不现实，
        # 但验证算法能在 1e-3 命中）
        self.assertEqual(rf.detect_scale(1e9, 1e12), 1e-3)

    def test_zero_returns_one(self):
        self.assertEqual(rf.detect_scale(0.0, 123.0), 1.0)
        self.assertEqual(rf.detect_scale(1e9, 0.0), 1.0)


class ClassifyDiffTest(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(rf.classify_diff(0.0), "PASS")
        self.assertEqual(rf.classify_diff(2.0), "PASS")
        self.assertEqual(rf.classify_diff(2.0001), "WARN")
        self.assertEqual(rf.classify_diff(5.0), "WARN")
        self.assertEqual(rf.classify_diff(5.0001), "ERROR")
        self.assertEqual(rf.classify_diff(50.0), "ERROR")


class CompareBundlesTest(unittest.TestCase):
    def test_alignment_and_pass_with_magnitude_scaling(self):
        """百万美元口径 Backpack vs 美元 SEC：应自动 x1e6 折算并判 PASS。"""
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle(million_units=True))
        comps = comparisons_by_metric_end(report)
        rev = comps[("revenue", E1)]
        self.assertEqual(rev["status"], "PASS")
        self.assertEqual(rev["scale_factor"], 1e6)
        self.assertAlmostEqual(rev["bp_val_scaled"], 100.5e9)
        self.assertAlmostEqual(rev["diff_pct"], 0.5, places=3)
        # filed / form 透传
        self.assertEqual(rev["sec_filed"], "2025-11-01")
        self.assertEqual(rev["sec_form"], "10-Q")

    def test_same_units_no_scaling(self):
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle(million_units=False))
        comps = comparisons_by_metric_end(report)
        self.assertEqual(comps[("revenue", E1)]["scale_factor"], 1.0)
        self.assertEqual(comps[("revenue", E1)]["status"], "PASS")

    def test_warn_tier(self):
        sec = make_sec_bundle(scale_mismatch=True)
        bp = make_bp_bundle(million_units=True)
        report = rf.compare_bundles(sec, bp)
        comps = comparisons_by_metric_end(report)
        self.assertEqual(comps[("net_income", E1)]["status"], "WARN")
        # |24.25 - 25| / 24.25 = 3.0928%
        self.assertAlmostEqual(comps[("net_income", E1)]["diff_pct"], 3.0928, places=3)

    def test_error_tier(self):
        sec = make_sec_bundle(scale_mismatch=True)
        bp = make_bp_bundle(million_units=True)
        report = rf.compare_bundles(sec, bp)
        comps = comparisons_by_metric_end(report)
        self.assertEqual(comps[("total_assets", E1)]["status"], "ERROR")
        self.assertFalse(report["ok"])

    def test_skip_missing_bp_row(self):
        """Backpack 缺整个期别行 -> SKIP，不报错。"""
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle(missing_end=E2))
        comps = comparisons_by_metric_end(report)
        rev_e2 = comps[("revenue", E2)]
        self.assertEqual(rev_e2["status"], "SKIP")
        self.assertIn("无 2025-06-28 期别行", rev_e2["reason"])
        self.assertTrue(report["ok"])  # SKIP 不影响退出码

    def test_skip_missing_bp_field(self):
        """Backpack 行存在但缺可比字段 -> SKIP。"""
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle())
        comps = comparisons_by_metric_end(report)
        ni_e2 = comps[("net_income", E2)]
        self.assertEqual(ni_e2["status"], "SKIP")
        self.assertIn("缺少可比字段", ni_e2["reason"])

    def test_skip_missing_sec_series(self):
        sec = make_sec_bundle()
        for k in list(sec["facts"].keys()):
            if k.startswith("capex"):
                sec["facts"][k] = []
        report = rf.compare_bundles(sec, make_bp_bundle())
        capex_rows = [c for c in report["comparisons"] if c["metric"] == "capex"]
        self.assertEqual(len(capex_rows), 1)
        self.assertEqual(capex_rows[0]["status"], "SKIP")
        self.assertTrue(report["ok"])

    def test_negative_values_compared_by_magnitude(self):
        """CapEx 为负：按绝对值检测数量级、按符号值比较。"""
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle())
        comps = comparisons_by_metric_end(report)
        cx = comps[("capex", E1)]
        self.assertEqual(cx["status"], "PASS")
        self.assertEqual(cx["scale_factor"], 1e6)
        self.assertAlmostEqual(cx["bp_val_scaled"], -5e9)

    def test_annual_mode_uses_annual_series(self):
        sec = make_sec_bundle()
        sec["facts"]["revenue_a"] = [sec_entry("2025-09-27", 400e9, form="10-K")]
        sec["facts"]["revenue_q"] = []
        bp = make_bp_bundle(million_units=True)
        bp["statement_period"] = "annual"
        bp["data"]["income_quarter"] = [
            {"date": "2025-09-27", "fiscalYear": 2025, "period": "FY", "revenue": 400.4e6}
        ]
        report = rf.compare_bundles(sec, bp)
        self.assertEqual(report["period_kind"], "annual")
        comps = comparisons_by_metric_end(report)
        self.assertEqual(comps[("revenue", "2025-09-27")]["status"], "PASS")
        self.assertAlmostEqual(comps[("revenue", "2025-09-27")]["diff_pct"], 0.1, places=3)

    def test_summary_counts(self):
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle())
        s = report["summary"]
        self.assertEqual(s["ERROR"], 0)
        # E1: 7 指标 PASS；E2: 6 指标 PASS + net_income 缺字段 SKIP
        self.assertEqual(s["SKIP"], 1)
        self.assertEqual(s["PASS"], 13)
        self.assertEqual(len(report["comparisons"]), 14)


class MainCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

    def _write(self, name: str, payload: dict) -> str:
        path = os.path.join(self.tmpdir.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return path

    def test_exit_code_zero_when_no_error(self):
        sec_p = self._write("sec.json", make_sec_bundle())
        bp_p = self._write("bp.json", make_bp_bundle())
        out_p = os.path.join(self.tmpdir.name, "report.json")
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            rc = rf.main(["--sec", sec_p, "--backpack", bp_p, "--json", out_p])
        self.assertEqual(rc, 0)
        with open(out_p, "r", encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertTrue(report["ok"])
        self.assertIn("PASS", buf.getvalue())

    def test_exit_code_one_when_error(self):
        sec_p = self._write("sec.json", make_sec_bundle(scale_mismatch=True))
        bp_p = self._write("bp.json", make_bp_bundle())
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            rc = rf.main(["--sec", sec_p, "--backpack", bp_p])
        self.assertEqual(rc, 1)
        self.assertIn("ERROR", buf.getvalue())

    def test_render_table_skip_line(self):
        report = rf.compare_bundles(make_sec_bundle(), make_bp_bundle())
        table = rf.render_table(report)
        self.assertIn("SKIP", table)
        self.assertIn("net_income", table)


if __name__ == "__main__":
    unittest.main()
