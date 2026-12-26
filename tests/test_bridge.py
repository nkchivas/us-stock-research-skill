#!/usr/bin/env python3
"""bridge.py 单元测试：合成最小 fetch bundle（不联网、不调 fetch 脚本）。"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = REPO_ROOT / "skills" / "us-stock-research" / "scripts"
sys.path.insert(0, str(BRIDGE_DIR))

import bridge  # noqa: E402


# ---------------------------------------------------------------------------
# 合成 bundle fixtures（手工构造，模拟 fetch_*.py 输出结构）
# ---------------------------------------------------------------------------

def make_backpack_bundle() -> dict:
    return {
        "ticker": "SPCX",
        "statement_period": "quarter",
        "sampled_at_utc": "2026-12-25T00:30:00Z",
        "source": "https://api.backpack.example",
        "data": {
            "profile": [{"companyName": "SpaceX", "exchange": "NASDAQ", "sector": "Aerospace"}],
            "stats": {"high52w": "225.64", "low52w": "88.0", "sector": "Aerospace"},
            "snapshot": [{"overnightPrice": 155.15, "day": {"close": 154.0}}],
            "income_quarter": [
                {
                    "date": "2025-12-31",
                    "fiscalYear": 2025,
                    "fiscalPeriod": "Q4",
                    "revenue": 4960000000,
                    "grossProfit": 2321280000,
                    "netIncome": -2350000000,
                },
                {
                    "date": "2026-09-30",
                    "fiscalYear": 2026,
                    "fiscalPeriod": "Q3",
                    "revenue": 14580000000,
                    "grossProfit": 8273000000,
                    "netIncome": 1200000000,
                },
            ],
            "cash_flow": [
                {
                    "date": "2025-12-31",
                    "operatingCashFlow": 2670000000,
                    "capitalExpenditure": -6960000000,
                },
                {
                    "date": "2026-09-30",
                    "operatingCashFlow": 2500000000,
                    "capitalExpenditure": -16440000000,
                    "freeCashFlow": -13940000000,
                },
            ],
            "earnings_forecast": [
                {"date": "2027-01-19", "epsEstimated": 0.25, "revenueEstimated": 22640000000}
            ],
        },
        "errors": {},
    }


def make_consensus_bundle() -> dict:
    return {
        "ok": True,
        "ticker": "SPCX",
        "fetched_at": "2026-12-25 13:34:00",
        "company_name": "SpaceX",
        "consensus": {
            "source": "Yahoo Finance (quoteSummary/financialData)",
            "current_price": 155.15,
            "currency": "USD",
            "analyst_count": 40,
            "target_mean": 254.1,
            "target_median": 242.5,
            "target_high": 800.0,
            "target_low": 70.0,
        },
        "recommendation_trend": [
            {"period": "0m", "strong_buy": 8, "buy": 26, "hold": 6, "sell": 3,
             "strong_sell": 0, "total": 43, "buy_ratio": 0.791}
        ],
        "recent_ratings": [
            {
                "date": "2026-12-07",
                "firm": "Macquarie",
                "action": "main",
                "action_cn": "维持",
                "price_target_action": "maintained",
                "price_target_action_cn": "维持目标价",
                "to_grade": "Outperform",
                "current_target": 265.0,
                "prior_target": 265.0,
            }
        ],
        "holdings": {
            "institutions_percent_held": 0.4935,
            "institutions_count": 3200,
            "top_institutions": [
                {
                    "rank": 1,
                    "organization": "Alphabet Inc.",
                    "shares": 555040000,
                    "value_usd": 86120000000,
                    "pct_held": 0.0673,
                    "pct_change": 0.007,
                    "direction": "增持",
                    "report_date": "2026-09-30",
                }
            ],
            "top_funds": [],
        },
    }


def make_market_bundle() -> dict:
    return {
        "sampled_at_utc": "2026-12-25T01:04:00Z",
        "ticker": "SPCX",
        "fred": {
            "DGS10": {
                "series_id": "DGS10",
                "label": "10Y 美债收益率",
                "unit": "%",
                "frequency": "日频（T+1）",
                "ok": True,
                "latest_date": "2026-12-24",
                "latest_value": 5.02,
                "change_5_obs": 0.18,
                "prev_5_date": "2026-12-17",
            },
            "VIXCLS": {
                "series_id": "VIXCLS", "label": "CBOE VIX 收盘", "unit": "",
                "frequency": "日频（T+1）", "ok": True, "latest_date": "2026-12-24",
                "latest_value": 18.5, "change_5_obs": -0.9, "prev_5_date": "2026-12-17",
            },
        },
        "cftc_cot": {"ok": False, "error": "degraded"},
        "cnn_fear_greed": {
            "ok": True, "score": 68, "rating": "Greed",
            "previous_close": 65, "previous_1_week": 60, "previous_1_month": 55,
        },
        "cboe_daily_pcr": {"ok": False, "error": "degraded"},
        "cboe_ticker_options": {
            "ok": True,
            "ticker": "SPCX",
            "current_price": 155.15,
            "close": 154.0,
            "iv30": 37.63,
            "options_timestamp": "2026-12-25 01:04 UTC",
            "contracts_count": 4666,
            "expiries_count": 12,
            "put_call_oi_ratio": 0.82,
            # OI 墙含千分位字符串，验证清洗
            "all_put_oi_walls": [
                {"strike": 140, "oi": "260,400"},
                {"strike": 150, "oi": 100000},
            ],
            "all_call_oi_walls": [
                {"strike": 140, "oi": "50,000"},
                {"strike": 150, "oi": 30000},
                {"strike": 200, "oi": 244600},
            ],
        },
        "naaim": {"status": "paid_only_since_2026"},
    }


def make_news_bundle() -> dict:
    return {
        "ticker": "SPCX",
        "company": "SpaceX",
        "days": 30,
        "sampled_at_utc": "2026-12-25T02:00:00Z",
        "channels": {
            "google_news_en": {
                "ok": True,
                "items": [
                    {"title": "SpaceX wins contract", "publisher": "Reuters",
                     "published_utc": "2026-12-24", "url": "https://example.com/1"}
                ],
            },
            "google_news_en_bear": {"ok": True, "items": []},
            "stocktwits_pulse": {"ok": False, "error": "degraded"},
        },
    }


def make_sec_bundle() -> dict:
    return {
        "ok": True,
        "ticker": "SPCX",
        "company_name": "SpaceX",
        "cik": "0001181412",
        "cik_source": "tickers.json",
        "sic": "3760",
        "sic_description": "Guided Missiles & Space Vehicles",
        "fetched_at": "2026-12-25 10:00:00",
        "form4": [
            {"ok": True, "filing_date": "2026-12-01", "owner_name": "E. Musk",
             "signal_tag": "中性"}
        ],
        "eight_k": [
            {
                "ok": True,
                "form": "8-K",
                "filing_date": "2026-12-04",
                "report_date": "2026-12-04",
                "items": ["8.01"],
                "item_labels": ["8.01 (其他事项)"],
                "summary": "Announced a new satellite launch contract with a sovereign customer.",
                "url": "https://www.sec.gov/example",
            }
        ],
        "periodic_filing": {
            "ok": True, "form": "10-Q", "filing_date": "2026-11-15",
            "report_date": "2026-09-30", "themes": [],
        },
    }


def make_all_bundles() -> dict:
    return {
        "backpack": make_backpack_bundle(),
        "consensus": make_consensus_bundle(),
        "market": make_market_bundle(),
        "news": make_news_bundle(),
        "sec": make_sec_bundle(),
    }


def write_bundles(dir_path: Path, bundles: dict) -> None:
    names = {
        "backpack": "fetch_backpack_SPCX.json",
        "consensus": "fetch_consensus_holdings_SPCX.json",
        "market": "fetch_market_sentiment_SPCX.json",
        "news": "fetch_news_sentiment_SPCX.json",
        "sec": "fetch_sec_filings_SPCX.json",
    }
    for kind, data in bundles.items():
        (dir_path / names[kind]).write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# 1. 正常映射
# ---------------------------------------------------------------------------

class TestNormalMapping(unittest.TestCase):
    def setUp(self):
        self.payload = bridge.build_payload(make_all_bundles(), "SPCX")

    def test_meta(self):
        meta = self.payload["meta"]
        self.assertEqual(meta["ticker"], "SPCX")
        self.assertEqual(meta["company_name"], "SpaceX")
        self.assertEqual(meta["exchange"], "NASDAQ")
        self.assertEqual(meta["cik"], "0001181412")
        self.assertEqual(meta["report_date"], "2026-12-25")  # market 采样日期优先
        self.assertEqual(meta["sector"], "AEROSPACE")
        self.assertEqual(meta["currency"], "$")
        self.assertEqual(meta["current_price"], 155.15)
        self.assertEqual(meta["price_display"], "$155.15")
        styles = [c["style"] for c in meta["chips"]]
        self.assertEqual(styles, ["navy", "brass"])
        labels = [p["label"] for p in meta["price_meta"]]
        self.assertIn("52W 高", labels)
        self.assertIn("IV30", labels)
        # thesis 不自动填充
        self.assertNotIn("thesis", meta)

    def test_oi_walls_from_fixture(self):
        walls = {w["strike"]: w for w in self.payload["price_ladder"]["oi_walls"]}
        # 千分位字符串 "260,400" / "50,000" 已清洗为数值
        self.assertEqual(walls[140]["put_oi"], 260400)
        self.assertEqual(walls[140]["call_oi"], 50000)
        self.assertEqual(walls[140]["put_tag"], "#1")
        # call 侧排名按 OI 降序：200(244.6k) #1，140(50k) #2
        self.assertEqual(walls[140]["call_tag"], "#2")
        # 200 仅 call 侧存在 → put_oi 补 0；call OI 全链最大 → #1
        self.assertEqual(walls[200]["put_oi"], 0)
        self.assertEqual(walls[200]["call_oi"], 244600)
        self.assertEqual(walls[200]["call_tag"], "#1")
        self.assertNotIn("put_tag", walls[200])
        # strike 升序
        strikes = [w["strike"] for w in self.payload["price_ladder"]["oi_walls"]]
        self.assertEqual(strikes, sorted(strikes))

    def test_price_ladder_meta(self):
        pl = self.payload["price_ladder"]
        self.assertIn("4,666", pl["section_meta"])
        self.assertEqual(pl["high_52w"], 225.64)  # stats.high52w 字符串清洗
        # bands 不自动填充
        self.assertNotIn("bands", pl)

    def test_financials(self):
        fin = self.payload["financials"]
        self.assertEqual(fin["revenue_unit"], "$B")
        qrm = fin["quarterly_revenue_margin"]
        self.assertEqual(len(qrm), 2)
        self.assertEqual(qrm[0]["period"], "FY2025 Q4")
        self.assertEqual(qrm[0]["revenue"], 4.96)
        self.assertAlmostEqual(qrm[0]["gross_margin_pct"], 46.8, places=2)
        self.assertEqual(qrm[0]["eps_label"], "净利 -$2.35B")
        self.assertFalse(qrm[0]["is_estimate"])
        cf = fin["cashflow_quarters"]
        self.assertEqual(cf[0]["ocf"], 2.67)
        self.assertEqual(cf[0]["capex"], -6.96)
        # fcf 缺失时 ocf+capex 推算：2.5 + (-16.44) = -13.94
        self.assertAlmostEqual(cf[1]["fcf"], -13.94, places=4)

    def test_consensus(self):
        cons = self.payload["consensus"]
        self.assertEqual(cons["current_price"], 155.15)
        self.assertEqual(cons["target_mean"], 254.1)
        self.assertEqual(cons["target_high"], 800.0)
        self.assertEqual(cons["ratings"]["strong_buy"], 8)
        self.assertEqual(cons["ratings"]["buy"], 26)
        self.assertIn("79.1%", cons["ratings"]["summary_label"])
        act = cons["broker_actions"][0]
        self.assertEqual(act["firm"], "Macquarie")
        self.assertEqual(act["rating"], "Outperform")
        self.assertEqual(act["action"], "维持 · 维持目标价")
        self.assertEqual(act["target"], "$265.00")
        self.assertAlmostEqual(float(act["upside"].rstrip("%")), 70.8, places=1)
        self.assertEqual(act["upside_tone"], "up")

    def test_institutional_13f(self):
        inst = self.payload["institutional_13f"]
        h = inst["top_holders"][0]
        self.assertEqual(h["name"], "Alphabet Inc.")
        self.assertEqual(h["shares"], "555.04M 股")
        self.assertEqual(h["value"], "$86.12B")
        self.assertEqual(h["pct_out"], "6.73%")
        self.assertEqual(h["change"], "+0.7% 增持")
        self.assertEqual(h["change_tone"], "up")
        self.assertIn("49.35%", inst["footnote"])
        self.assertIn("2026-09-30", inst["badge"])

    def test_macro_sentiment(self):
        cards = self.payload["macro_sentiment"]["cards"]
        self.assertEqual(len(cards), 3)  # 2 FRED + CNN
        labels = [c["label"] for c in cards]
        self.assertTrue(any("DGS10" in l for l in labels))
        self.assertTrue(any("Fear & Greed" in l for l in labels))
        dgs = next(c for c in cards if "DGS10" in c["label"])
        self.assertEqual(dgs["value"], "5.02%")
        self.assertIn("2026-12-24", dgs["desc"])

    def test_catalysts_and_footer(self):
        cats = self.payload["catalysts_and_redlines"]["catalysts"]
        self.assertEqual(len(cats), 2)  # 8-K + 财报日历
        self.assertTrue(cats[0]["body"].startswith("**8-K"))
        self.assertTrue(cats[1]["critical"])
        self.assertEqual(cats[1]["date"], "2027-01-19")
        srcs = self.payload["footer"]["sources"]
        self.assertEqual(len(srcs), 5)
        self.assertIn("免责声明", self.payload["footer"]["disclaimer"])

    def test_no_judgment_sections(self):
        # verdict / kpis / entry_strategy 不自动生成
        for key in ("verdict", "kpis", "entry_strategy"):
            self.assertNotIn(key, self.payload)
        self.assertNotIn("cards", self.payload["sec_audit"])
        self.assertNotIn("redlines", self.payload["catalysts_and_redlines"])


# ---------------------------------------------------------------------------
# 2. OI 墙合并正确性
# ---------------------------------------------------------------------------

class TestOIWallMerge(unittest.TestCase):
    def test_outer_join_alignment(self):
        puts = [{"strike": 140.0, "oi": 1000}, {"strike": 150.0, "oi": 200}]
        calls = [{"strike": 140.0, "oi": 500}, {"strike": 160.0, "oi": 300}]
        merged = bridge.merge_oi_walls(puts, calls)
        self.assertEqual([w["strike"] for w in merged], [140.0, 150.0, 160.0])
        by_strike = {w["strike"]: w for w in merged}
        self.assertEqual(by_strike[140.0]["put_oi"], 1000)
        self.assertEqual(by_strike[140.0]["call_oi"], 500)
        # 仅 put 侧存在的 150：call 补 0
        self.assertEqual(by_strike[150.0]["call_oi"], 0)
        self.assertNotIn("call_tag", by_strike[150.0])
        # 仅 call 侧存在的 160：put 补 0
        self.assertEqual(by_strike[160.0]["put_oi"], 0)
        # 排名 tag：put 侧 140 第一；call 侧 140 第一、160 第二
        self.assertEqual(by_strike[140.0]["put_tag"], "#1")
        self.assertEqual(by_strike[150.0]["put_tag"], "#2")
        self.assertEqual(by_strike[140.0]["call_tag"], "#1")
        self.assertEqual(by_strike[160.0]["call_tag"], "#2")

    def test_empty_and_invalid(self):
        self.assertEqual(bridge.merge_oi_walls([], []), [])
        # oi=0 或 strike 非法的行被跳过
        merged = bridge.merge_oi_walls(
            [{"strike": "abc", "oi": 10}, {"strike": 100, "oi": 0}],
            [{"strike": 100, "oi": None}],
        )
        self.assertEqual(merged, [])


# ---------------------------------------------------------------------------
# 3. 千分位清洗
# ---------------------------------------------------------------------------

class TestToNum(unittest.TestCase):
    def test_cases(self):
        self.assertEqual(bridge.to_num("1,234,567"), 1234567.0)
        self.assertEqual(bridge.to_num("$2.10B"), 2.10e9)
        self.assertEqual(bridge.to_num("37.63%"), 37.63)
        self.assertEqual(bridge.to_num("(1.2)"), -1.2)
        self.assertEqual(bridge.to_num("500K"), 500000.0)
        self.assertEqual(bridge.to_num(155.15), 155.15)
        self.assertIsNone(bridge.to_num("N/A"))
        self.assertIsNone(bridge.to_num("abc"))
        self.assertIsNone(bridge.to_num(None))
        self.assertIsNone(bridge.to_num(True))       # 布尔拒绝
        self.assertIsNone(bridge.to_num(float("nan")))   # NaN 拒绝
        self.assertIsNone(bridge.to_num(float("inf")))   # Infinity 拒绝
        self.assertIsNone(bridge.to_num({"a": 1}))


# ---------------------------------------------------------------------------
# 4. 缺 bundle 行为（CLI 端到端，subprocess 隔离）
# ---------------------------------------------------------------------------

class TestCLIMissingBundle(unittest.TestCase):
    def run_bridge(self, bundles: dict) -> subprocess.CompletedProcess:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        write_bundles(d, bundles)
        out = d / "payload.json"
        partial = d / "partial.json"
        proc = subprocess.run(
            [sys.executable, "-I", str(BRIDGE_DIR / "bridge.py"),
             "--dir", str(d), "--ticker", "SPCX",
             "--out", str(out), "--partial", str(partial)],
            capture_output=True, text=True, timeout=30,
        )
        proc.out_path, proc.partial_path = out, partial
        return proc

    def test_missing_sec_and_news(self):
        bundles = {
            "backpack": make_backpack_bundle(),
            "consensus": make_consensus_bundle(),
            "market": make_market_bundle(),
        }
        proc = self.run_bridge(bundles)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.out_path.read_text(encoding="utf-8"))
        partial = json.loads(proc.partial_path.read_text(encoding="utf-8"))
        # 缺 sec → 无 sec_audit 板块；缺 news → footer 少一条 source
        self.assertNotIn("sec_audit", payload)
        self.assertNotIn("cik", payload["meta"])
        self.assertEqual(len(payload["footer"]["sources"]), 3)
        # partial 清单记录缺失 bundle
        self.assertIn("sec", partial["missing_bundles"])
        self.assertIn("news", partial["missing_bundles"])
        # 判断字段清单完整
        paths = [p["path"] for p in partial["pending"]]
        self.assertIn("verdict", paths)
        self.assertIn("meta.thesis", paths)
        # stdout 报告含映射信息
        self.assertIn("自动填充板块", proc.stdout)
        self.assertIn("预期缺失", proc.stdout)

    def test_full_e2e(self):
        proc = self.run_bridge(make_all_bundles())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.out_path.read_text(encoding="utf-8"))
        self.assertIn("consensus", payload)
        self.assertIn("institutional_13f", payload)
        partial = json.loads(proc.partial_path.read_text(encoding="utf-8"))
        self.assertEqual(partial["missing_bundles"], [])
        self.assertGreaterEqual(len(partial["pending"]), 10)

    def test_filename_matching_order(self):
        # fetch_news_sentiment 含 "sentiment"，必须归到 news 而非 market
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "fetch_news_sentiment_SPCX.json").write_text(
                json.dumps(make_news_bundle()), encoding="utf-8")
            (d / "fetch_market_sentiment_SPCX.json").write_text(
                json.dumps(make_market_bundle()), encoding="utf-8")
            found, _ = bridge.match_bundle_files(d)
            self.assertEqual(set(found), {"news", "market"})
            self.assertIn("news", found["news"].stem)
            self.assertIn("market", found["market"].stem)


# ---------------------------------------------------------------------------
# 5. 深度校验器失败路径
# ---------------------------------------------------------------------------

def _valid_payload() -> dict:
    return {
        "meta": {
            "ticker": "SPCX", "company_name": "SpaceX",
            "report_date": "2026-12-25", "current_price": 155.15,
        },
        "verdict": {
            "rating": "观望等回调", "rr_value": "0.90 : 1",
            "points": [
                {"tone": "green", "text": "a"},
                {"tone": "amber", "text": "b"},
                {"tone": "navy", "text": "c"},
            ],
        },
        "kpis": [{"label": "市值", "value": "$2.10T"}],
        "price_ladder": {
            "current_price": 155.15,
            "bands": [{
                "name": "① 测试带", "price_range": "$150 – $160",
                "min_price": 150, "max_price": 160, "strategy": "持有",
                "tone": "neutral",
            }],
            "oi_walls": [{"strike": 140, "put_oi": 260400, "call_oi": 50000}],
        },
        "entry_strategy": {
            "tranches": [{"label": "第一批", "price_range": "$140-$145", "note": "n"}],
            "rr_bars": [{"label": "追高", "ratio": "0.9:1", "bar_pct": 18, "tone": "down"}],
            "risk_cells": [
                {"label": "a", "value": "v", "tone": "down"},
                {"label": "b", "value": "v", "tone": "down"},
                {"label": "c", "value": "v", "tone": "down"},
                {"label": "d", "value": "v", "tone": "down"},
            ],
        },
        "financials": {
            "quarterly_revenue_margin": [
                {"period": "FY2026 Q3", "revenue": 14.58,
                 "gross_margin_pct": 56.74, "is_estimate": False}
            ],
            "cashflow_quarters": [
                {"period": "FY2026 Q3", "ocf": 2.5, "capex": -16.44, "fcf": -13.94}
            ],
            "segments": {"items": [{"name": "SI", "share_pct": 51.9}]},
            "quality_kpis": {"items": [{"label": "ROIC", "value": "8.2%"}]},
            "peers": {"rows": [{"name": "X", "market_cap": "$1T"}]},
        },
        "sec_audit": {
            "cards": [{
                "title": "t", "tone": "risk", "source_badge": "10-Q Note 20",
                "bullets": ["b1"], "chips": ["c1"],
            }]
        },
        "consensus": {
            "current_price": 155.15, "target_low": 70.0, "target_median": 242.5,
            "target_mean": 254.1, "target_high": 800.0,
            "ratings": {"strong_buy": 8, "buy": 26, "hold": 6, "sell": 3, "strong_sell": 0},
            "broker_actions": [{
                "date": "2026-12-07", "firm": "Macquarie", "rating": "Outperform",
                "action": "维持", "target": "$265.00", "upside": "+70.8%",
            }],
        },
        "institutional_13f": {
            "top_holders": [{
                "rank": 1, "name": "Alphabet Inc.", "shares": "555.04M 股",
                "value": "$86.12B", "pct_out": "6.73%", "change": "+0.7% 增持",
            }]
        },
        "macro_sentiment": {
            "cards": [{"label": "10Y", "value": "5.02%", "desc": "d", "card_tone": "red"}]
        },
        "catalysts_and_redlines": {
            "catalysts": [{"date": "2026-12-28", "body": "b"}],
            "redlines": ["红线1"],
        },
        "footer": {"title": "t", "sources": ["s1"], "disclaimer": "d"},
    }


def _errors_for(mutate) -> dict:
    payload = _valid_payload()
    mutate(payload)
    problems = bridge.validate_payload_deep(payload)
    errors = [(path, msg) for sev, path, msg in problems if sev == "error"]
    return {path: msg for path, msg in errors}


class TestValidator(unittest.TestCase):
    def test_valid_payload_no_errors(self):
        problems = bridge.validate_payload_deep(_valid_payload())
        errors = [p for p in problems if p[0] == "error"]
        self.assertEqual(errors, [])

    def test_missing_required(self):
        errs = _errors_for(lambda p: p["meta"].pop("ticker"))
        self.assertIn("meta.ticker", errs)
        errs = _errors_for(lambda p: p.pop("verdict"))
        self.assertIn("verdict", errs)

    def test_string_rejected_for_number(self):
        errs = _errors_for(lambda p: p["meta"].__setitem__("current_price", "155.15"))
        self.assertIn("meta.current_price", errs)
        self.assertIn("expected number, got str", errs["meta.current_price"])

    def test_comma_string_rejected(self):
        errs = _errors_for(lambda p: p["meta"].__setitem__("current_price", "1,551.5"))
        self.assertIn("meta.current_price", errs)
        self.assertIn("comma", errs["meta.current_price"])

    def test_nan_inf_rejected(self):
        errs = _errors_for(lambda p: p["meta"].__setitem__("current_price", float("nan")))
        self.assertIn("NaN", errs["meta.current_price"])
        errs = _errors_for(lambda p: p["meta"].__setitem__("current_price", float("inf")))
        self.assertIn("Infinity", errs["meta.current_price"])

    def test_enum_violations(self):
        errs = _errors_for(lambda p: p["verdict"].__setitem__("rating", "强烈买入"))
        self.assertIn("verdict.rating", errs)
        errs = _errors_for(lambda p: p["price_ladder"]["bands"][0].__setitem__("tone", "purple"))
        self.assertIn("price_ladder.bands[0].tone", errs)
        errs = _errors_for(lambda p: p["sec_audit"]["cards"][0].__setitem__("tone", "bad"))
        self.assertIn("sec_audit.cards[0].tone", errs)

    def test_nested_type_errors(self):
        errs = _errors_for(
            lambda p: p["price_ladder"]["bands"][0].__setitem__("min_price", "195"))
        self.assertIn("price_ladder.bands[0].min_price", errs)
        errs = _errors_for(
            lambda p: p["price_ladder"]["oi_walls"][0].__setitem__("strike", "140"))
        self.assertIn("price_ladder.oi_walls[0].strike", errs)
        errs = _errors_for(
            lambda p: p["financials"]["quarterly_revenue_margin"][0].__setitem__(
                "gross_margin_pct", "56.74"))
        self.assertIn("financials.quarterly_revenue_margin[0].gross_margin_pct", errs)
        errs = _errors_for(
            lambda p: p["financials"]["quarterly_revenue_margin"][0].__setitem__(
                "is_estimate", "false"))
        self.assertIn("financials.quarterly_revenue_margin[0].is_estimate", errs)
        errs = _errors_for(lambda p: p["consensus"].__setitem__("target_mean", "254.1"))
        self.assertIn("consensus.target_mean", errs)

    def test_range_violations(self):
        errs = _errors_for(
            lambda p: p["entry_strategy"]["rr_bars"][0].__setitem__("bar_pct", 120))
        self.assertIn("entry_strategy.rr_bars[0].bar_pct", errs)
        errs = _errors_for(lambda p: p["entry_strategy"].__setitem__("risk_cells", [
            {"label": "a", "value": "v", "tone": "down"}] * 3))
        self.assertIn("entry_strategy.risk_cells", errs)

    def test_date_pattern(self):
        errs = _errors_for(lambda p: p["meta"].__setitem__("report_date", "2026/12/25"))
        self.assertIn("meta.report_date", errs)

    def test_list_constraints(self):
        errs = _errors_for(lambda p: p["catalysts_and_redlines"].pop("redlines"))
        self.assertIn("catalysts_and_redlines.redlines", errs)
        errs = _errors_for(lambda p: p["footer"].__setitem__("sources", []))
        self.assertIn("footer.sources", errs)
        errs = _errors_for(
            lambda p: p["sec_audit"]["cards"][0].__setitem__("bullets", ["ok", 42]))
        self.assertIn("sec_audit.cards[0].bullets[1]", errs)

    def test_macro_card_tone_enum(self):
        errs = _errors_for(
            lambda p: p["macro_sentiment"]["cards"][0].__setitem__("card_tone", "purple"))
        self.assertIn("macro_sentiment.cards[0].card_tone", errs)


# ---------------------------------------------------------------------------
# 6. 实测回归（2026-12-26 NVDA 对抗核验 CONFIRMED 项）
# ---------------------------------------------------------------------------
class TestLiveRegressions(unittest.TestCase):
    def test_sec_filings_not_shadowed_by_sec_facts(self):
        """实测：按字母序 sec_facts 先占住 "sec" 导致 sec_filings 被误丢。"""
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "fetch_sec_facts_NVDA.json").write_text("{}", encoding="utf-8")
            (d / "fetch_sec_filings_NVDA.json").write_text("{}", encoding="utf-8")
            found, notes = bridge.match_bundle_files(d)
            self.assertIn("sec_filings", found["sec"].stem)
            self.assertIn("sec_facts", found["sec_facts"].stem)
            self.assertFalse(any("忽略重复" in n for n in notes))

    def test_period_label_uses_backpack_period_key(self):
        """实测：backpack 行用 period 而非 fiscalPeriod，日历近似曾错标 FY。"""
        self.assertEqual(
            bridge._period_label(
                {"date": "2026-10-25", "fiscalYear": 2027, "period": "Q3"}),
            "FY2027 Q3")
        self.assertEqual(
            bridge._period_label(
                {"date": "2026-09-30", "fiscalYear": 2026, "fiscalPeriod": "Q3"}),
            "FY2026 Q3")

    def test_consensus_score_weighted_mean(self):
        out = bridge.build_consensus({"consensus": make_consensus_bundle()})
        # (1*8 + 2*26 + 3*6 + 4*3 + 5*0) / 43 = 90/43 ≈ 2.09
        self.assertAlmostEqual(out["score"], 2.09, places=2)
        self.assertIn("目标价覆盖", out["chart_title"])
        self.assertIn("评级口径", out["ratings"]["summary_label"])

    def test_13f_mixed_period_badge_and_near_zero(self):
        cons = make_consensus_bundle()
        holders = cons["holdings"]["top_institutions"]
        holders.append(dict(holders[0], rank=2, organization="Stale Fund",
                            pct_change=-0.0001, direction="基本持平",
                            report_date="2026-06-30"))
        out = bridge.build_institutional_13f({"consensus": cons})
        self.assertIn("混合报告期", out["badge"])
        self.assertEqual(out["top_holders"][1]["report_date"], "2026-06-30")
        # -0.0001 不得显示为 "-0.0%"
        self.assertTrue(out["top_holders"][1]["change"].startswith("+0.0%"))

    def test_13f_single_period_badge_unchanged(self):
        out = bridge.build_institutional_13f({"consensus": make_consensus_bundle()})
        self.assertEqual(out["badge"], "季度 T+45 滞后 · 报告期 2026-09-30")


if __name__ == "__main__":
    unittest.main()
