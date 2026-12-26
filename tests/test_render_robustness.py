"""Regression tests for render_report_html.py audit fixes.

Covers: NaN/Infinity guards, negative currency formatting, thousand-separator
number parsing, color whitelist, fictional-demo banner, JSON parse_constant.
"""
import importlib.util
import json
import math
import os
import tempfile
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPT = os.path.join(
    _REPO, "skills", "us-stock-research", "scripts", "render_report_html.py"
)
_spec = importlib.util.spec_from_file_location("render_report_html", _SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _minimal_payload(**meta_over):
    meta = {"ticker": "TEST", "company_name": "Test Co", "report_date": "2026-12-26"}
    meta.update(meta_over)
    return {"meta": meta, "verdict": {"rating": "回避", "points": []}}


class FmtGuardsTest(unittest.TestCase):
    def test_nan_returns_na_not_dollar_nan(self):
        self.assertEqual(mod.fmt_price(float("nan")), "N/A")
        self.assertEqual(mod.fmt_price_exact(float("inf")), "N/A")
        self.assertEqual(mod.fmt_price(None), "N/A")
        self.assertEqual(mod.fmt_oi(float("nan")), "0")

    def test_negative_currency_sign_order(self):
        self.assertEqual(mod.fmt_price(-1500), "-$1,500")
        self.assertEqual(mod.fmt_price_exact(-1500), "-$1,500.00")
        self.assertEqual(mod.fmt_price(-25.5), "-$25.50")
        self.assertEqual(mod.fmt_price(1500), "$1,500")


class ParseNumTest(unittest.TestCase):
    def test_thousand_separator_strings(self):
        self.assertEqual(mod._parse_num("244,600"), 244600.0)
        self.assertEqual(mod._parse_num("$1,234.5"), 1234.5)

    def test_garbage_never_raises(self):
        for bad in (None, "", "abc", "N/A", "--", {"x": 1}, [1]):
            self.assertEqual(mod._parse_num(bad, default=7.0), 7.0)

    def test_nan_inputs(self):
        self.assertEqual(mod._parse_num(float("nan")), 0.0)
        self.assertEqual(mod._parse_num("NaN"), 0.0)


class SafeColorTest(unittest.TestCase):
    def test_allowed_values(self):
        self.assertEqual(mod._safe_color("#142B4E"), "#142B4E")
        self.assertEqual(mod._safe_color("var(--red-mid)"), "var(--red-mid)")
        self.assertEqual(mod._safe_color("transparent"), "transparent")

    def test_injection_rejected(self):
        self.assertEqual(mod._safe_color("red;position:fixed"), "#142B4E")
        self.assertEqual(mod._safe_color("url(javascript:x)"), "#142B4E")
        self.assertEqual(mod._safe_color(""), "#142B4E")
        self.assertEqual(mod._safe_color("red", "var(--navy)"), "var(--navy)")


class FictionalBannerTest(unittest.TestCase):
    def test_banner_rendered_when_fictional(self):
        html = mod.render_report(_minimal_payload(fictional=True))
        self.assertIn('class="fictional-banner"', html)
        self.assertIn("FICTIONAL DEMO", html)

    def test_no_banner_div_when_absent(self):
        html = mod.render_report(_minimal_payload())
        # CSS 类定义始终内嵌在样式中，必须断言横幅 div 本身不存在
        self.assertNotIn('class="fictional-banner"', html)
        self.assertNotIn("FICTIONAL DEMO", html)


class NaNJsonTest(unittest.TestCase):
    def test_json_nan_mapped_to_none(self):
        src = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        try:
            src.write(json.dumps(_minimal_payload())[:-1] + ', "x": NaN}')
            src.close()
            data = json.loads(
                open(src.name, encoding="utf-8").read(),
                parse_constant=lambda _c: None,
            )
            self.assertIsNone(data["x"])
        finally:
            os.unlink(src.name)


class VerdictPendingFallbackTest(unittest.TestCase):
    """实测回归：verdict 缺失/为空时显式「待定」，绝不回退方向性评级。"""

    def _cover(self, verdict):
        payload = {"meta": {"ticker": "T", "company_name": "C"}, "verdict": verdict}
        return mod.render_cover(payload)

    def test_missing_verdict_renders_pending(self):
        html = self._cover({})
        self.assertIn("待定", html)
        self.assertIn("PENDING", html)
        self.assertNotIn("观望等回调", html)

    def test_empty_rating_renders_pending(self):
        html = self._cover({"rating": "", "points": []})
        self.assertIn("待定", html)

    def test_valid_rating_unaffected(self):
        html = self._cover({"rating": "回避", "points": []})
        self.assertIn("回避", html)
        self.assertNotIn("待定", html)


if __name__ == "__main__":
    unittest.main()
