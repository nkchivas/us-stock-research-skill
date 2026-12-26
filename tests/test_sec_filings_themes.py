"""Tests for per-ticker keyword overrides in fetch_sec_filings.py."""
import importlib.util
import os
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPT = os.path.join(
    _REPO, "skills", "us-stock-research", "scripts", "fetch_sec_filings.py"
)
_spec = importlib.util.spec_from_file_location("fetch_sec_filings", _SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


class ThemesForTickerTest(unittest.TestCase):
    def test_defaults_are_generic(self):
        themes = {t["key"]: t for t in mod.themes_for_ticker("")}
        seg_kw = " ".join(themes["segment"]["keywords"])
        gw_kw = " ".join(themes["goodwill_acquisition"]["keywords"])
        # 特定公司/产品名不得残留在默认主题中
        for name in ("starlink", "super intelligence", "anysphere", "cursor",
                     "poolside", "hugging face"):
            self.assertNotIn(name, seg_kw)
            self.assertNotIn(name, gw_kw)
        self.assertNotIn("poolside", " ".join(themes["goodwill_acquisition"]["note_patterns"]))

    def test_spcx_overrides_applied(self):
        themes = {t["key"]: t for t in mod.themes_for_ticker("SPCX")}
        seg_kw = " ".join(themes["segment"]["keywords"])
        gw_kw = " ".join(themes["goodwill_acquisition"]["keywords"])
        self.assertIn(r"\bstarlink\b", seg_kw)
        self.assertIn(r"\bsuper intelligence\b", seg_kw)
        self.assertIn(r"\banysphere\b", gw_kw)
        self.assertIn(r"\bcursor\b", gw_kw)
        self.assertIn(r"\bpoolside\b", gw_kw)
        self.assertIn(r"\bhugging face\b", gw_kw)
        self.assertIn(r"\bpoolside", " ".join(themes["goodwill_acquisition"]["note_patterns"]))

    def test_unknown_ticker_gets_generic(self):
        a = mod.themes_for_ticker("NVDA")
        b = mod.themes_for_ticker("")
        self.assertEqual(
            [t["keywords"] for t in a], [t["keywords"] for t in b]
        )


if __name__ == "__main__":
    unittest.main()
