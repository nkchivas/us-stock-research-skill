"""fetch_sec_facts.py 单元测试 — 全部使用合成 fixture 打桩网络层，绝不发真实网络请求。"""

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

import fetch_sec_facts as fsf  # noqa: E402

TEST_TICKER = "TEST"
TEST_CIK10 = "0000123456"


def flow_entry(
    start: str,
    end: str,
    val: float,
    fy: int,
    fp: str,
    filed: str,
    form: str = "10-Q",
    accn: str = "acc-1",
) -> dict:
    return {
        "start": start,
        "end": end,
        "val": val,
        "fy": fy,
        "fp": fp,
        "filed": filed,
        "form": form,
        "accn": accn,
    }


def instant_entry(end: str, val: float, fy: int, fp: str, filed: str, form: str = "10-Q", accn: str = "acc-1") -> dict:
    return {"end": end, "val": val, "fy": fy, "fp": fp, "filed": filed, "form": form, "accn": accn}


def make_companyfacts(revenue_tag: str = "RevenueFromContractWithCustomerExcludingAssessedTax") -> dict:
    """合成 companyfacts：3 个财年季度 + 年度 + 存量 + 噪音条目。"""
    rev_q = [
        # FY2024（含 10-K 披露的 Q4 三个月值）
        flow_entry("2024-01-01", "2024-03-30", 10e9, 2024, "Q1", "2024-05-02"),
        flow_entry("2024-03-31", "2024-06-29", 11e9, 2024, "Q2", "2024-08-01"),
        flow_entry("2024-06-30", "2024-09-28", 12e9, 2024, "Q3", "2024-11-01"),
        flow_entry("2024-07-01", "2024-09-28", 13e9, 2024, "Q4", "2024-11-01", form="10-K", accn="acc-k4"),
        # FY2025
        flow_entry("2025-01-01", "2025-03-29", 14e9, 2025, "Q1", "2025-05-02", accn="acc-a1"),
        flow_entry("2025-03-30", "2025-06-28", 15e9, 2025, "Q2", "2025-08-01"),
        flow_entry("2025-06-29", "2025-09-27", 16e9, 2025, "Q3", "2025-11-01"),
        flow_entry("2025-07-01", "2025-09-27", 17e9, 2025, "Q4", "2025-11-01", form="10-K", accn="acc-k5"),
        # FY2023 Q4：用于验证只取最近 8 个季度
        flow_entry("2023-07-01", "2023-09-30", 9e9, 2023, "Q4", "2023-11-03", form="10-K", accn="acc-k3"),
        # 噪音 1：YTD 累计值（时长 180 天），不得进入季度序列
        flow_entry("2025-01-01", "2025-06-28", 29e9, 2025, "Q2", "2025-08-01", accn="acc-ytd"),
        # 噪音 2：非定期报表 form，必须排除
        flow_entry("2025-01-01", "2025-03-29", 14e9, 2025, "Q1", "2025-04-15", form="8-K", accn="acc-8k"),
        # 噪音 3：同一 (fy, fp) 重复条目，filed 更晚者应胜出
        flow_entry("2025-01-01", "2025-03-29", 14.5e9, 2025, "Q1", "2025-05-15", accn="acc-a1r"),
    ]
    rev_a = [
        flow_entry("2022-10-01", "2023-09-30", 40e9, 2023, "FY", "2023-11-03", form="10-K", accn="acc-k3"),
        flow_entry("2023-10-01", "2024-09-28", 46e9, 2024, "FY", "2024-11-01", form="10-K", accn="acc-k4"),
        flow_entry("2024-09-29", "2025-09-27", 62e9, 2025, "FY", "2025-11-01", form="10-K", accn="acc-k5"),
    ]
    assets_q = [
        instant_entry("2025-03-29", 300e9, 2025, "Q1", "2025-05-02"),
        # 同 end 重述：filed 更晚者胜出
        instant_entry("2025-03-29", 301e9, 2025, "Q1", "2025-05-20", accn="acc-asr"),
        instant_entry("2025-06-28", 310e9, 2025, "Q2", "2025-08-01"),
        instant_entry("2025-09-27", 320e9, 2025, "Q4", "2025-11-01", form="10-K"),
        # 8-K 噪音
        instant_entry("2025-03-29", 299e9, 2025, "Q1", "2025-04-15", form="8-K"),
    ]
    assets_a = [
        instant_entry("2024-09-28", 290e9, 2024, "FY", "2024-11-01", form="10-K"),
        instant_entry("2025-09-27", 320e9, 2025, "FY", "2025-11-01", form="10-K"),
        instant_entry("2023-09-30", 280e9, 2023, "FY", "2023-11-03", form="10-K"),
    ]
    ni_q = [
        flow_entry("2025-06-29", "2025-09-27", 2e9, 2025, "Q3", "2025-11-01"),
        flow_entry("2025-03-30", "2025-06-28", 1.9e9, 2025, "Q2", "2025-08-01"),
    ]
    simple_flow_q = [flow_entry("2025-06-29", "2025-09-27", 3e9, 2025, "Q3", "2025-11-01")]
    shares = [
        instant_entry("2025-09-27", 15e9, 2025, "Q4", "2025-11-01", form="10-K", accn="acc-sh1"),
        instant_entry("2025-06-28", 15.1e9, 2025, "Q2", "2025-08-01", accn="acc-sh2"),
    ]
    us_gaap = {
        revenue_tag: {"label": "Revenue", "units": {"USD": rev_q + rev_a}},
        "NetIncomeLoss": {"label": "Net income", "units": {"USD": ni_q}},
        "OperatingIncomeLoss": {"label": "Operating income", "units": {"USD": simple_flow_q}},
        "Assets": {"label": "Assets", "units": {"USD": assets_q + assets_a}},
        "Liabilities": {"label": "Liabilities", "units": {"USD": assets_q[:3]}},
        "StockholdersEquity": {"label": "Equity", "units": {"USD": assets_q[:3]}},
        "NetCashProvidedByUsedInOperatingActivities": {"label": "OCF", "units": {"USD": simple_flow_q}},
        "PaymentsToAcquirePropertyPlantAndEquipment": {"label": "CapEx", "units": {"USD": simple_flow_q}},
        "CommonStockSharesOutstanding": {"label": "Shares", "units": {"shares": shares}},
    }
    return {"cik": int(TEST_CIK10), "entityName": "Test Corp", "facts": {"us-gaap": us_gaap}}


def make_tickers_payload() -> dict:
    payload = {"0": {"ticker": TEST_TICKER, "cik_str": int(TEST_CIK10), "title": "Test Corp"}}
    # 真实接口约 1 万条；缓存写盘要求 >= 1000 条
    for i in range(1, 1200):
        payload[str(i)] = {"ticker": f"X{i}", "cik_str": 7000000 + i, "title": f"Company {i}"}
    return payload


class FetchSecFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmpdir.name, "tickers_cache.json")
        self.addCleanup(self.tmpdir.cleanup)
        # 关闭限速 sleep，避免测试变慢
        self._limiter_patch = mock.patch.object(fsf._limiter, "min_interval", 0.0)
        self._limiter_patch.start()
        self.addCleanup(self._limiter_patch.stop)

    def _run_collect(self, companyfacts: dict, tickers: dict | None = None):
        payloads = {
            fsf.COMPANY_TICKERS_URL: make_tickers_payload() if tickers is None else tickers,
            fsf.COMPANYFACTS_URL_TMPL.format(cik10=TEST_CIK10): companyfacts,
        }

        def fake_http(url, timeout=25, retries=2, user_agent=None):
            if url in payloads:
                return True, payloads[url], ""
            return False, None, f"unexpected url: {url}"

        with mock.patch.object(fsf, "http_get_json", side_effect=fake_http) as m_http, mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ):
            bundle = fsf.collect_sec_facts(TEST_TICKER)
        return bundle, m_http

    def test_basic_bundle_shape(self):
        bundle, _ = self._run_collect(make_companyfacts())
        self.assertTrue(bundle["ok"])
        self.assertEqual(bundle["ticker"], TEST_TICKER)
        self.assertEqual(bundle["cik"], TEST_CIK10)
        # UTC ISO 时间戳（Z 结尾）
        self.assertTrue(bundle["sampled_at_utc"].endswith("Z"))
        self.assertIn("T", bundle["sampled_at_utc"])
        for key in ("revenue_q", "revenue_a", "assets_q", "assets_a"):
            self.assertIn(key, bundle["facts"])
        self.assertIsInstance(bundle["limitations"], list)

    def test_quarterly_extraction_sorting_and_limit(self):
        bundle, _ = self._run_collect(make_companyfacts())
        qs = bundle["facts"]["revenue_q"]
        self.assertEqual(len(qs), 8)  # 最近 8 个季度（FY2023Q4 被截断）
        self.assertEqual([q["fp"] for q in qs], ["Q1", "Q2", "Q3", "Q4", "Q1", "Q2", "Q3", "Q4"])
        self.assertEqual([q["fy"] for q in qs], [2024, 2024, 2024, 2024, 2025, 2025, 2025, 2025])
        # fy/fp 排序正确（end 递增）
        ends = [q["end"] for q in qs]
        self.assertEqual(ends, sorted(ends))
        # Q4 值来自 10-K（Q4 无 10-Q）
        q4s = [q for q in qs if q["fp"] == "Q4"]
        self.assertTrue(all(q["form"] == "10-K" for q in q4s))

    def test_ytd_and_8k_noise_excluded(self):
        bundle, _ = self._run_collect(make_companyfacts())
        vals = [q["val"] for q in bundle["facts"]["revenue_q"]]
        self.assertNotIn(29e9, vals)  # YTD 累计值不得进入
        # 8-K 条目不得进入：所有季度条目 form 均为 10-Q/10-K
        self.assertTrue(all(q["form"] in ("10-Q", "10-K") for q in bundle["facts"]["revenue_q"]))

    def test_period_dedupe_survives_10k_comparative_columns(self):
        """实测回归（NVDA）：10-K 内多个季度比较列都带 fp=FY，按 (fy,fp) 去重会折叠丢季度。"""
        # 单个 10-K 申报含三个季度比较列，fy/fp 均为 (2026, FY)
        entries = [
            flow_entry("2025-07-28", "2025-10-26", 57e9, 2026, "FY", "2026-12-09", form="10-K", accn="acc-k"),
            flow_entry("2026-01-26", "2026-04-26", 81.6e9, 2026, "FY", "2026-12-09", form="10-K", accn="acc-k"),
            flow_entry("2026-04-27", "2026-07-26", 96.2e9, 2026, "FY", "2026-12-09", form="10-K", accn="acc-k"),
        ]
        rows = fsf.extract_quarters(entries)
        self.assertEqual(len(rows), 3)  # 三个季度全部保留
        self.assertEqual(rows[-1]["end"], "2026-07-26")
        self.assertEqual(rows[-1]["val"], 96.2e9)

    def test_annual_period_dedupe_uses_report_period(self):
        """年度比较列带申报文件 fy：按期去重才能取到真实最近两个报告期。"""
        entries = [
            # 10-K FY2026 申报：本年度 + 上年比较列，fy 都标 2026
            flow_entry("2025-01-27", "2026-01-25", 200e9, 2026, "FY", "2026-02-25", form="10-K", accn="acc-k6"),
            flow_entry("2024-01-29", "2025-01-26", 130e9, 2026, "FY", "2026-02-25", form="10-K", accn="acc-k6"),
        ]
        rows = fsf.extract_annuals(entries)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["end"], "2026-01-25")
        self.assertEqual(rows[-1]["val"], 200e9)

    def test_dedupe_keeps_latest_filed(self):
        bundle, _ = self._run_collect(make_companyfacts())
        q1_2025 = [q for q in bundle["facts"]["revenue_q"] if q["fy"] == 2025 and q["fp"] == "Q1"]
        self.assertEqual(len(q1_2025), 1)
        self.assertEqual(q1_2025[0]["val"], 14.5e9)  # filed 2025-05-15 的重述值胜出
        self.assertEqual(q1_2025[0]["filed"], "2025-05-15")
        self.assertEqual(q1_2025[0]["accn"], "acc-a1r")

    def test_filed_accn_form_preserved(self):
        bundle, _ = self._run_collect(make_companyfacts())
        for q in bundle["facts"]["revenue_q"]:
            for field in ("end", "val", "fy", "fp", "filed", "form", "accn"):
                self.assertIn(field, q)
        q3 = [q for q in bundle["facts"]["revenue_q"] if q["fy"] == 2025 and q["fp"] == "Q3"][0]
        self.assertEqual(q3["filed"], "2025-11-01")
        self.assertEqual(q3["form"], "10-Q")
        self.assertEqual(q3["accn"], "acc-1")

    def test_annual_extraction_last_two(self):
        bundle, _ = self._run_collect(make_companyfacts())
        ans = bundle["facts"]["revenue_a"]
        self.assertEqual(len(ans), 2)  # 最近 2 个年度
        self.assertEqual([a["fy"] for a in ans], [2024, 2025])
        self.assertTrue(all(a["form"] == "10-K" for a in ans))
        self.assertEqual(ans[-1]["val"], 62e9)

    def test_instant_dedupe_and_forms(self):
        bundle, _ = self._run_collect(make_companyfacts())
        qs = bundle["facts"]["assets_q"]
        # 同 end 重述保留 filed 更晚的 301e9，8-K 噪音被排除
        mar = [q for q in qs if q["end"] == "2025-03-29"]
        self.assertEqual(len(mar), 1)
        self.assertEqual(mar[0]["val"], 301e9)
        self.assertEqual(mar[0]["filed"], "2025-05-20")
        self.assertTrue(all(q["form"] in ("10-Q", "10-K") for q in qs))
        # 年度存量：fp=FY，最近 2 个
        ans = bundle["facts"]["assets_a"]
        self.assertEqual([a["fy"] for a in ans], [2024, 2025])

    def test_tag_fallback_to_revenues(self):
        bundle, _ = self._run_collect(make_companyfacts(revenue_tag="Revenues"))
        self.assertTrue(bundle["ok"])
        self.assertEqual(bundle["tags_used"]["revenue"], "Revenues")
        self.assertEqual(len(bundle["facts"]["revenue_q"]), 8)

    def test_pick_tag_prefers_fresher_tag(self):
        """实测回归（NVDA 2022 后弃用旧收入标签）：候选标签并存时取最新 filed 者。"""
        cf = make_companyfacts()
        # 模拟旧标签数据停在 2022（真实 NVDA 场景）
        for node in cf["facts"]["us-gaap"].values():
            for unit in node.get("units", {}).values():
                for e in unit:
                    e["filed"] = "2022-03-18"
        # 新标签 Revenues 有最新数据
        fresh = [dict(e, filed="2026-12-09") for e in cf["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]]
        cf["facts"]["us-gaap"]["Revenues"] = {"label": "Revenues", "units": {"USD": fresh}}
        bundle, _ = self._run_collect(cf)
        self.assertTrue(bundle["ok"])
        self.assertEqual(bundle["tags_used"]["revenue"], "Revenues")
        self.assertGreater(len(bundle["facts"]["revenue_q"]), 0)

    def test_stale_data_records_limitation(self):
        """所有科目最新 filed 超 18 个月时，limitations 必须点名 stale 科目。"""
        cf = make_companyfacts()
        for node in cf["facts"]["us-gaap"].values():
            for unit in node.get("units", {}).values():
                for e in unit:
                    e["filed"] = "2023-01-15"
        bundle, _ = self._run_collect(cf)
        self.assertTrue(bundle["ok"])
        joined = " ".join(bundle["limitations"])
        self.assertIn("超 18 个月", joined)
        self.assertIn("revenue", joined)

    def test_completeness_flags_missing_quarters(self):
        """实测回归（NVDA/AAPL 缺 Q4 单季）：年度期内季度缺失必须进 completeness。"""
        cf = make_companyfacts()
        # 删除 FY2025 的 Q4 单季条目（模拟 10-K 无单季比较列的真实 XBRL）
        node = cf["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]
        node["units"]["USD"] = [
            e for e in node["units"]["USD"]
            if not (e.get("end") == "2025-09-27" and e.get("fp") == "Q4")
        ]
        bundle, _ = self._run_collect(cf)
        comp = bundle["facts"].get("completeness", {})
        self.assertIn("revenue", comp)
        gap = [g for g in comp["revenue"] if g["annual_end"] == "2025-09-27"]
        self.assertEqual(len(gap), 1)
        self.assertLess(gap[0]["quarters_present"], gap[0]["quarters_expected"])
        self.assertIn("切勿将", " ".join(bundle["limitations"]))

    def test_completeness_absent_when_full(self):
        """完整季度序列时不得误报 completeness。"""
        bundle, _ = self._run_collect(make_companyfacts())
        self.assertNotIn("completeness", bundle["facts"])

    def test_split_jump_warned(self):
        """实测回归（NVDA 2024-06 拆股 10:1）：相邻股数跳变须告警未复权。"""
        cf = make_companyfacts()
        sh = cf["facts"]["us-gaap"]["CommonStockSharesOutstanding"]["units"]["shares"]
        sh.append(instant_entry("2026-09-27", 150e9, 2026, "Q4", "2026-11-01", form="10-K"))
        bundle, _ = self._run_collect(cf)
        joined = " ".join(bundle["limitations"])
        self.assertIn("拆股", joined)

    def test_missing_tag_records_limitation(self):
        cf = make_companyfacts()
        cf["facts"]["us-gaap"] = {}  # 删除所有标签
        bundle, _ = self._run_collect(cf)
        self.assertTrue(bundle["ok"])
        self.assertEqual(bundle["facts"]["revenue_q"], [])
        joined = " ".join(bundle["limitations"])
        self.assertIn("RevenueFromContractWithCustomerExcludingAssessedTax", joined)

    def test_network_error_returns_not_ok(self):
        def fake_http(url, timeout=25, retries=2, user_agent=None):
            if "company_tickers" in url:
                return True, make_tickers_payload(), ""
            return False, None, "HTTP 404"

        with mock.patch.object(fsf, "http_get_json", side_effect=fake_http), mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ):
            bundle = fsf.collect_sec_facts(TEST_TICKER)
        self.assertFalse(bundle["ok"])
        self.assertIn("404", bundle["error"])

    def test_unresolvable_ticker(self):
        def fake_http(url, timeout=25, retries=2, user_agent=None):
            return True, make_tickers_payload(), ""  # 只有 TEST，没有 NOPE

        with mock.patch.object(fsf, "http_get_json", side_effect=fake_http), mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ):
            bundle = fsf.collect_sec_facts("NOPE")
        self.assertFalse(bundle["ok"])
        self.assertIn("NOPE", bundle["error"])

    def test_ticker_cache_used_on_second_call(self):
        _, m_http = self._run_collect(make_companyfacts())
        first_calls = m_http.call_count
        self.assertGreaterEqual(first_calls, 2)  # tickers + companyfacts
        # 第二次：缓存命中，tickers 不再请求（须同样打桩缓存路径，否则受真实 /tmp 缓存环境污染）
        with mock.patch.object(fsf, "http_get_json", side_effect=lambda *a, **k: (True, make_companyfacts(), "")) as m2, mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ):
            fsf.collect_sec_facts(TEST_TICKER)
        self.assertEqual(m2.call_count, 1)  # 仅 companyfacts

    def test_main_cli_writes_out_file(self):
        out_path = os.path.join(self.tmpdir.name, "out.json")
        cf = make_companyfacts()

        def fake_http(url, timeout=25, retries=2, user_agent=None):
            if "company_tickers" in url:
                return True, make_tickers_payload(), ""
            return True, cf, ""

        with mock.patch.object(fsf, "http_get_json", side_effect=fake_http), mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ), mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(
            sys, "argv", ["prog", "--ticker", TEST_TICKER, "--out", out_path]
        ):
            rc = fsf.main()
        self.assertEqual(rc, 0)
        with open(out_path, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertTrue(saved["ok"])

    def test_explicit_cik_skips_ticker_lookup(self):
        cf = make_companyfacts()
        calls: list[str] = []

        def fake_http(url, timeout=25, retries=2, user_agent=None):
            calls.append(url)
            return True, cf, ""

        with mock.patch.object(fsf, "http_get_json", side_effect=fake_http), mock.patch.object(
            fsf, "TICKERS_CACHE_PATH", self.cache_path
        ):
            bundle = fsf.collect_sec_facts(TEST_TICKER, explicit_cik=TEST_CIK10)
        self.assertTrue(bundle["ok"])
        self.assertFalse(any("company_tickers" in u for u in calls))


if __name__ == "__main__":
    unittest.main()
