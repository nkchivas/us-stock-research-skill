#!/usr/bin/env python3
"""
US Stock Research Flagship HTML Report Generator (Zero Dependencies, Pure Python Stdlib)

Converts a structured JSON research payload into a self-contained, single-file,
editorial-grade HTML financial report featuring:
- 1260px spacious financial journal layout (warm paper canvas + deep navy/brass accents)
- Zero external CDNs, sticky ScrollSpy navigation, 3px reading progress bar, 1-click PDF print
- 4 dynamically computed native SVG charts (zero hardcoded coordinates):
  1. 5-Band Price Zones x CBOE Options OI Walls (with hover tooltips & dynamic collision guard)
  2. Quarterly Revenue Growth + Gross Margin Curve (hatched estimate bar with white badge backdrop)
  3. OCF / CapEx / FCF Cash-Flow Scissors (supports both positive and negative FCF)
  4. Wall Street Target Price Scale (auto outlier axis-break) + Rating Distribution Bar
- Dynamic rendering for 1-5 business segments, 3x2 financial quality grid, peer table,
  SEC forensic audit cards, broker ratings, 13F top holders, macro radar, equity tranche plan,
  and catalysts/redlines, with graceful degradation for missing sections.

Usage:
  python scripts/render_report_html.py input.json -o report.html
  python scripts/render_report_html.py input.json --output report.html --validate
"""

from __future__ import annotations

import argparse
import html
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------------------
# Text & Formatting Helpers
# ---------------------------------------------------------------------------

def esc(val: Any) -> str:
    if val is None:
        return ""
    return html.escape(str(val), quote=True)


def rich_text(val: Any) -> str:
    """Escape HTML safely, then render lightweight inline markup:
    - **bold** -> <strong>bold</strong>
    - {up:text} -> <strong class="up">text</strong>
    - {down:text} -> <strong class="down">text</strong>
    - {warn:text} -> <strong class="warn">text</strong>
    - {num:text} -> <strong class="num">text</strong>
    """
    if val is None:
        return ""
    s = html.escape(str(val), quote=False)
    s = re.sub(r"\{up:([^}]+)\}", r'<strong class="up">\1</strong>', s)
    s = re.sub(r"\{down:([^}]+)\}", r'<strong class="down">\1</strong>', s)
    s = re.sub(r"\{warn:([^}]+)\}", r'<strong class="warn">\1</strong>', s)
    s = re.sub(r"\{num:([^}]+)\}", r'<strong class="num">\1</strong>', s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    return s


def tone_class(tone: str | None) -> str:
    return {
        "up": "up",
        "green": "up",
        "down": "down",
        "red": "down",
        "warn": "warn",
        "amber": "warn",
    }.get((tone or "").lower(), "")


def pill_class(tone: str | None) -> str:
    return {
        "green": "pill-green",
        "up": "pill-green",
        "amber": "pill-amber",
        "warn": "pill-amber",
        "red": "pill-red",
        "down": "pill-red",
        "navy": "pill-navy",
    }.get((tone or "").lower(), "pill-navy")


def _is_finite_number(val: object) -> bool:
    """拒绝 None / NaN / Infinity —— 审计发现 nan 会一路输出 '$nan' 或静默拉歪坐标轴。"""
    if val is None:
        return False
    try:
        v = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return math.isfinite(v)


def _money(v: float, currency: str) -> str:
    """负值输出 '-$1,500' 而非 '$-1,500'。"""
    if v < 0:
        return f"-{currency}{abs(v):,.2f}"
    return f"{currency}{v:,.2f}"


_COLOR_RE = re.compile(r"^(?:#[0-9A-Fa-f]{3,8}|var\(--[A-Za-z0-9_-]+\)|none|transparent)$")


def _parse_num(val: object, default: float = 0.0) -> float:
    """容错数值解析：None / 千分位逗号字符串 / NaN / 非法值 -> default，绝不抛异常。"""
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else default
    try:
        s = str(val).replace(",", "").replace("$", "").replace("%", "").strip()
        v = float(s)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _safe_color(val: object, default: str = "#142B4E") -> str:
    """颜色值白名单：仅放行 hex / var(--*) / none / transparent。

    esc() 已挡属性突破（引号/尖括号转义），但阻止不了 'red;position:fixed'
    这类值级 CSS 注入进 style 属性；上游 JSON 不可信时这层白名单是最后防线。
    """
    s = str(val or "").strip()
    return s if _COLOR_RE.match(s) else default


def fmt_price(val: float | int | None, currency: str = "$") -> str:
    if not _is_finite_number(val):
        return "N/A"
    v = float(val)  # type: ignore[arg-type]
    if abs(v) >= 1000:
        if abs(v - round(v)) < 1e-6:
            return f"-{currency}{abs(v):,.0f}" if v < 0 else f"{currency}{v:,.0f}"
        return _money(v, currency)
    if abs(v - round(v)) < 1e-6 and abs(v) >= 20:
        return f"-{currency}{abs(v):.0f}" if v < 0 else f"{currency}{v:.0f}"
    return _money(v, currency)


def fmt_price_exact(val: float | int | None, currency: str = "$") -> str:
    if not _is_finite_number(val):
        return "N/A"
    v = float(val)  # type: ignore[arg-type]
    if abs(v) >= 10000:
        return f"-{currency}{abs(v):,.0f}" if v < 0 else f"{currency}{v:,.0f}"
    return _money(v, currency)


def fmt_oi(val: float | int | None) -> str:
    if not _is_finite_number(val):
        return "0"
    v = float(val)  # type: ignore[arg-type]
    if abs(v) >= 1e6:
        return f"{v / 1e6:.2f}M"
    if abs(v) >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{int(round(v))}"


def fmt_pct_diff(target: float, base: float) -> str:
    if not _is_finite_number(target) or not _is_finite_number(base) or base <= 0:
        return "N/A"
    pct = (target / base - 1.0) * 100.0
    sign = "+" if pct >= 0 else ""
    if abs(pct) >= 100:
        return f"{sign}{pct:.0f}%"
    return f"{sign}{pct:.1f}%"


def approx_text_px(text: str, font_px: float = 13.0) -> float:
    """Approximate visual pixel width for mixed CJK / Latin SVG labels."""
    total = 0.0
    for ch in text:
        if ord(ch) > 127:
            total += font_px * 1.02
        elif ch in "ilI.,:;!'|() ":
            total += font_px * 0.38
        elif ch in "MWmw@#%":
            total += font_px * 0.85
        else:
            total += font_px * 0.60
    return total


def nice_ceil(value: float, min_val: float = 1.0) -> float:
    v = max(float(value), min_val)
    exp = math.floor(math.log10(v))
    mag = 10 ** exp
    norm = v / mag
    for step in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        if norm <= step + 1e-9:
            return step * mag
    return 10.0 * mag


def nice_step(span: float, target_ticks: int = 5) -> float:
    if span <= 0:
        return 1.0
    raw = span / max(1, target_ticks)
    exp = math.floor(math.log10(raw))
    mag = 10 ** exp
    norm = raw / mag
    for step in (1.0, 2.0, 2.5, 5.0, 10.0):
        if norm <= step + 1e-9:
            return step * mag
    return 10.0 * mag


def fmt_axis_val(val: float, unit: str = "$B", signed: bool = False) -> str:
    if abs(val) < 1e-9:
        return "$0" if "$" in unit else "0"
    sign = "+" if (signed and val > 0) else ("-" if val < 0 else "")
    av = abs(val)
    num_s = f"{av:.0f}" if abs(av - round(av)) < 1e-6 else f"{av:.1f}"
    if unit.startswith("$"):
        return f"{sign}${num_s}{unit[1:]}"
    return f"{sign}{num_s}{unit}"


def render_placeholder(title: str, reason: str) -> str:
    return (
        '<div class="placeholder-box">'
        f'<strong>{esc(title)}</strong>'
        f'<span>{rich_text(reason)}</span>'
        '</div>'
    )


# ---------------------------------------------------------------------------
# SVG Chart 1: 5-Band Price Zones x CBOE Options OI Walls
# ---------------------------------------------------------------------------

BAND_THEMES: dict[str, dict[str, str]] = {
    "red": {
        "row_bg": "#FEF1EF",
        "row_op": "0.72",
        "card_bg": "#FFFFFF",
        "card_stroke": "rgba(192,57,43,0.32)",
        "card_sw": "1.2",
        "title_fill": "#991B1B",
        "strat_fill": "#991B1B",
    },
    "amber": {
        "row_bg": "#FEF5E6",
        "row_op": "0.72",
        "card_bg": "#FFFFFF",
        "card_stroke": "rgba(184,93,20,0.34)",
        "card_sw": "1.2",
        "title_fill": "#8A3F0A",
        "strat_fill": "#8A3F0A",
    },
    "neutral": {
        "row_bg": "#F2EFE6",
        "row_op": "1.0",
        "card_bg": "#FFFDF7",
        "card_stroke": "#B85D14",
        "card_sw": "1.6",
        "title_fill": "#0F172A",
        "strat_fill": "#B85D14",
    },
    "green": {
        "row_bg": "#EAF6EE",
        "row_op": "0.80",
        "card_bg": "#FFFFFF",
        "card_stroke": "rgba(20,83,45,0.34)",
        "card_sw": "1.4",
        "title_fill": "#14532D",
        "strat_fill": "#14532D",
    },
    "deep_green": {
        "row_bg": "#DCF1E4",
        "row_op": "0.72",
        "card_bg": "#FFFFFF",
        "card_stroke": "#1F7A47",
        "card_sw": "1.4",
        "title_fill": "#14532D",
        "strat_fill": "#14532D",
    },
}

DEFAULT_BAND_TONES = ["red", "amber", "neutral", "green", "deep_green"]


def _assign_band_index(price: float, bands: list[dict[str, Any]]) -> int:
    """Assign a price level to the closest matching band (bands ordered high->low)."""
    for idx, b in enumerate(bands):
        b_min = b.get("min_price")
        b_max = b.get("max_price")
        if b_min is not None and b_max is not None:
            if float(b_min) <= price <= float(b_max):
                return idx
    # Fallback by midpoint distance
    best_idx = 0
    best_dist = float("inf")
    for idx, b in enumerate(bands):
        b_min = b.get("min_price")
        b_max = b.get("max_price")
        if b_min is not None and b_max is not None:
            mid = (float(b_min) + float(b_max)) / 2.0
            dist = abs(price - mid)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
    return best_idx


def render_svg_price_ladder(data: dict[str, Any]) -> str:
    ladder = data.get("price_ladder") or {}
    bands = ladder.get("bands") or []
    walls = ladder.get("oi_walls") or []
    currency = (data.get("meta") or {}).get("currency", "$")
    current_price = ladder.get("current_price")
    if current_price is None:
        current_price = (data.get("meta") or {}).get("current_price")

    if not bands and not walls:
        return render_placeholder(
            "暂无 5 档价格区位与期权 OI 墙数据",
            "本次输入未包含 `price_ladder.bands` 或 CBOE 期权链数据；运行 `fetch_market_sentiment.py TICKER` 后填入即可自动绘制全景图。",
        )

    # Ensure at least 1 band exists if only walls are supplied
    if not bands:
        bands = [
            {
                "name": "价格结构与期权 OI 分布",
                "price_range": "",
                "val_anchor": "CBOE 延迟期权链实时汇总",
                "strategy": "结合下方分批计划与风控线执行",
                "tone": "neutral",
            }
        ]

    n_bands = len(bands)
    items_by_band: list[list[dict[str, Any]]] = [[] for _ in range(n_bands)]

    # Optional 52W high marker at top of band 0
    high_52w = ladder.get("high_52w")
    if high_52w is not None:
        items_by_band[0].append(
            {
                "kind": "high_52w",
                "price": float(high_52w),
                "label": ladder.get("high_52w_label")
                or f"{fmt_price_exact(high_52w, currency)} 52W高",
            }
        )

    # Optional current price marker
    if current_price is not None:
        cp_val = float(current_price)
        cp_band = ladder.get("current_price_band_index")
        if cp_band is None or not (0 <= int(cp_band) < n_bands):
            cp_band = _assign_band_index(cp_val, bands)
        else:
            cp_band = int(cp_band)
        items_by_band[cp_band].append(
            {
                "kind": "current_price",
                "price": cp_val,
                "label": ladder.get("current_price_label")
                or f"现价 {fmt_price_exact(cp_val, currency)}",
                "badge": ladder.get("current_price_badge") or "",
            }
        )

    # Distribute OI walls into bands
    max_oi = 1.0
    for w in walls:
        p_oi = _parse_num(w.get("put_oi"))
        c_oi = _parse_num(w.get("call_oi"))
        max_oi = max(max_oi, p_oi, c_oi)
        strike = _parse_num(w.get("strike"))
        b_idx = w.get("band_index")
        if b_idx is None or not (0 <= int(b_idx) < n_bands):
            b_idx = _assign_band_index(strike, bands)
        else:
            b_idx = int(b_idx)
        items_by_band[b_idx].append({"kind": "wall", "price": strike, "wall": w})

    # Sort items descending by price within each band
    kind_order = {"high_52w": 0, "wall": 1, "current_price": 2}
    for b_idx in range(n_bands):
        items_by_band[b_idx].sort(
            key=lambda it: (-it["price"], kind_order.get(it["kind"], 1))
        )

    # Compute dynamic height for every band so nothing overlaps
    band_boxes: list[dict[str, Any]] = []
    cur_y = 54.0
    row_pitch = 32.0
    for idx, b in enumerate(bands):
        n_rows = len(items_by_band[idx])
        bullets = b.get("bullets") or []
        card_lines = 2 + (1 if b.get("val_anchor") else 0) + min(2, len(bullets))
        min_card_h = 26 + card_lines * 22
        rows_need_h = (n_rows * row_pitch + 24) if n_rows > 0 else 86
        h = max(96.0, float(min_card_h), float(rows_need_h))
        band_boxes.append({"y": cur_y, "h": h, "band": b, "items": items_by_band[idx]})
        cur_y += h + 6.0

    total_h = int(math.ceil(cur_y + 6.0))
    ticker = esc((data.get("meta") or {}).get("ticker", "STOCK"))
    has_oi = len(walls) > 0

    parts: list[str] = []
    parts.append(
        f'<svg class="wide-svg" viewBox="0 0 1120 {total_h}" '
        f'xmlns="http://www.w3.org/2000/svg" role="img" '
        f'aria-label="{ticker} 5档价格区位与期权OI铁墙全景图" '
        f'style="font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
    )
    parts.append(
        """<defs>
          <linearGradient id="putGrad" x1="1" y1="0" x2="0" y2="0">
            <stop offset="0%" stop-color="#14532D"/>
            <stop offset="100%" stop-color="#278752"/>
          </linearGradient>
          <linearGradient id="callGrad" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stop-color="#991B1B"/>
            <stop offset="100%" stop-color="#D1493B"/>
          </linearGradient>
          <linearGradient id="amberGrad" x1="0" y1="0" x2="1" y2="0">
            <stop offset="0%" stop-color="#B85D14"/>
            <stop offset="100%" stop-color="#E5953A"/>
          </linearGradient>
        </defs>"""
    )

    # Header bar
    put_hdr = ladder.get("put_header") or "◀ 全周期 PUT OI 支撑铁墙（托底筹码）"
    mid_hdr = ladder.get("center_header") or "价格 / 技术锚"
    call_hdr = ladder.get("call_header") or "全周期 CALL OI 压力铁墙（上方压制） ▶"
    band_hdr = ladder.get("bands_header") or "五档战略定位与估值锚"
    parts.append('<rect x="0" y="0" width="1120" height="42" fill="#EEE9DE" rx="6"/>')
    parts.append(f'<text x="160" y="26" text-anchor="middle" font-size="13.5" font-weight="700" fill="#14532D">{esc(put_hdr)}</text>')
    parts.append(f'<text x="392" y="26" text-anchor="middle" font-size="13.5" font-weight="700" fill="#0F172A">{esc(mid_hdr)}</text>')
    parts.append(f'<text x="612" y="26" text-anchor="middle" font-size="13.5" font-weight="700" fill="#991B1B">{esc(call_hdr)}</text>')
    parts.append(f'<text x="944" y="26" text-anchor="middle" font-size="13.5" font-weight="700" fill="#142B4E">{esc(band_hdr)}</text>')

    # Draw 5 price bands & right-hand strategic cards
    for idx, box in enumerate(band_boxes):
        y = box["y"]
        h = box["h"]
        b = box["band"]
        tone = (b.get("tone") or DEFAULT_BAND_TONES[min(idx, len(DEFAULT_BAND_TONES) - 1)]).lower()
        th = BAND_THEMES.get(tone, BAND_THEMES["neutral"])

        parts.append(
            f'<rect x="8" y="{y:.1f}" width="1104" height="{h:.1f}" '
            f'fill="{th["row_bg"]}" opacity="{th["row_op"]}" rx="6"/>'
        )
        card_y = y + 6.0
        card_h = h - 12.0
        parts.append(
            f'<rect x="776" y="{card_y:.1f}" width="330" height="{card_h:.1f}" '
            f'fill="{th["card_bg"]}" stroke="{th["card_stroke"]}" '
            f'stroke-width="{th["card_sw"]}" rx="8"/>'
        )
        title_line = b.get("name", "")
        if b.get("price_range"):
            title_line = f"{title_line} · {b['price_range']}"
        ty = card_y + 24.0
        parts.append(
            f'<text x="790" y="{ty:.1f}" font-size="14" font-weight="700" fill="{th["title_fill"]}">{esc(title_line)}</text>'
        )
        ty += 22.0
        if b.get("val_anchor"):
            parts.append(
                f'<text x="790" y="{ty:.1f}" font-size="13" font-weight="600" fill="#4B5563">{esc(b["val_anchor"])}</text>'
            )
            ty += 22.0
        for bul in (b.get("bullets") or [])[:2]:
            parts.append(
                f'<text x="790" y="{ty:.1f}" font-size="13" fill="#1F2937">• {esc(bul)}</text>'
            )
            ty += 21.0
        if b.get("strategy"):
            strat_y = max(ty + 2.0, card_y + card_h - 14.0)
            parts.append(
                f'<text x="790" y="{strat_y:.1f}" font-size="13.5" font-weight="700" fill="{th["strat_fill"]}">{esc(b["strategy"])}</text>'
            )

    # Center vertical rails
    axis_bottom = total_h - 8
    parts.append(f'<line x1="316" y1="50" x2="316" y2="{axis_bottom}" stroke="rgba(15,23,42,0.18)" stroke-width="1.2"/>')
    parts.append(f'<line x1="468" y1="50" x2="468" y2="{axis_bottom}" stroke="rgba(15,23,42,0.18)" stroke-width="1.2"/>')

    if not has_oi:
        mid_y = total_h / 2.0
        parts.append(
            f'<rect x="34" y="{mid_y - 26:.1f}" width="266" height="52" fill="#FFFFFF" stroke="rgba(15,23,42,0.16)" stroke-dasharray="4 3" rx="8"/>'
        )
        parts.append(
            f'<text x="167" y="{mid_y - 4:.1f}" text-anchor="middle" font-size="13.5" font-weight="700" fill="#4B5563">暂无 CBOE Put OI 数据</text>'
        )
        parts.append(
            f'<text x="167" y="{mid_y + 16:.1f}" text-anchor="middle" font-size="12.5" fill="#6B7280">仅按价格结构带定位支撑</text>'
        )
        parts.append(
            f'<rect x="486" y="{mid_y - 26:.1f}" width="266" height="52" fill="#FFFFFF" stroke="rgba(15,23,42,0.16)" stroke-dasharray="4 3" rx="8"/>'
        )
        parts.append(
            f'<text x="619" y="{mid_y - 4:.1f}" text-anchor="middle" font-size="13.5" font-weight="700" fill="#4B5563">暂无 CBOE Call OI 数据</text>'
        )
        parts.append(
            f'<text x="619" y="{mid_y + 16:.1f}" text-anchor="middle" font-size="12.5" fill="#6B7280">仅按价格结构带定位压力</text>'
        )

    # Render items inside each band with uniform vertical distribution
    for box in band_boxes:
        items = box["items"]
        if not items:
            continue
        y0 = box["y"] + 16.0
        usable_h = box["h"] - 32.0
        count = len(items)
        for k, it in enumerate(items):
            cy = (y0 + usable_h / 2.0) if count == 1 else (y0 + usable_h * (k + 0.5) / count)
            kind = it["kind"]

            if kind == "high_52w":
                parts.append(
                    f'<line x1="322" y1="{cy:.1f}" x2="764" y2="{cy:.1f}" stroke="#C0392B" stroke-width="1.2" stroke-dasharray="4 3" opacity="0.6"/>'
                )
                parts.append(
                    f'<rect x="322" y="{cy - 12:.1f}" width="140" height="24" fill="#FFFFFF" stroke="rgba(192,57,43,0.4)" stroke-width="1" rx="5"/>'
                )
                parts.append(
                    f'<text x="392" y="{cy + 4.5:.1f}" text-anchor="middle" font-size="13" font-weight="700" fill="#991B1B">{esc(it["label"])}</text>'
                )

            elif kind == "current_price":
                parts.append(
                    f'<line x1="14" y1="{cy:.1f}" x2="770" y2="{cy:.1f}" stroke="#142B4E" stroke-width="2.2" stroke-dasharray="6 3"/>'
                )
                parts.append(
                    f'<rect x="320" y="{cy - 13.5:.1f}" width="144" height="27" fill="#142B4E" rx="5"/>'
                )
                parts.append(
                    f'<text x="392" y="{cy + 5:.1f}" text-anchor="middle" font-size="14" font-weight="800" fill="#FFFFFF">{esc(it["label"])}</text>'
                )
                if it.get("badge"):
                    bw = max(140.0, min(286.0, approx_text_px(it["badge"], 12.5) + 22.0))
                    parts.append(
                        f'<rect x="18" y="{cy - 12.5:.1f}" width="{bw:.1f}" height="25" fill="#142B4E" rx="5"/>'
                    )
                    parts.append(
                        f'<text x="{18 + bw / 2.0:.1f}" y="{cy + 4.5:.1f}" text-anchor="middle" font-size="12.5" font-weight="700" fill="#F5CE74">{esc(it["badge"])}</text>'
                    )

            elif kind == "wall":
                w = it["wall"]
                p_oi = _parse_num(w.get("put_oi"))
                c_oi = _parse_num(w.get("call_oi"))
                strike = _parse_num(w.get("strike"))
                hi = (w.get("highlight") or "").lower()
                bar_h = 23.0 if hi in ("major", "put_major", "call_major", "iron") else 20.0
                bar_y = cy - bar_h / 2.0
                tip = w.get("tip")
                if not tip:
                    tip_parts = [f"<strong>{esc(w.get('label') or fmt_price(strike, currency))}</strong>"]
                    if p_oi > 0:
                        tip_parts.append(f"Put OI: <strong>{fmt_oi(p_oi)}</strong>")
                    if c_oi > 0:
                        tip_parts.append(f"Call OI: <strong>{fmt_oi(c_oi)}</strong>")
                    tip = "<br/>".join(tip_parts)
                else:
                    tip = rich_text(tip).replace("\n", "<br/>")

                parts.append(f'<g class="hover-bar" data-tip="{esc(tip)}">')

                # Put bar (left of x=312)
                if p_oi > 0:
                    p_lbl = fmt_oi(p_oi)
                    if w.get("put_tag"):
                        p_lbl = f"{p_lbl} {w['put_tag']}"
                    lbl_w = approx_text_px(p_lbl, 13.0) + 12.0
                    avail_bar = max(36.0, 294.0 - lbl_w)
                    raw_w = (p_oi / max_oi) * 206.0
                    bw = max(24.0, min(raw_w, avail_bar))
                    bx = 312.0 - bw
                    if hi in ("iron", "put_iron"):
                        p_fill = "#0C351C"
                        p_txt = "#0C351C"
                        p_fw = "800"
                    elif hi in ("major", "put_major"):
                        p_fill = "#14532D"
                        p_txt = "#14532D"
                        p_fw = "800"
                    elif c_oi > 0:
                        p_fill = "#529972"
                        p_txt = "#14532D"
                        p_fw = "600"
                    else:
                        p_fill = "url(#putGrad)"
                        p_txt = "#14532D"
                        p_fw = "700"
                    parts.append(
                        f'<rect x="{bx:.1f}" y="{bar_y:.1f}" width="{bw:.1f}" height="{bar_h:.1f}" fill="{p_fill}" rx="3.5"/>'
                    )
                    parts.append(
                        f'<text x="{bx - 7.0:.1f}" y="{cy + 4.5:.1f}" text-anchor="end" font-size="13" font-weight="{p_fw}" fill="{p_txt}">{esc(p_lbl)}</text>'
                    )

                # Call bar (right of x=472)
                if c_oi > 0:
                    c_lbl = fmt_oi(c_oi)
                    if w.get("call_tag"):
                        c_lbl = f"{c_lbl} {w['call_tag']}"
                    lbl_w = approx_text_px(c_lbl, 13.0) + 12.0
                    avail_bar = max(36.0, 294.0 - lbl_w)
                    raw_w = (c_oi / max_oi) * 212.0
                    bw = max(24.0, min(raw_w, avail_bar))
                    if hi in ("major", "call_major", "iron"):
                        c_fill = "url(#callGrad)"
                        c_txt = "#991B1B"
                        c_fw = "800"
                    elif p_oi > 0:
                        c_fill = "#CE8A45"
                        c_txt = "#8A3F0A"
                        c_fw = "600"
                    else:
                        c_fill = "url(#amberGrad)"
                        c_txt = "#8A3F0A"
                        c_fw = "700"
                    parts.append(
                        f'<rect x="472" y="{bar_y:.1f}" width="{bw:.1f}" height="{bar_h:.1f}" fill="{c_fill}" rx="3.5"/>'
                    )
                    parts.append(
                        f'<text x="{472.0 + bw + 7.0:.1f}" y="{cy + 4.5:.1f}" font-size="13" font-weight="{c_fw}" fill="{c_txt}">{esc(c_lbl)}</text>'
                    )

                parts.append("</g>")

                # Center anchor label
                center_lbl = w.get("label") or fmt_price(strike, currency)
                if hi in ("major", "call_major"):
                    c_color = "#991B1B"
                    c_fw = "800"
                    c_fs = "13.5"
                elif hi in ("iron", "put_iron", "put_major"):
                    c_color = "#14532D"
                    c_fw = "800"
                    c_fs = "13.5"
                else:
                    c_color = "#1F2937"
                    c_fw = "700"
                    c_fs = "13"
                parts.append(
                    f'<text x="392" y="{cy + 4.5:.1f}" text-anchor="middle" font-size="{c_fs}" font-weight="{c_fw}" fill="{c_color}">{esc(center_lbl)}</text>'
                )

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# SVG Chart 2: Quarterly Revenue Explosion + Gross Margin Curve
# ---------------------------------------------------------------------------

def render_svg_revenue_margin(data: dict[str, Any]) -> str:
    fin = data.get("financials") or {}
    quarters = fin.get("quarterly_revenue_margin") or []
    if not quarters:
        return render_placeholder(
            "暂无季度营收与毛利率序列数据",
            "填入 `financials.quarterly_revenue_margin`（3–8 个季度）即可自动生成双轴营收与毛利率曲线图。",
        )

    unit = fin.get("revenue_unit", "$B")
    n = len(quarters)
    revs = [max(0.0, float(q.get("revenue") or 0.0)) for q in quarters]
    max_rev = max(revs) if revs else 1.0
    y_rev_max = nice_ceil(max_rev * 1.15, min_val=0.5)
    rev_ticks = 5

    gms = [q.get("gross_margin_pct") for q in quarters if q.get("gross_margin_pct") is not None]
    has_gm = len(gms) > 0
    if has_gm:
        gm_min_raw = min(float(x) for x in gms)
        gm_max_raw = max(float(x) for x in gms)
        gm_step = nice_step(max(12.0, (gm_max_raw - gm_min_raw) * 1.35), 3)
        gm_floor = max(0.0, math.floor((gm_min_raw - gm_step * 0.8) / gm_step) * gm_step)
        gm_ceil = min(100.0, math.ceil((gm_max_raw + gm_step * 0.7) / gm_step) * gm_step)
        if gm_ceil - gm_floor < 10.0:
            gm_floor = max(0.0, gm_floor - 5.0)
            gm_ceil = min(100.0, gm_ceil + 5.0)
    else:
        gm_floor, gm_ceil = 0.0, 100.0

    plot_left = 80.0
    plot_right = 1030.0
    plot_top = 44.0
    plot_bottom = 300.0
    plot_h = plot_bottom - plot_top

    slot_w = (plot_right - plot_left) / max(1, n)
    bar_w = min(106.0, max(54.0, slot_w * 0.56))

    bar_palette = ["#9BB0CC", "#7C98BF", "#5B7EAA", "#46699B", "#2D5184"]
    ticker = esc((data.get("meta") or {}).get("ticker", "STOCK"))

    parts: list[str] = []
    parts.append(
        f'<svg class="med-svg" viewBox="0 0 1120 374" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{ticker} 季度营收与毛利率曲线" '
        f'style="font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
    )
    parts.append(
        """<defs>
          <linearGradient id="revBar" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#142B4E"/>
            <stop offset="100%" stop-color="#2D5184"/>
          </linearGradient>
          <pattern id="hatchEst" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="8" stroke="#B6C4D8" stroke-width="1.3"/>
          </pattern>
        </defs>"""
    )

    # Horizontal gridlines & left Y-axis (Revenue)
    for i in range(rev_ticks + 1):
        frac = i / rev_ticks
        gy = plot_bottom - frac * plot_h
        val = frac * y_rev_max
        stroke = "rgba(15,23,42,0.28)" if i == 0 else "rgba(15,23,42,0.09)"
        dash = "" if i == 0 else ' stroke-dasharray="4 4"'
        sw = "1.3" if i == 0 else "1"
        parts.append(f'<line x1="{plot_left:.0f}" y1="{gy:.1f}" x2="{plot_right:.0f}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        parts.append(
            f'<text x="{plot_left - 12:.0f}" y="{gy + 5:.1f}" text-anchor="end" font-size="13.5" font-weight="600" fill="#4B5563">{esc(fmt_axis_val(val, unit))}</text>'
        )

    # Right Y-axis (Gross Margin %)
    if has_gm:
        for i in range(4):
            frac = i / 3.0
            gy = plot_bottom - frac * plot_h
            gval = gm_floor + frac * (gm_ceil - gm_floor)
            lbl = f"{gval:.0f}%" if abs(gval - round(gval)) < 0.05 else f"{gval:.1f}%"
            parts.append(
                f'<text x="{plot_right + 12:.0f}" y="{gy + 5:.1f}" font-size="13.5" font-weight="700" fill="#8F6A20">{esc(lbl)}</text>'
            )

    # Compute bar geometry & GM point coordinates
    centers: list[float] = []
    bar_tops: list[float] = []
    gm_points: list[tuple[int, float, float, float]] = []

    actual_indices = [i for i, q in enumerate(quarters) if not q.get("is_estimate")]
    last_actual_idx = actual_indices[-1] if actual_indices else -1

    for i, q in enumerate(quarters):
        cx = plot_left + slot_w * (i + 0.5)
        centers.append(cx)
        rev = max(0.0, float(q.get("revenue") or 0.0))
        bh = max(4.0, (rev / y_rev_max) * plot_h) if rev > 0 else 0.0
        by = plot_bottom - bh
        bar_tops.append(by)
        bx = cx - bar_w / 2.0
        is_est = bool(q.get("is_estimate"))

        rev_str = q.get("revenue_label") or (
            f"${rev:.2f}{unit[1:]}" if unit.startswith("$") else f"{rev:.2f}{unit}"
        )
        tip = q.get("tooltip")
        if not tip:
            gm_txt = f" · 毛利率 {q['gross_margin_pct']:.1f}%" if q.get("gross_margin_pct") is not None else ""
            eps_txt = f" · {q['eps_label']}" if q.get("eps_label") else ""
            tip = f"<strong>{esc(q.get('period', ''))}</strong><br/>营收 {esc(rev_str)}{gm_txt}{eps_txt}"
        else:
            tip = rich_text(tip).replace("\n", "<br/>")

        parts.append(f'<g class="hover-bar" data-tip="{esc(tip)}">')
        if is_est:
            parts.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
                f'fill="#EDF2F9" stroke="#142B4E" stroke-width="2" stroke-dasharray="6 4" rx="5"/>'
            )
            parts.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="url(#hatchEst)" rx="5"/>'
            )
            parts.append(
                f'<text x="{cx:.1f}" y="{max(22.0, by - 10.0):.1f}" text-anchor="middle" font-size="15.5" font-weight="800" fill="#142B4E">{esc(rev_str)}</text>'
            )
            # Pure white rounded backdrop badge inside estimate bar
            b_top_txt = q.get("estimate_badge_top") or "共识预期"
            b_sub_txt = q.get("estimate_badge_sub") or ""
            badge_w = min(bar_w - 10.0, max(80.0, approx_text_px(max(b_top_txt, b_sub_txt, key=len), 13.0) + 16.0))
            badge_h = 52.0 if b_sub_txt else 30.0
            if bh >= badge_h + 18.0:
                badge_y = by + (bh - badge_h) / 2.0
                parts.append(
                    f'<rect x="{cx - badge_w / 2.0:.1f}" y="{badge_y:.1f}" width="{badge_w:.1f}" height="{badge_h:.1f}" '
                    f'fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.2" rx="7"/>'
                )
                if b_sub_txt:
                    parts.append(
                        f'<text x="{cx:.1f}" y="{badge_y + 22:.1f}" text-anchor="middle" font-size="13.5" font-weight="800" fill="#142B4E">{esc(b_top_txt)}</text>'
                    )
                    parts.append(
                        f'<text x="{cx:.1f}" y="{badge_y + 42:.1f}" text-anchor="middle" font-size="13" font-weight="700" fill="#4B5563">{esc(b_sub_txt)}</text>'
                    )
                else:
                    parts.append(
                        f'<text x="{cx:.1f}" y="{badge_y + 20:.1f}" text-anchor="middle" font-size="13.5" font-weight="800" fill="#142B4E">{esc(b_top_txt)}</text>'
                    )
        else:
            if i == last_actual_idx:
                fill = "url(#revBar)"
                txt_fill = "#142B4E"
            else:
                p_idx = min(len(bar_palette) - 1, int(i * len(bar_palette) / max(1, len(actual_indices))))
                fill = bar_palette[p_idx]
                txt_fill = "#1F2937" if p_idx < 2 else "#142B4E"
            parts.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="{fill}" rx="5"/>'
            )
            parts.append(
                f'<text x="{cx:.1f}" y="{max(22.0, by - 9.0):.1f}" text-anchor="middle" font-size="15" font-weight="800" fill="{txt_fill}">{esc(rev_str)}</text>'
            )
        parts.append("</g>")

        if q.get("gross_margin_pct") is not None:
            gm_v = float(q["gross_margin_pct"])
            gm_y = plot_bottom - ((gm_v - gm_floor) / max(1e-6, gm_ceil - gm_floor)) * plot_h
            gm_y = max(plot_top + 10.0, min(plot_bottom - 14.0, gm_y))
            gm_points.append((i, cx, gm_y, gm_v))

        # X-axis quarter period & bottom EPS sub-label
        p_fw = "800" if (i == last_actual_idx or is_est) else "700"
        p_fill = "#142B4E" if is_est else ("#0F172A" if i == last_actual_idx else "#1F2937")
        parts.append(
            f'<text x="{cx:.1f}" y="326" text-anchor="middle" font-size="14" font-weight="{p_fw}" fill="{p_fill}">{esc(q.get("period", ""))}</text>'
        )
        if q.get("eps_label"):
            e_tone = (q.get("eps_tone") or "").lower()
            e_fill = {"up": "#14532D", "green": "#14532D", "down": "#991B1B", "red": "#991B1B", "navy": "#142B4E"}.get(e_tone, "#6B7280")
            e_fw = "800" if e_tone in ("up", "green") else "700"
            parts.append(
                f'<text x="{cx:.1f}" y="352" text-anchor="middle" font-size="13" font-weight="{e_fw}" fill="{e_fill}">{esc(q["eps_label"])}</text>'
            )

    # Gross Margin polyline & collision-free pill badges
    if gm_points:
        if len(gm_points) >= 2:
            pts_str = " ".join(f"{cx:.1f},{gy:.1f}" for _, cx, gy, _ in gm_points)
            parts.append(
                f'<polyline points="{pts_str}" fill="none" stroke="#B85D14" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>'
            )
        for idx_pt, (q_idx, cx, gy, gm_v) in enumerate(gm_points):
            is_last = idx_pt == len(gm_points) - 1
            if is_last:
                parts.append(f'<circle cx="{cx:.1f}" cy="{gy:.1f}" r="6" fill="#B85D14" stroke="#FFFFFF" stroke-width="2"/>')
            else:
                parts.append(f'<circle cx="{cx:.1f}" cy="{gy:.1f}" r="5.5" fill="#FFFFFF" stroke="#B85D14" stroke-width="2.8"/>')

            lbl = f"毛利率 {gm_v:.1f}%" if is_last else f"{gm_v:.1f}%"
            pw = max(70.0, approx_text_px(lbl, 13.5) + 18.0)
            ph = 24.0
            # Default place pill above dot; check collision with revenue text at bar_tops[q_idx] - 9
            pill_y = gy - 35.0
            rev_lbl_y = max(22.0, bar_tops[q_idx] - 9.0)
            if pill_y < 10.0 or (abs((pill_y + ph / 2.0) - (rev_lbl_y - 6.0)) < 24.0):
                # Try placing below the dot if there is room above bottom axis
                alt_y = gy + 12.0
                if alt_y + ph < plot_bottom - 6.0 and abs((alt_y + ph / 2.0) - (rev_lbl_y - 6.0)) >= 20.0:
                    pill_y = alt_y
                else:
                    # Push further up safely
                    pill_y = max(8.0, min(gy - 35.0, rev_lbl_y - ph - 18.0))

            stroke = "#B85D14" if is_last else "rgba(184,93,20,0.32)"
            sw = "1.2" if is_last else "1"
            fw = "800" if is_last else "700"
            parts.append(
                f'<rect x="{cx - pw / 2.0:.1f}" y="{pill_y:.1f}" width="{pw:.1f}" height="{ph:.1f}" '
                f'fill="#FEF5E6" stroke="{stroke}" stroke-width="{sw}" rx="5"/>'
            )
            parts.append(
                f'<text x="{cx:.1f}" y="{pill_y + 16.5:.1f}" text-anchor="middle" font-size="13.5" font-weight="{fw}" fill="#8A3F0A">{esc(lbl)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# SVG Chart 3: OCF vs CapEx / FCF Cash-Flow Scissors (Positive & Negative FCF)
# ---------------------------------------------------------------------------

def render_svg_cashflow_scissors(data: dict[str, Any]) -> str:
    fin = data.get("financials") or {}
    quarters = fin.get("cashflow_quarters") or []
    if not quarters:
        return render_placeholder(
            "暂无季度现金流（OCF / CapEx / FCF）数据",
            "填入 `financials.cashflow_quarters` 后将自动绘制经营现金流、资本开支与自由现金流剪刀差图。",
        )

    unit = fin.get("cashflow_unit", "$B")
    n = len(quarters)
    all_vals: list[float] = [0.0]
    for q in quarters:
        for k in ("ocf", "capex", "fcf"):
            v = q.get(k)
            if v is not None:
                all_vals.append(float(v))

    raw_max = max(all_vals)
    raw_min = min(all_vals)
    # Guarantee breathing room for value labels above positive bars and below negative bars
    pos_ceil = nice_ceil(raw_max * 1.25, min_val=0.5) if raw_max > 0 else 0.0
    neg_floor = -nice_ceil(abs(raw_min) * 1.25, min_val=0.5) if raw_min < 0 else 0.0
    if pos_ceil == 0.0 and neg_floor == 0.0:
        pos_ceil = 1.0

    # Align tick step across both positive and negative ranges
    span = pos_ceil - neg_floor
    step = nice_step(span, 4)
    y_max = math.ceil(pos_ceil / step) * step if pos_ceil > 0 else 0.0
    y_min = math.floor(neg_floor / step) * step if neg_floor < 0 else 0.0
    total_span = max(1e-6, y_max - y_min)

    plot_left = 86.0
    plot_right = 1076.0
    plot_top = 56.0
    plot_bottom = 286.0
    plot_h = plot_bottom - plot_top

    def val_to_y(v: float) -> float:
        return plot_top + ((y_max - v) / total_span) * plot_h

    y_zero = val_to_y(0.0)
    ticker = esc((data.get("meta") or {}).get("ticker", "STOCK"))

    parts: list[str] = []
    parts.append(
        f'<svg class="med-svg" viewBox="0 0 1120 362" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{ticker} OCF与CapEx和FCF现金流剪刀差" '
        f'style="font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
    )

    # Legend
    parts.append('<rect x="86" y="10" width="14" height="14" fill="#14532D" rx="3"/>')
    parts.append('<text x="108" y="22" font-size="13.5" font-weight="700" fill="#1F2937">经营现金流 OCF</text>')
    parts.append('<rect x="252" y="10" width="14" height="14" fill="#991B1B" rx="3"/>')
    parts.append('<text x="274" y="22" font-size="13.5" font-weight="700" fill="#1F2937">资本开支 CapEx</text>')
    parts.append('<rect x="424" y="10" width="14" height="14" fill="#D47B1B" rx="3"/>')
    parts.append('<text x="446" y="22" font-size="13.5" font-weight="700" fill="#1F2937">自由现金流 FCF</text>')

    # Horizontal grid ticks
    tick_val = y_min
    while tick_val <= y_max + step * 0.01:
        gy = val_to_y(tick_val)
        is_zero = abs(tick_val) < 1e-6
        stroke = "rgba(15,23,42,0.42)" if is_zero else "rgba(15,23,42,0.09)"
        dash = "" if is_zero else ' stroke-dasharray="4 4"'
        sw = "1.5" if is_zero else "1"
        t_fill = "#0F172A" if is_zero else ("#14532D" if tick_val > 0 else "#991B1B")
        parts.append(f'<line x1="{plot_left:.0f}" y1="{gy:.1f}" x2="{plot_right:.0f}" y2="{gy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        parts.append(
            f'<text x="{plot_left - 12:.0f}" y="{gy + 5:.1f}" text-anchor="end" font-size="13.5" font-weight="700" fill="{t_fill}">{esc(fmt_axis_val(tick_val, unit, signed=True))}</text>'
        )
        tick_val += step

    # Quarter bar groups
    slot_w = (plot_right - plot_left) / max(1, n)
    bar_gap = min(14.0, max(8.0, slot_w * 0.06))
    bar_w = min(48.0, max(28.0, (slot_w * 0.72 - 2 * bar_gap) / 3.0))
    group_w = 3 * bar_w + 2 * bar_gap

    for i, q in enumerate(quarters):
        cx = plot_left + slot_w * (i + 0.5)
        gx0 = cx - group_w / 2.0
        is_last = (i == n - 1) or bool(q.get("highlight"))
        ocf = float(q.get("ocf") or 0.0)
        capex = float(q.get("capex") or 0.0)
        fcf = float(q.get("fcf") or 0.0)

        tip = q.get("tooltip")
        if not tip:
            tip = (
                f"<strong>{esc(q.get('period', ''))}</strong><br/>"
                f"OCF {fmt_axis_val(ocf, unit, True)} ｜ "
                f"CapEx {fmt_axis_val(capex, unit, True)} ｜ "
                f"FCF {fmt_axis_val(fcf, unit, True)}"
            )
        else:
            tip = rich_text(tip).replace("\n", "<br/>")

        series = [
            (ocf, "#14532D" if is_last else "#1F7A47", "#14532D"),
            (capex, "#991B1B" if is_last else "#C0392B", "#991B1B"),
            (fcf, "#B85D14" if is_last else "#D47B1B", "#8A3F0A"),
        ]

        parts.append(f'<g class="hover-bar" data-tip="{esc(tip)}">')
        prev_lbl_pos: tuple[float, float] | None = None
        for s_idx, (val, b_fill, t_fill) in enumerate(series):
            bx = gx0 + s_idx * (bar_w + bar_gap)
            bcx = bx + bar_w / 2.0
            vy = val_to_y(val)
            if val >= 0:
                by = vy
                bh = max(3.0, y_zero - vy) if val > 0 else 2.0
                ly = max(44.0, by - 9.0)
            else:
                by = y_zero
                bh = max(3.0, vy - y_zero)
                ly = min(312.0, by + bh + 18.0)

            # Anti-collision nudge if adjacent bar labels are vertically nearly identical & horizontally tight
            if prev_lbl_pos is not None:
                px, py = prev_lbl_pos
                if abs(bcx - px) < 54.0 and abs(ly - py) < 14.0:
                    if val >= 0:
                        ly = max(42.0, ly - 15.0)
                    else:
                        ly = min(314.0, ly + 15.0)
            prev_lbl_pos = (bcx, ly)

            val_str = f"{val:+.2f}" if abs(val) < 100 else f"{val:+.1f}"
            fw = "800" if is_last else "700"
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="{b_fill}" rx="4"/>')
            parts.append(f'<text x="{bcx:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="13.5" font-weight="{fw}" fill="{t_fill}">{esc(val_str)}</text>')

        p_fw = "800" if is_last else "700"
        p_fill = "#0F172A" if is_last else "#1F2937"
        parts.append(
            f'<text x="{cx:.1f}" y="344" text-anchor="middle" font-size="14.5" font-weight="{p_fw}" fill="{p_fill}">{esc(q.get("period", ""))}</text>'
        )
        parts.append("</g>")

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# SVG Chart 4: Wall Street Target Price Scale + Rating Distribution Bar
# ---------------------------------------------------------------------------

def render_svg_consensus_scale(data: dict[str, Any]) -> str:
    cons = data.get("consensus") or {}
    t_low = cons.get("target_low")
    t_high = cons.get("target_high")
    t_mean = cons.get("target_mean")
    t_med = cons.get("target_median")
    curr = cons.get("current_price")
    if curr is None:
        curr = (data.get("meta") or {}).get("current_price")
    ratings = cons.get("ratings") or {}

    if t_low is None and t_high is None and t_mean is None and not ratings:
        return render_placeholder(
            "暂无卖方一致目标价与机构评级数据",
            "运行 `fetch_consensus_holdings.py TICKER` 并将结果填入 `consensus` 节点后即可自动绘制目标价刻度与评级分布条。",
        )

    currency = (data.get("meta") or {}).get("currency", "$")
    ticker = esc((data.get("meta") or {}).get("ticker", "STOCK"))

    parts: list[str] = []
    has_scale = (t_low is not None and t_high is not None and curr is not None)
    has_ratings = sum(
        int(ratings.get(k) or 0)
        for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
    ) > 0
    svg_h = 268 if (has_scale and has_ratings) else (174 if has_scale else 108)

    parts.append(
        f'<svg class="med-svg" viewBox="0 0 1120 {svg_h}" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{ticker} 卖方一致目标价刻度与评级分布" '
        f'style="font-family:\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
    )

    if has_scale:
        low_v = float(t_low)
        high_v = float(t_high)
        curr_v = float(curr)
        mean_v = float(t_mean) if t_mean is not None else (low_v + high_v) / 2.0
        med_v = float(t_med) if t_med is not None else mean_v
        hi_target = cons.get("highlight_target") or {}
        hi_price = float(hi_target["price"]) if hi_target.get("price") is not None else None

        scale_min = min(low_v, curr_v)
        scale_max = max(high_v, curr_v)
        if abs(scale_max - scale_min) < 1e-6:
            scale_max = scale_min + 10.0

        # Decide whether an outlier axis-break is helpful
        core_upper = max(mean_v, med_v, curr_v, hi_price or mean_v)
        use_break = (high_v - scale_min) > 2.15 * max(1.0, (core_upper - scale_min)) and high_v > core_upper * 1.45

        x_left = 64.0
        x_right = 1046.0
        if use_break:
            x_core_end = 820.0
            core_max = max(core_upper * 1.08, mean_v * 1.18)

            def price_to_x(p: float) -> float:
                if p >= high_v - 1e-6:
                    return x_right
                if p <= core_max:
                    return x_left + ((p - scale_min) / max(1e-6, core_max - scale_min)) * (x_core_end - x_left)
                return 910.0 + ((p - core_max) / max(1e-6, high_v - core_max)) * (x_right - 910.0)
        else:
            def price_to_x(p: float) -> float:
                return x_left + ((p - scale_min) / max(1e-6, scale_max - scale_min)) * (x_right - x_left)

        x_low = price_to_x(low_v)
        x_curr = price_to_x(curr_v)
        x_med = price_to_x(med_v)
        x_mean = price_to_x(mean_v)
        x_high = price_to_x(high_v)

        # Base track & core active range highlight
        parts.append(f'<rect x="{x_left:.1f}" y="92" width="{x_right - x_left:.1f}" height="14" fill="#E6E1D6" rx="7"/>')
        band_x1 = min(x_curr, x_med, x_mean)
        band_x2 = max(x_curr, x_med, x_mean, price_to_x(hi_price) if hi_price else x_mean)
        parts.append(f'<rect x="{band_x1:.1f}" y="92" width="{max(16.0, band_x2 - band_x1):.1f}" height="14" fill="#C4D7EC" rx="7"/>')
        if use_break:
            parts.append('<line x1="874" y1="88" x2="884" y2="110" stroke="#FAF8F3" stroke-width="5"/>')
            parts.append('<line x1="886" y1="88" x2="896" y2="110" stroke="#FAF8F3" stroke-width="5"/>')

        # Bottom markers (Low, Median, optional Highlight Target, High) with anti-collision label adjustment
        bottom_nodes: list[dict[str, Any]] = [
            {
                "x": x_low,
                "r": 7.0,
                "dot_fill": "#991B1B",
                "stroke": "",
                "val": fmt_price(low_v, currency),
                "sub": f"最低 ({fmt_pct_diff(low_v, curr_v)})",
                "val_fill": "#991B1B",
                "sub_fill": "#4B5563",
            },
            {
                "x": x_med,
                "r": 8.0,
                "dot_fill": "#1F7A47",
                "stroke": ' stroke="#FFFFFF" stroke-width="2"',
                "val": fmt_price_exact(med_v, currency),
                "sub": f"中位 ({fmt_pct_diff(med_v, curr_v)})",
                "val_fill": "#14532D",
                "sub_fill": "#14532D",
            },
        ]
        if hi_price is not None and hi_target.get("label"):
            bottom_nodes.append(
                {
                    "x": price_to_x(hi_price),
                    "r": 6.5,
                    "dot_fill": "#8F6A20",
                    "stroke": "",
                    "val": fmt_price(hi_price, currency),
                    "sub": str(hi_target["label"]),
                    "val_fill": "#8A3F0A",
                    "sub_fill": "#4B5563",
                }
            )
        bottom_nodes.append(
            {
                "x": x_high,
                "r": 7.0,
                "dot_fill": "#142B4E",
                "stroke": "",
                "val": fmt_price(high_v, currency),
                "sub": f"最高 ({fmt_pct_diff(high_v, curr_v)})",
                "val_fill": "#142B4E",
                "sub_fill": "#4B5563",
            }
        )
        bottom_nodes.sort(key=lambda d: d["x"])
        # Push overlapping bottom text labels gently apart while keeping dots at exact price x
        min_gap = 108.0
        for idx_n, node in enumerate(bottom_nodes):
            node["lx"] = max(58.0, min(1056.0, node["x"]))
            if idx_n > 0 and node["lx"] - bottom_nodes[idx_n - 1]["lx"] < min_gap:
                node["lx"] = min(1056.0, bottom_nodes[idx_n - 1]["lx"] + min_gap)
        for idx_n in range(len(bottom_nodes) - 2, -1, -1):
            if bottom_nodes[idx_n + 1]["lx"] - bottom_nodes[idx_n]["lx"] < min_gap:
                bottom_nodes[idx_n]["lx"] = max(58.0, bottom_nodes[idx_n + 1]["lx"] - min_gap)

        for node in bottom_nodes:
            parts.append(f'<circle cx="{node["x"]:.1f}" cy="99" r="{node["r"]:.1f}" fill="{node["dot_fill"]}"{node["stroke"]}/>')
            if abs(node["lx"] - node["x"]) > 10.0:
                parts.append(
                    f'<line x1="{node["x"]:.1f}" y1="108" x2="{node["lx"]:.1f}" y2="117" stroke="rgba(15,23,42,0.22)" stroke-width="1"/>'
                )
            parts.append(
                f'<text x="{node["lx"]:.1f}" y="132" text-anchor="middle" font-size="14.5" font-weight="800" fill="{node["val_fill"]}">{esc(node["val"])}</text>'
            )
            parts.append(
                f'<text x="{node["lx"]:.1f}" y="152" text-anchor="middle" font-size="13" font-weight="700" fill="{node["sub_fill"]}">{esc(node["sub"])}</text>'
            )

        # Top callout pills: Current Price & Mean Target (with anti-collision horizontal separation)
        curr_lbl = f"现价 {fmt_price_exact(curr_v, currency)}"
        mean_lbl = f"均值 {fmt_price_exact(mean_v, currency)} ({fmt_pct_diff(mean_v, curr_v)})"
        curr_w = max(132.0, approx_text_px(curr_lbl, 14.0) + 22.0)
        mean_w = max(196.0, approx_text_px(mean_lbl, 14.0) + 24.0)

        curr_box_cx = max(curr_w / 2.0 + 16.0, min(1104.0 - curr_w / 2.0, x_curr))
        mean_box_cx = max(mean_w / 2.0 + 16.0, min(1104.0 - mean_w / 2.0, x_mean))
        need_dist = (curr_w + mean_w) / 2.0 + 16.0
        if abs(mean_box_cx - curr_box_cx) < need_dist:
            mid_cx = (curr_box_cx + mean_box_cx) / 2.0
            if x_curr <= x_mean:
                curr_box_cx = max(curr_w / 2.0 + 16.0, mid_cx - need_dist / 2.0)
                mean_box_cx = min(1104.0 - mean_w / 2.0, curr_box_cx + need_dist)
            else:
                mean_box_cx = max(mean_w / 2.0 + 16.0, mid_cx - need_dist / 2.0)
                curr_box_cx = min(1104.0 - curr_w / 2.0, mean_box_cx + need_dist)

        # Current price stem & box
        parts.append(f'<line x1="{x_curr:.1f}" y1="54" x2="{x_curr:.1f}" y2="120" stroke="#0F172A" stroke-width="2.5" stroke-dasharray="4 3"/>')
        parts.append(f'<rect x="{curr_box_cx - curr_w / 2.0:.1f}" y="24" width="{curr_w:.1f}" height="30" fill="#0F172A" rx="6"/>')
        parts.append(f'<text x="{curr_box_cx:.1f}" y="44" text-anchor="middle" font-size="14" font-weight="800" fill="#FFFFFF">{esc(curr_lbl)}</text>')

        # Mean target stem, dot & box
        parts.append(f'<line x1="{x_mean:.1f}" y1="54" x2="{x_mean:.1f}" y2="91" stroke="#142B4E" stroke-width="2"/>')
        parts.append(f'<circle cx="{x_mean:.1f}" cy="99" r="8.5" fill="#142B4E" stroke="#FFFFFF" stroke-width="2"/>')
        parts.append(f'<rect x="{mean_box_cx - mean_w / 2.0:.1f}" y="24" width="{mean_w:.1f}" height="30" fill="#142B4E" rx="6"/>')
        parts.append(f'<text x="{mean_box_cx:.1f}" y="44" text-anchor="middle" font-size="14" font-weight="800" fill="#F5CE74">{esc(mean_lbl)}</text>')

    # Rating Distribution Bar
    if has_ratings:
        sb = int(ratings.get("strong_buy") or 0)
        b = int(ratings.get("buy") or 0)
        h = int(ratings.get("hold") or 0)
        s = int(ratings.get("sell") or 0) + int(ratings.get("strong_sell") or 0)
        tot = sb + b + h + s
        buy_pct = (sb + b) / tot * 100.0 if tot > 0 else 0.0

        y_off = 176 if has_scale else 12
        if has_scale:
            parts.append(f'<line x1="20" y1="{y_off}" x2="1100" y2="{y_off}" stroke="rgba(15,23,42,0.12)" stroke-width="1.2"/>')

        score_desc = ratings.get("summary_label") or f"{tot} 家机构评级分布（买入占比 {buy_pct:.1f}%）"
        parts.append(f'<text x="20" y="{y_off + 28}" font-size="14.5" font-weight="700" fill="#0F172A">{esc(score_desc)}</text>')

        buckets = [
            ("强力买入", "强买", sb, "#104425"),
            ("买入 Buy", "买入", b, "#1F7A47"),
            ("持有", "持有", h, "#D47B1B"),
            ("卖出", "卖", s, "#C0392B"),
        ]
        active_buckets = [bk for bk in buckets if bk[2] > 0]
        gap = 4.0
        usable_w = 1080.0 - gap * max(0, len(active_buckets) - 1)
        cur_x = 20.0
        bar_y = y_off + 42

        for full_name, short_name, cnt, color in active_buckets:
            seg_w = max(24.0, (cnt / tot) * usable_w)
            # Keep total within x=1100
            if cur_x + seg_w > 1100.0:
                seg_w = max(12.0, 1100.0 - cur_x)
            pct = cnt / tot * 100.0
            tip = f"<strong>{full_name}</strong>: {cnt} 家 ({pct:.1f}%)"
            parts.append(f'<g class="hover-bar" data-tip="{esc(tip)}">')
            parts.append(f'<rect x="{cur_x:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="36" fill="{color}" rx="5"/>')

            if seg_w >= 175.0:
                lbl = f"{full_name} · {cnt} 家 ({pct:.1f}%)"
                fs = "13.5"
            elif seg_w >= 96.0:
                lbl = f"{short_name} · {cnt} 家"
                fs = "13.5"
            elif seg_w >= 50.0:
                lbl = f"{short_name} {cnt}"
                fs = "13"
            else:
                lbl = ""
                fs = "13"

            if lbl:
                parts.append(
                    f'<text x="{cur_x + seg_w / 2.0:.1f}" y="{bar_y + 23}" text-anchor="middle" font-size="{fs}" font-weight="700" fill="#FFFFFF">{esc(lbl)}</text>'
                )
            parts.append("</g>")
            cur_x += seg_w + gap

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Section Renderers
# ---------------------------------------------------------------------------

VERDICT_STYLES: dict[str, dict[str, Any]] = {
    "适合分批建仓": {
        "en": "ACCUMULATE IN TRANCHES",
        "step_idx": 0,
        "panel_bg": "linear-gradient(160deg, #F9FFFB 0%, #E8F6ED 100%)",
        "panel_border": "var(--green-border)",
        "seal_bg": "var(--green)",
        "seal_shadow": "rgba(20, 83, 45, 0.24)",
        "label_color": "var(--green)",
        "active_bg": "var(--green-soft)",
        "active_border": "var(--green-mid)",
        "active_color": "var(--green)",
        "line_border": "rgba(20, 83, 45, 0.18)",
    },
    "观望等回调": {
        "en": "WAIT FOR PULLBACK",
        "step_idx": 1,
        "panel_bg": "linear-gradient(160deg, #FFFEFA 0%, #FDF4E3 100%)",
        "panel_border": "var(--amber-border)",
        "seal_bg": "var(--amber)",
        "seal_shadow": "rgba(138, 63, 10, 0.22)",
        "label_color": "var(--amber)",
        "active_bg": "var(--amber-soft)",
        "active_border": "var(--amber-mid)",
        "active_color": "var(--amber)",
        "line_border": "rgba(184, 93, 20, 0.18)",
    },
    "逢高减仓": {
        "en": "TRIM INTO STRENGTH",
        "step_idx": 2,
        "panel_bg": "linear-gradient(160deg, #FFFEFA 0%, #FDF4E3 100%)",
        "panel_border": "var(--amber-border)",
        "seal_bg": "var(--amber-mid)",
        "seal_shadow": "rgba(184, 93, 20, 0.24)",
        "label_color": "var(--amber)",
        "active_bg": "var(--amber-soft)",
        "active_border": "var(--amber-mid)",
        "active_color": "var(--amber)",
        "line_border": "rgba(184, 93, 20, 0.18)",
    },
    "回避": {
        "en": "AVOID / UNDERWEIGHT",
        "step_idx": 3,
        "panel_bg": "linear-gradient(160deg, #FFFDFC 0%, #FDEEEB 100%)",
        "panel_border": "var(--red-border)",
        "seal_bg": "var(--red)",
        "seal_shadow": "rgba(153, 27, 27, 0.24)",
        "label_color": "var(--red)",
        "active_bg": "var(--red-soft)",
        "active_border": "var(--red-mid)",
        "active_color": "var(--red)",
        "line_border": "rgba(192, 57, 43, 0.18)",
    },
    # 显式待定档：verdict 为 LLM 判断字段（partial.json），缺失/为空时
    # 渲染「待定」而非回退到任何方向性评级——硬编码回退会伪装成真实结论（实测）。
    "待定": {
        "en": "PENDING · 待研究员裁定",
        "step_idx": -1,
        "panel_bg": "linear-gradient(160deg, #FAFBFC 0%, #F1F5F9 100%)",
        "panel_border": "var(--slate-border, #CBD5E1)",
        "seal_bg": "var(--slate, #64748B)",
        "seal_shadow": "rgba(71, 85, 105, 0.24)",
        "label_color": "var(--slate, #64748B)",
        "active_bg": "#F1F5F9",
        "active_border": "#CBD5E1",
        "active_color": "#64748B",
        "line_border": "rgba(71, 85, 105, 0.18)",
    },
}


def render_cover(data: dict[str, Any]) -> str:
    meta = data.get("meta") or {}
    verdict = data.get("verdict") or {}
    kpis = data.get("kpis") or []

    ticker = meta.get("ticker", "TICKER")
    company = meta.get("company_name", ticker)
    exchange = meta.get("exchange", "NASDAQ")
    cik = meta.get("cik", "")
    report_date = meta.get("report_date", "")
    sector = meta.get("sector", "EQUITY RESEARCH")
    currency = meta.get("currency", "$")

    topbar_right_parts = [f"{exchange}: {ticker}"]
    if cik:
        topbar_right_parts.append(f"CIK {cik}")
    if report_date:
        topbar_right_parts.append(f"采样日期 {report_date}")
    topbar_right = " · ".join(topbar_right_parts)

    chips = meta.get("chips") or [
        {"text": f"{exchange}: {ticker}", "style": "navy"},
        {"text": "深度基本面与价位决策", "style": "navy"},
    ]
    chips_html = "\n".join(
        f'<span class="chip-{"brass" if c.get("style") == "brass" else "navy"}">{esc(c.get("text", ""))}</span>'
        for c in chips
    )

    price_display = meta.get("price_display") or fmt_price_exact(meta.get("current_price"), currency)
    price_meta_html = "\n".join(
        f'<span>{esc(m.get("label", ""))} <strong class="{tone_class(m.get("tone"))}">{esc(m.get("value", ""))}</strong></span>'
        for m in (meta.get("price_meta") or [])
    )

    # verdict 为判断字段：缺失或 rating 为空/非法时显式渲染「待定」，
    # 绝不回退到方向性评级（回退会把占位符伪装成真实投资结论）。
    rating = str(verdict.get("rating") or "").strip()
    if rating not in VERDICT_STYLES:
        rating = "待定"
    v_style = VERDICT_STYLES[rating]
    rating_en = verdict.get("rating_en") or v_style["en"]
    step_labels = ["分批建仓", "观望回调", "逢高减仓", "回避"]
    steps_html = []
    for i, lbl in enumerate(step_labels):
        if i == v_style["step_idx"]:
            steps_html.append(
                f'<div class="rs-step active" style="background:{v_style["active_bg"]};'
                f'border-color:{v_style["active_border"]};color:{v_style["active_color"]};">● {lbl}</div>'
            )
        else:
            steps_html.append(f'<div class="rs-step">{lbl}</div>')

    dot_colors = {
        "green": "var(--green-mid)",
        "up": "var(--green-mid)",
        "amber": "var(--amber-mid)",
        "warn": "var(--amber-mid)",
        "red": "var(--red-mid)",
        "down": "var(--red-mid)",
        "navy": "var(--navy)",
    }
    vp_points_html = "\n".join(
        f'<li><span class="vp-dot" style="background:{dot_colors.get((p.get("tone") or "navy").lower(), "var(--navy)")};"></span>'
        f'<span>{rich_text(p.get("text", ""))}</span></li>'
        for p in (verdict.get("points") or [])
    )

    rr_html = ""
    if verdict.get("rr_value"):
        rr_tone = tone_class(verdict.get("rr_tone") or "down")
        rr_html = (
            '<div class="vp-rr">'
            f'{esc(verdict.get("rr_label", "现价盈亏比"))}'
            f'<strong class="{rr_tone}">{esc(verdict.get("rr_value"))}</strong>'
            f'{esc(verdict.get("rr_note", ""))}'
            '</div>'
        )

    kpi_cols = max(1, min(5, len(kpis))) if kpis else 0
    kpi_strip_html = ""
    if kpis:
        kpi_items = []
        for k in kpis:
            badge_html = (
                f'<span class="pill {pill_class(k.get("badge_tone"))}">{esc(k["badge"])}</span>'
                if k.get("badge")
                else ""
            )
            kpi_items.append(
                '<div class="kpi-item">'
                f'<div class="kpi-top"><span>{esc(k.get("label", ""))}</span>{badge_html}</div>'
                f'<div class="kpi-num {tone_class(k.get("value_tone"))}">{esc(k.get("value", ""))}</div>'
                f'<div class="kpi-foot">{rich_text(k.get("footnote", ""))}</div>'
                '</div>'
            )
        kpi_strip_html = (
            f'<div class="kpi-strip" style="grid-template-columns:repeat({kpi_cols},1fr);">'
            + "\n".join(kpi_items)
            + "</div>"
        )

    return f"""
    <header id="eq-cover" class="cover-card">
      <div class="cover-topbar">
        <span class="cover-kicker">INSTITUTIONAL EQUITY RESEARCH · {esc(sector)}</span>
        <span>{esc(topbar_right)}</span>
      </div>

      <div class="cover-hero">
        <div>
          <div class="eyebrow-row">{chips_html}</div>
          <h1 class="cover-title">{esc(company)} (${esc(ticker)})</h1>
          <div class="cover-subtitle">{esc(meta.get("subtitle", ""))}</div>

          <div class="price-hero-row">
            <span class="price-figure">{esc(price_display)}</span>
            <div class="price-meta-strip">{price_meta_html}</div>
          </div>

          <blockquote class="editorial-thesis">
            {rich_text(meta.get("thesis", ""))}
          </blockquote>
        </div>

        <aside class="verdict-panel" style="background:{v_style['panel_bg']};border-color:{v_style['panel_border']};">
          <div>
            <div class="vp-label" style="color:{v_style['label_color']};">INVESTMENT RATING · 阶段评级</div>
            <div class="vp-headline" style="margin-top:10px;">
              <div class="verdict-seal" style="background:{v_style['seal_bg']};box-shadow:0 6px 18px {v_style['seal_shadow']};">
                <span class="verdict-seal-cn">{esc(rating)}</span>
                <span class="verdict-seal-en">{esc(rating_en)}</span>
              </div>
              {rr_html}
            </div>
          </div>

          <div class="rating-scale" aria-label="四档评级标尺">
            {"".join(steps_html)}
          </div>

          <ul class="vp-points" style="border-top-color:{v_style['line_border']};">
            {vp_points_html}
          </ul>
        </aside>
      </div>
      {kpi_strip_html}
    </header>
    """


def render_section_ladder(data: dict[str, Any]) -> str:
    ladder = data.get("price_ladder") or {}
    opt_tbl = ladder.get("options_term_structure") or {}
    vol_callout = ladder.get("volatility_callout") or ""
    strat = data.get("entry_strategy") or {}

    svg_html = render_svg_price_ladder(data)

    legend_items = ladder.get("legend") or []
    footer_html = ""
    if legend_items or ladder.get("footer_hint"):
        leg_spans = "\n".join(
            f'<span><i class="swatch" style="background:{_safe_color(it.get("color"))}"></i>{esc(it.get("text", ""))}</span>'
            for it in legend_items
        )
        hint = esc(ladder.get("footer_hint", "悬停任意柱体查看行权价详情"))
        footer_html = f'<div class="chart-footer"><div class="legend">{leg_spans}</div><span>{hint}</span></div>'

    # Options term structure table
    opt_rows = opt_tbl.get("rows") or []
    opt_html = ""
    if opt_rows:
        strike_col = esc(opt_tbl.get("straddle_col_header", "ATM 跨式隐含波动"))
        tr_list = []
        for r in opt_rows:
            cls = ' class="hi"' if r.get("highlight") else ""
            straddle_cls = tone_class(r.get("straddle_tone"))
            tr_list.append(
                f"<tr{cls}>"
                f'<td><strong class="num">{esc(r.get("expiry", ""))}</strong>{esc(r.get("expiry_tag", ""))}</td>'
                f'<td class="num tr">{esc(r.get("atm_iv", ""))}</td>'
                f'<td class="num tr {straddle_cls}">{esc(r.get("straddle_move", ""))}</td>'
                f'<td class="num">{esc(r.get("walls", ""))}</td>'
                f'<td>{rich_text(r.get("meaning", ""))}</td>'
                "</tr>"
            )
        opt_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(opt_tbl.get("title", "关键期权到期日跨式隐含波动与期限结构"))}</h3>
        <span class="sub-note">{esc(opt_tbl.get("subtitle", ""))}</span>
      </div>
      <div class="table-scroll" style="margin-bottom:18px;">
        <table class="editorial-table">
          <thead>
            <tr>
              <th>关键到期日</th>
              <th class="tr">ATM IV</th>
              <th class="tr">{strike_col}</th>
              <th>核心 Call 压力墙 / Put 支撑墙</th>
              <th>实战含义</th>
            </tr>
          </thead>
          <tbody>{"".join(tr_list)}</tbody>
        </table>
      </div>
        """
    elif opt_tbl.get("empty_note"):
        opt_html = render_placeholder("期权期限结构暂缺", opt_tbl["empty_note"])

    callout_html = ""
    if vol_callout:
        callout_tone = (ladder.get("volatility_callout_tone") or "amber").lower()
        callout_html = f'<div class="callout callout-{callout_tone}">{rich_text(vol_callout)}</div>'

    # Equity entry strategy panel
    strat_html = ""
    tranches = strat.get("tranches") or []
    rr_bars = strat.get("rr_bars") or []
    risk_cells = strat.get("risk_cells") or []
    if tranches or rr_bars or risk_cells:
        t_cols = max(1, min(3, len(tranches))) if tranches else 1
        t_cards = []
        for idx, t in enumerate(tranches):
            extra_cls = " t3" if (t.get("style") == "brass" or (idx == len(tranches) - 1 and len(tranches) >= 3)) else ""
            t_cards.append(
                f'<div class="tranche-card{extra_cls}">'
                f'<div class="tc-top"><span class="tc-pct">{esc(t.get("label", ""))}</span>'
                f'<span class="tc-range">{esc(t.get("price_range", ""))}</span></div>'
                f'<div class="tc-note">{rich_text(t.get("note", ""))}</div>'
                '</div>'
            )
        tranches_block = (
            f'<div class="tranche-grid" style="grid-template-columns:repeat({t_cols},1fr);">{"".join(t_cards)}</div>'
            if t_cards
            else ""
        )

        rr_block = ""
        if rr_bars or risk_cells:
            bar_rows = []
            for rb in rr_bars:
                pct_w = max(4.0, min(100.0, float(rb.get("bar_pct") or 50.0)))
                b_color = rb.get("color") or (
                    "var(--red-mid)" if rb.get("tone") == "down" else "var(--green-mid)"
                )
                bar_rows.append(
                    '<div class="rr-line">'
                    f'<span>{esc(rb.get("label", ""))}</span>'
                    f'<div class="rr-track"><div class="rr-fill" style="width:{pct_w:.1f}%;background:{_safe_color(b_color, "var(--navy)")};"></div></div>'
                    f'<strong class="num {tone_class(rb.get("tone"))} tr">{esc(rb.get("ratio", ""))}</strong>'
                    '</div>'
                )
            cells_html = "".join(
                f'<div class="rm-cell">{esc(c.get("label", ""))}<strong class="{tone_class(c.get("tone"))}">{esc(c.get("value", ""))}</strong></div>'
                for c in risk_cells
            )
            rr_block = f"""
        <div class="rr-strip">
          <div class="rr-bars">
            <div style="font-size:14px;font-weight:700;color:var(--muted);">{esc(strat.get("rr_title", "盈亏比（R:R）对比测算"))}</div>
            {"".join(bar_rows)}
          </div>
          <div class="risk-mini-grid">{cells_html}</div>
        </div>
            """

        badge_html = (
            f'<span class="pill {pill_class(strat.get("badge_tone") or "green")}">{esc(strat["badge"])}</span>'
            if strat.get("badge")
            else ""
        )
        strat_html = f"""
      <div class="strategy-panel">
        <div class="sp-head">
          <h3 class="sp-title">{esc(strat.get("title", "现货分批建仓框架与盈亏比测算"))}</h3>
          {badge_html}
        </div>
        {tranches_block}
        {rr_block}
      </div>
        """

    return f"""
    <section id="eq-ladder" class="report-sec">
      <div class="sec-header">
        <div>
          <div class="sec-eyebrow">01 · TECHNICAL STRUCTURE &amp; OPTIONS POSITIONING</div>
          <h2 class="sec-title">{esc(ladder.get("section_title", "5 档价格区位 × 期权 OI 铁墙与分批建仓框架"))}</h2>
        </div>
        <span class="sec-meta">{esc(ladder.get("section_meta", ""))}</span>
      </div>

      <div class="chart-card">
        <div class="mobile-scroll-hint">← 手机端可左右滑动清晰浏览完整期权铁墙 →</div>
        <div class="svg-scroll-wrap">
          {svg_html}
        </div>
        {footer_html}
      </div>

      {opt_html}
      {callout_html}
      {strat_html}
    </section>
    """


def render_section_financials(data: dict[str, Any]) -> str:
    fin = data.get("financials") or {}
    rev_svg = render_svg_revenue_margin(data)
    cf_svg = render_svg_cashflow_scissors(data)

    # Segments (dynamically supports 1..5+ segments)
    seg_data = fin.get("segments") or {}
    seg_items = seg_data.get("items") or []
    seg_colors = ["#142B4E", "#1F7A47", "#8F6A20", "#46699B", "#6D4C41"]
    seg_card_cls = ["", " green", " brass", "", " brass"]
    seg_html = ""
    if seg_items:
        total_share = sum(float(s.get("share_pct") or 0) for s in seg_items) or 100.0
        slices = []
        cards = []
        for idx, s in enumerate(seg_items):
            share = float(s.get("share_pct") or 0)
            w_pct = max(2.0, share / total_share * 100.0)
            bg = s.get("color") or seg_colors[idx % len(seg_colors)]
            short_nm = s.get("short_name") or s.get("name", "")
            # Avoid overflowing very narrow slices
            slice_text = f"{short_nm} {share:.1f}%" if w_pct >= 11.5 else (f"{share:.0f}%" if w_pct >= 6.0 else "")
            slices.append(
                f'<div class="seg-slice" style="width:{w_pct:.1f}%;background:{_safe_color(bg)};" title="{esc(s.get("name", ""))} {share:.1f}%">{esc(slice_text)}</div>'
            )
            c_cls = f' {s["card_tone"]}' if s.get("card_tone") in ("green", "brass") else seg_card_cls[idx % len(seg_card_cls)]
            badge = (
                f'<span class="pill {pill_class(s.get("badge_tone"))}">{esc(s["badge"])}</span>'
                if s.get("badge")
                else ""
            )
            cards.append(
                f'<div class="seg-card{c_cls}">'
                f'<div class="seg-card-top"><span class="seg-card-name">{esc(s.get("name", ""))}</span>{badge}</div>'
                f'<div class="seg-card-val">{esc(s.get("revenue", ""))}</div>'
                f'<div class="seg-card-kpi">{rich_text(s.get("detail", ""))}</div>'
                '</div>'
            )

        n_seg = len(seg_items)
        grid_cols = n_seg if n_seg <= 3 else (2 if n_seg == 4 else 3)
        seg_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(seg_data.get("title", "C. 核心业务分部营收占比与盈利拆解"))}</h3>
        <span class="sub-note">{esc(seg_data.get("subtitle", ""))}</span>
      </div>
      <div class="seg-bar" role="img" aria-label="业务分部营收占比条">{"".join(slices)}</div>
      <div class="seg-cards-grid" style="grid-template-columns:repeat({grid_cols},1fr);">{"".join(cards)}</div>
        """

    # 3x2 Financial Quality Grid
    qual_data = fin.get("quality_kpis") or {}
    qual_items = qual_data.get("items") or []
    qual_html = ""
    if qual_items:
        q_cards = "".join(
            '<div class="q-card">'
            f'<span class="q-label">{esc(q.get("label", ""))}</span>'
            f'<span class="q-value {tone_class(q.get("tone"))}">{esc(q.get("value", ""))}</span>'
            f'<span class="q-desc">{rich_text(q.get("desc", ""))}</span>'
            '</div>'
            for q in qual_items
        )
        qual_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(qual_data.get("title", "D. 资产负债质量、订单可见度与资本效率"))}</h3>
        <span class="sub-note">{esc(qual_data.get("subtitle", ""))}</span>
      </div>
      <div class="quality-grid">{q_cards}</div>
        """

    # Peer Valuation Table
    peers_data = fin.get("peers") or {}
    peer_rows = peers_data.get("rows") or []
    peers_html = ""
    if peer_rows:
        tr_rows = []
        for p in peer_rows:
            cls = ' class="hi"' if p.get("is_target") else ""
            tr_rows.append(
                f"<tr{cls}>"
                f'<td><strong>{esc(p.get("name", ""))}</strong></td>'
                f'<td class="num tr">{esc(p.get("market_cap", ""))}</td>'
                f'<td class="num tr {tone_class(p.get("pe_tone"))}">{esc(p.get("forward_pe", ""))}</td>'
                f'<td class="num tr {tone_class(p.get("gm_tone"))}">{esc(p.get("gross_margin", ""))}</td>'
                f'<td>{rich_text(p.get("note", ""))}</td>'
                "</tr>"
            )
        peers_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(peers_data.get("title", "E. 同业估值与毛利率横向对比"))}</h3>
        <span class="sub-note">{esc(peers_data.get("subtitle", ""))}</span>
      </div>
      <div class="table-scroll">
        <table class="editorial-table">
          <thead>
            <tr>
              <th>同业标的</th>
              <th class="tr">总市值</th>
              <th class="tr">{esc(peers_data.get("pe_header", "Forward P/E"))}</th>
              <th class="tr">{esc(peers_data.get("gm_header", "TTM 毛利率"))}</th>
              <th>核心业务定位与相对估值特征</th>
            </tr>
          </thead>
          <tbody>{"".join(tr_rows)}</tbody>
        </table>
      </div>
        """

    return f"""
    <section id="eq-fin" class="report-sec">
      <div class="sec-header">
        <div>
          <div class="sec-eyebrow">02 · FUNDAMENTAL ENGINE &amp; CASH FLOW QUALITY</div>
          <h2 class="sec-title">{esc(fin.get("section_title", "核心财务引擎、营收增长与现金流质量拆解"))}</h2>
        </div>
        <span class="sec-meta">{esc(fin.get("section_meta", ""))}</span>
      </div>

      <div class="chart-card">
        <div class="chart-card-head">
          <h3 class="chart-card-title">{esc(fin.get("revenue_chart_title", "A. 季度营收增长轨迹与毛利率曲线"))}</h3>
          <span class="chart-card-sub">{esc(fin.get("revenue_chart_sub", ""))}</span>
        </div>
        <div class="mobile-scroll-hint">← 手机端可左右滑动查看完整图表 →</div>
        <div class="svg-scroll-wrap">{rev_svg}</div>
      </div>

      <div class="chart-card">
        <div class="chart-card-head">
          <h3 class="chart-card-title">{esc(fin.get("cashflow_chart_title", "B. 经营现金流（OCF）vs 资本开支（CapEx）与自由现金流（FCF）剪刀差"))}</h3>
          <span class="chart-card-sub {tone_class(fin.get("cashflow_chart_sub_tone"))}">{esc(fin.get("cashflow_chart_sub", ""))}</span>
        </div>
        <div class="mobile-scroll-hint">← 手机端可左右滑动查看完整图表 →</div>
        <div class="svg-scroll-wrap">{cf_svg}</div>
      </div>

      {seg_html}
      {qual_html}
      {peers_html}
    </section>
    """


def render_section_sec_audit(data: dict[str, Any]) -> str:
    sec = data.get("sec_audit") or {}
    cards = sec.get("cards") or []
    if not cards:
        body = render_placeholder(
            "暂无 SEC 原文审计卡片",
            "运行 `fetch_sec_filings.py TICKER` 核验 Form 4 XML、8-K 与 10-Q/10-K 附注后填入 `sec_audit.cards`。",
        )
    else:
        card_htmls = []
        for c in cards:
            tone = (c.get("tone") or "warn").lower()
            if tone not in ("risk", "warn", "clear"):
                tone = "warn"
            p_tone = {"risk": "red", "warn": "amber", "clear": "green"}[tone]
            bullets = "".join(f"<li>{rich_text(b)}</li>" for b in (c.get("bullets") or []))
            chips = "".join(f'<span class="audit-chip">{esc(ch)}</span>' for ch in (c.get("chips") or []))
            badge_html = (
                f'<span class="pill {pill_class(p_tone)}">{esc(c["source_badge"])}</span>'
                if c.get("source_badge")
                else ""
            )
            card_htmls.append(
                f'<article class="audit-card {tone}">'
                f'<div class="audit-head"><h3 class="audit-title">{esc(c.get("title", ""))}</h3>{badge_html}</div>'
                f'<ul class="audit-list">{bullets}</ul>'
                f'<div class="audit-chips">{chips}</div>'
                '</article>'
            )
        body = f'<div class="audit-grid">{"".join(card_htmls)}</div>'

    return f"""
    <section id="eq-sec" class="report-sec">
      <div class="sec-header">
        <div>
          <div class="sec-eyebrow">03 · SEC EDGAR FORENSIC AUDIT</div>
          <h2 class="sec-title">{esc(sec.get("section_title", "SEC 一手原文深度审计红黑榜"))}</h2>
        </div>
        <span class="sec-meta">{esc(sec.get("section_meta", ""))}</span>
      </div>
      {body}
    </section>
    """


def render_section_consensus_macro(data: dict[str, Any]) -> str:
    cons = data.get("consensus") or {}
    inst = data.get("institutional_13f") or {}
    macro = data.get("macro_sentiment") or {}

    cons_svg = render_svg_consensus_scale(data)

    # 4B: Recent Wall Street broker actions
    brokers = cons.get("broker_actions") or []
    broker_html = ""
    if brokers:
        rows = []
        for br in brokers:
            rows.append(
                "<tr>"
                f'<td class="num">{esc(br.get("date", ""))}</td>'
                f'<td><strong>{esc(br.get("firm", ""))}</strong></td>'
                f'<td>{esc(br.get("rating", ""))}</td>'
                f'<td>{esc(br.get("action", ""))}</td>'
                f'<td class="num tr {tone_class(br.get("target_tone"))}">{esc(br.get("target", ""))}</td>'
                f'<td class="num tr {tone_class(br.get("upside_tone"))}">{esc(br.get("upside", ""))}</td>'
                "</tr>"
            )
        broker_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(cons.get("broker_title", "B. 近期华尔街大行最新评级与目标价动态"))}</h3>
        <span class="sub-note">{esc(cons.get("broker_subtitle", ""))}</span>
      </div>
      <div class="table-scroll" style="margin-bottom:32px;">
        <table class="editorial-table">
          <thead>
            <tr>
              <th>发布日期</th>
              <th>投行机构</th>
              <th>评级方向</th>
              <th>目标价动作</th>
              <th class="tr">最新目标价</th>
              <th class="tr">较现价空间</th>
            </tr>
          </thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
      </div>
        """

    # 4C: 13F Top Holders
    holders = inst.get("top_holders") or []
    inst_html = ""
    if holders:
        rows = []
        for idx, h in enumerate(holders, 1):
            cls = ' class="hi"' if h.get("highlight") else ""
            nm = f'<strong>{esc(h.get("name", ""))}</strong>' if (h.get("highlight") or idx == 1) else esc(h.get("name", ""))
            rows.append(
                f"<tr{cls}>"
                f'<td class="num">{esc(h.get("rank", idx))}</td>'
                f"<td>{nm}</td>"
                f'<td class="num tr">{esc(h.get("shares", ""))}</td>'
                f'<td class="num tr">{esc(h.get("value", ""))}</td>'
                f'<td class="num tr">{esc(h.get("pct_out", ""))}</td>'
                f'<td class="num tr {tone_class(h.get("change_tone"))}">{esc(h.get("change", ""))}</td>'
                "</tr>"
            )
        inst_badge = (
            f'<span class="pill {pill_class(inst.get("badge_tone") or "amber")}">{esc(inst["badge"])}</span>'
            if inst.get("badge")
            else ""
        )
        footnote_html = (
            f'<div style="font-size:13.5px;color:var(--muted);margin-bottom:32px;line-height:1.68;">{rich_text(inst["footnote"])}</div>'
            if inst.get("footnote")
            else '<div style="margin-bottom:32px;"></div>'
        )
        inst_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(inst.get("title", "C. 13F 前十大机构持仓明细"))}</h3>
        {inst_badge}
      </div>
      <div class="table-scroll" style="margin-bottom:12px;">
        <table class="editorial-table">
          <thead>
            <tr>
              <th>排名</th>
              <th>机构名称</th>
              <th class="tr">持股数量</th>
              <th class="tr">按现价动态市值</th>
              <th class="tr">占总股本</th>
              <th class="tr">季度变动</th>
            </tr>
          </thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
      </div>
      {footnote_html}
        """
    else:
        inst_html = (
            '<div class="sub-head"><h3 class="sub-title">C. 13F 机构持仓明细</h3>'
            '<span class="pill pill-navy">暂缺 / 降级展示</span></div>'
            + render_placeholder(
                "暂无 13F 机构明细数据",
                inst.get("empty_note")
                or "Yahoo Finance / SEC 13F 暂未覆盖该标的（常见于次新股或部分非美 ADR）；运行 `fetch_consensus_holdings.py` 补齐后自动展示。",
            )
            + '<div style="margin-bottom:28px;"></div>'
        )

    # 4D: Macro & Sentiment Radar
    m_cards = macro.get("cards") or []
    macro_html = ""
    if m_cards:
        def _card(mc: dict[str, Any]) -> str:
            top_tone = (mc.get("card_tone") or "").lower()
            extra = f" {top_tone}" if top_tone in ("red", "amber", "green") else ""
            return (
                f'<div class="macro-card{extra}">'
                f'<div class="macro-k">{esc(mc.get("label", ""))}</div>'
                f'<div class="macro-v {tone_class(mc.get("value_tone"))}">{esc(mc.get("value", ""))}</div>'
                f'<div class="macro-d">{rich_text(mc.get("desc", ""))}</div>'
                '</div>'
            )

        if len(m_cards) == 5:
            rows_html = (
                f'<div class="macro-row-3">{"".join(_card(c) for c in m_cards[:3])}</div>'
                f'<div class="macro-row-2">{"".join(_card(c) for c in m_cards[3:])}</div>'
            )
        else:
            cols = 3 if len(m_cards) >= 3 and len(m_cards) != 4 else min(2, len(m_cards))
            rows_html = f'<div class="macro-grid-auto" style="grid-template-columns:repeat({cols},1fr);">{"".join(_card(c) for c in m_cards)}</div>'

        m_badge = (
            f'<span class="pill {pill_class(macro.get("badge_tone") or "amber")}">{esc(macro["badge"])}</span>'
            if macro.get("badge")
            else ""
        )
        macro_html = f"""
      <div class="sub-head">
        <h3 class="sub-title">{esc(macro.get("title", "D. 宏观利率约束、期货仓位与市场情绪雷达"))}</h3>
        {m_badge}
      </div>
      {rows_html}
        """

    return f"""
    <section id="eq-consensus" class="report-sec">
      <div class="sec-header">
        <div>
          <div class="sec-eyebrow">04 · STREET CONSENSUS, 13F OWNERSHIP &amp; MACRO REGIME</div>
          <h2 class="sec-title">{esc(cons.get("section_title", "卖方一致预期、13F 机构持仓与宏观情绪雷达"))}</h2>
        </div>
        <span class="sec-meta">{esc(cons.get("section_meta", ""))}</span>
      </div>

      <div class="chart-card">
        <div class="chart-card-head">
          <h3 class="chart-card-title">{esc(cons.get("chart_title", "A. 华尔街卖方目标价共识刻度与机构评级分布"))}</h3>
          <span class="chart-card-sub">{esc(cons.get("chart_sub", ""))}</span>
        </div>
        <div class="mobile-scroll-hint">← 手机端可左右滑动查看完整刻度 →</div>
        <div class="svg-scroll-wrap">{cons_svg}</div>
      </div>

      {broker_html}
      {inst_html}
      {macro_html}
    </section>
    """


def render_section_catalysts_redlines(data: dict[str, Any]) -> str:
    cr = data.get("catalysts_and_redlines") or {}
    catalysts = cr.get("catalysts") or []
    redlines = cr.get("redlines") or []

    cat_rows = "".join(
        f'<div class="tl-row{" crit" if c.get("critical") else ""}">'
        f'<div class="tl-date">{esc(c.get("date", ""))}</div>'
        f'<div class="tl-body">{rich_text(c.get("body", ""))}</div>'
        '</div>'
        for c in catalysts
    ) or render_placeholder("暂无催化剂日程", "请在 `catalysts_and_redlines.catalysts` 中补充未来 1–3 个月关键节点。")

    rl_rows = "".join(
        f'<li><span class="rl-num">{idx}</span><div>{rich_text(r)}</div></li>'
        for idx, r in enumerate(redlines, 1)
    ) or '<li><span class="rl-num">1</span><div>请在 <code>catalysts_and_redlines.redlines</code> 中明确基本面与价格结构证伪条件。</div></li>'

    return f"""
    <section id="eq-redline" class="report-sec">
      <div class="sec-header">
        <div>
          <div class="sec-eyebrow">05 · CATALYSTS &amp; THESIS INVALIDATION</div>
          <h2 class="sec-title">{esc(cr.get("section_title", "核心催化窗口与基本面证伪红线"))}</h2>
        </div>
        <span class="sec-meta">{esc(cr.get("section_meta", "未来 1–3 个月胜负手与纪律风控触发器"))}</span>
      </div>

      <div class="grid-2">
        <div>
          <div class="sub-head" style="margin-top:0;"><h3 class="sub-title">{esc(cr.get("catalysts_title", "关键催化与时间窗口"))}</h3></div>
          <div class="tl-stack">{cat_rows}</div>
        </div>

        <div class="redline-panel">
          <h3>{esc(cr.get("redlines_title", "🛑 核心基本面与结构证伪红线（触发即风控）"))}</h3>
          <ul class="rl-list">{rl_rows}</ul>
        </div>
      </div>
    </section>
    """


def render_footer(data: dict[str, Any]) -> str:
    ft = data.get("footer") or {}
    sources = ft.get("sources") or []
    src_divs = "".join(f"<div>{rich_text(s)}</div>" for s in sources)
    disclaimer = ft.get("disclaimer") or (
        "**免责声明：**本报告全部数据均采自公开市场及监管披露原文，仅供独立投资研究与方法论交流参考，"
        "不构成任何证券买卖要约、收益承诺或投资建议。美股高波动标的具有显著回撤风险，请结合自身风险承受能力审慎独立决策。"
    )
    return f"""
    <footer class="editorial-footer">
      <h4>{esc(ft.get("title", "数据源核验清单与专业免责声明"))}</h4>
      <div class="src-grid">{src_divs}</div>
      <div class="legal-line">{rich_text(disclaimer)}</div>
    </footer>
    """


# ---------------------------------------------------------------------------
# Full HTML Document Assembly
# ---------------------------------------------------------------------------

CSS_STYLES = """
  :root {
    --paper: #F5F2EB;
    --paper-deep: #EAE5D9;
    --card: #FFFFFF;
    --card-soft: #FAF8F3;
    --ink: #0F172A;
    --ink-2: #1F2937;
    --muted: #4B5563;
    --faint: #6B7280;
    --hairline: rgba(15, 23, 42, 0.11);
    --hairline-strong: rgba(15, 23, 42, 0.20);

    --navy: #142B4E;
    --navy-mid: #244675;
    --navy-soft: #EDF2F9;
    --brass: #8F6A20;
    --brass-light: #C69C45;
    --brass-soft: #FAF3E3;

    --green: #14532D;
    --green-mid: #1F7A47;
    --green-soft: #EAF6EE;
    --green-border: rgba(20, 83, 45, 0.26);

    --amber: #8A3F0A;
    --amber-mid: #B85D14;
    --amber-soft: #FEF5E6;
    --amber-border: rgba(184, 93, 20, 0.30);

    --red: #991B1B;
    --red-mid: #C0392B;
    --red-soft: #FEF1EF;
    --red-border: rgba(192, 57, 43, 0.28);

    --serif: 'Songti SC', 'Noto Serif SC', 'Source Han Serif SC', 'Georgia', 'STSong', serif;
    --sans: 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei UI', 'Microsoft YaHei', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;

    --shadow-card: 0 1px 3px rgba(15, 23, 42, 0.04), 0 10px 28px rgba(15, 23, 42, 0.045);
    --shadow-float: 0 6px 20px rgba(15, 23, 42, 0.10), 0 16px 40px rgba(15, 23, 42, 0.08);
    --radius: 14px;
  }

  * { box-sizing: border-box; }

  html {
    scroll-behavior: smooth;
    background: var(--paper);
    color: var(--ink);
    font-family: var(--sans);
    font-size: 16px;
    line-height: 1.75;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }

  body {
    margin: 0;
    background:
      radial-gradient(1200px 600px at 6% -6%, rgba(20, 43, 78, 0.05), transparent 62%),
      radial-gradient(960px 520px at 94% 0%, rgba(143, 106, 32, 0.06), transparent 58%),
      var(--paper);
    color: var(--ink);
    overflow-x: hidden;
  }

  .num, td.num, th.num {
    font-family: var(--sans);
    font-variant-numeric: tabular-nums;
    font-weight: 600;
  }

  a {
    color: var(--navy);
    text-decoration: none;
    border-bottom: 1px solid rgba(20, 43, 78, 0.28);
    transition: color .15s, border-color .15s;
  }
  a:hover { color: var(--brass); border-color: var(--brass); }

  code {
    font-family: 'SFMono-Regular', 'Consolas', 'Menlo', monospace;
    font-size: 13px;
    font-weight: 600;
    background: var(--paper-deep);
    padding: 2px 7px;
    border-radius: 5px;
    color: var(--navy);
    word-break: break-all;
  }

  /* 3px Top Reading Progress Bar */
  .read-progress {
    position: fixed;
    top: 0;
    left: 0;
    width: 0%;
    height: 3px;
    background: linear-gradient(90deg, var(--navy) 0%, var(--brass-light) 100%);
    z-index: 120;
    transition: width 0.08s linear;
  }

  /* Fictional-demo banner (meta.fictional=true) */
  .fictional-banner {
    position: sticky;
    top: 0;
    z-index: 130;
    background: repeating-linear-gradient(45deg, #8F6A20 0, #8F6A20 16px, #7A5A1B 16px, #7A5A1B 32px);
    color: #fff;
    font-weight: 700;
    font-size: 13px;
    letter-spacing: 0.04em;
    text-align: center;
    padding: 8px 14px;
  }

  /* Sticky Top Editorial Header */
  .top-bar {
    position: sticky;
    top: 0;
    z-index: 90;
    background: rgba(245, 242, 235, 0.94);
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
    border-bottom: 1px solid var(--hairline);
  }
  .top-bar-inner {
    max-width: 1260px;
    margin: 0 auto;
    padding: 10px 28px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }

  .brand-stamp {
    display: flex;
    align-items: center;
    gap: 10px;
    cursor: default;
    user-select: none;
    white-space: nowrap;
  }
  .brand-mark {
    width: 28px;
    height: 28px;
    border-radius: 6px;
    background: var(--navy);
    color: #FAF3E3;
    font-family: var(--serif);
    font-weight: 700;
    font-size: 14px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  .brand-meta { display: flex; flex-direction: column; line-height: 1.2; }
  .brand-title {
    font-size: 13px;
    font-weight: 700;
    color: var(--ink);
    font-variant-numeric: tabular-nums;
    letter-spacing: 0.02em;
  }
  .brand-sub { font-size: 12px; color: var(--muted); }

  /* ScrollSpy Navigation */
  .toc-nav {
    display: flex;
    align-items: center;
    overflow-x: auto;
    scrollbar-width: none;
    -ms-overflow-style: none;
  }
  .toc-nav::-webkit-scrollbar { display: none; }
  .toc-group { display: flex; align-items: center; gap: 4px; flex-wrap: nowrap; }
  .toc-link {
    border: none;
    padding: 6px 11px;
    border-radius: 7px;
    font-size: 13.5px;
    font-weight: 600;
    color: var(--muted);
    white-space: nowrap;
    transition: all .16s ease;
  }
  .toc-link:hover { color: var(--ink); background: rgba(15, 23, 42, 0.05); }
  .toc-link.active { color: var(--navy); background: var(--navy-soft); }

  .top-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .icon-btn {
    border: 1px solid var(--hairline-strong);
    background: var(--card);
    color: var(--ink-2);
    font-family: var(--sans);
    font-size: 13px;
    font-weight: 600;
    padding: 7px 12px;
    border-radius: 8px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    white-space: nowrap;
    transition: all .15s;
  }
  .icon-btn:hover { background: var(--navy); color: #fff; border-color: var(--navy); }
  .icon-btn svg { width: 14px; height: 14px; stroke: currentColor; fill: none; stroke-width: 2; }

  /* Spacious Page Shell */
  .page-shell {
    max-width: 1260px;
    margin: 0 auto;
    padding: 36px 28px 88px;
  }

  header[id], section[id] { scroll-margin-top: 80px; }

  /* Semantic Text & Pills (>= 12.5px) */
  .up { color: var(--green); font-weight: 700; }
  .warn { color: var(--amber); font-weight: 700; }
  .down { color: var(--red); font-weight: 700; }

  .pill {
    display: inline-flex;
    align-items: center;
    font-size: 12.5px;
    font-weight: 700;
    padding: 3px 10px;
    border-radius: 5px;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .pill-green { background: var(--green-soft); color: var(--green); border: 1px solid var(--green-border); }
  .pill-amber { background: var(--amber-soft); color: var(--amber); border: 1px solid var(--amber-border); }
  .pill-red { background: var(--red-soft); color: var(--red); border: 1px solid var(--red-border); }
  .pill-navy { background: var(--navy-soft); color: var(--navy); border: 1px solid rgba(20, 43, 78, 0.2); }

  /* Cover Masthead & Hero */
  .cover-card {
    background: var(--card);
    border: 1px solid var(--hairline);
    border-top: 4px solid var(--navy);
    border-radius: var(--radius);
    box-shadow: var(--shadow-card);
    overflow: hidden;
    margin-bottom: 52px;
  }
  .cover-topbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 13px 34px;
    border-bottom: 1px solid var(--hairline);
    background: var(--card-soft);
    font-size: 13px;
    font-weight: 600;
    color: var(--muted);
    gap: 12px;
    flex-wrap: wrap;
    font-variant-numeric: tabular-nums;
  }
  .cover-kicker {
    color: var(--brass);
    font-weight: 700;
    letter-spacing: 0.04em;
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  .cover-kicker::before {
    content: "";
    width: 18px;
    height: 2px;
    background: var(--brass);
    display: inline-block;
  }

  .cover-hero {
    display: grid;
    grid-template-columns: 1.45fr 1fr;
    gap: 36px;
    padding: 34px 34px 30px;
    align-items: stretch;
  }
  .eyebrow-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
  .chip-navy {
    font-size: 13px;
    font-weight: 700;
    color: var(--navy);
    background: var(--navy-soft);
    padding: 4px 11px;
    border-radius: 5px;
    font-variant-numeric: tabular-nums;
  }
  .chip-brass {
    font-size: 13px;
    font-weight: 700;
    color: var(--brass);
    background: var(--brass-soft);
    padding: 4px 11px;
    border-radius: 5px;
    font-variant-numeric: tabular-nums;
  }
  .cover-title {
    margin: 0 0 8px;
    font-family: var(--serif);
    font-size: 40px;
    font-weight: 700;
    color: var(--ink);
    line-height: 1.15;
    letter-spacing: -0.02em;
  }
  .cover-subtitle {
    margin: 0 0 20px;
    font-family: var(--serif);
    font-size: 17px;
    color: var(--muted);
    font-weight: 400;
  }
  .price-hero-row {
    display: flex;
    align-items: baseline;
    gap: 22px;
    flex-wrap: wrap;
    padding-bottom: 18px;
    margin-bottom: 18px;
    border-bottom: 1px solid var(--hairline);
  }
  .price-figure {
    font-size: 46px;
    font-weight: 800;
    color: var(--ink);
    line-height: 1;
    letter-spacing: -0.03em;
    font-variant-numeric: tabular-nums;
  }
  .price-meta-strip { display: flex; flex-wrap: wrap; gap: 16px; font-size: 14px; color: var(--muted); }
  .price-meta-strip span strong { color: var(--ink); font-variant-numeric: tabular-nums; font-weight: 700; }
  .price-meta-strip span strong.up { color: var(--green); }
  .price-meta-strip span strong.down { color: var(--red); }
  .price-meta-strip span strong.warn { color: var(--amber); }

  .editorial-thesis {
    margin: 0;
    padding: 18px 22px;
    background: var(--card-soft);
    border-left: 3.5px solid var(--brass);
    border-radius: 0 10px 10px 0;
    font-size: 15.5px;
    color: var(--ink-2);
    line-height: 1.78;
  }
  .editorial-thesis strong { color: var(--ink); }

  .verdict-panel {
    border: 1px solid var(--amber-border);
    border-radius: 12px;
    padding: 26px 26px 22px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 16px;
  }
  .vp-label { font-size: 12.5px; letter-spacing: 0.08em; font-weight: 700; text-transform: uppercase; }
  .vp-headline { display: flex; justify-content: space-between; align-items: center; gap: 14px; flex-wrap: wrap; }
  .verdict-seal {
    display: inline-flex;
    flex-direction: column;
    color: #FFFFFF;
    padding: 12px 20px;
    border-radius: 9px;
  }
  .verdict-seal-cn {
    font-family: var(--serif);
    font-size: 25px;
    font-weight: 700;
    line-height: 1.15;
    letter-spacing: 0.04em;
  }
  .verdict-seal-en { font-size: 12px; letter-spacing: 0.08em; opacity: 0.9; margin-top: 3px; font-weight: 600; }
  .vp-rr { text-align: right; font-size: 13px; color: var(--muted); line-height: 1.45; }
  .vp-rr strong { display: block; font-size: 22px; font-variant-numeric: tabular-nums; }

  .rating-scale { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }
  .rs-step {
    text-align: center;
    font-size: 12.5px;
    padding: 7px 4px;
    border-radius: 6px;
    border: 1px solid var(--hairline);
    background: rgba(255,255,255,0.78);
    color: var(--faint);
    font-weight: 600;
  }
  .rs-step.active { font-weight: 700; }

  .vp-points {
    margin: 0;
    padding: 14px 0 0;
    border-top: 1px solid rgba(184, 93, 20, 0.18);
    list-style: none;
    display: grid;
    gap: 10px;
    font-size: 14px;
    color: var(--ink-2);
    line-height: 1.62;
  }
  .vp-points li { display: flex; gap: 10px; align-items: flex-start; }
  .vp-dot { width: 7px; height: 7px; border-radius: 50%; margin-top: 9px; flex-shrink: 0; }

  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    border-top: 1px solid var(--hairline);
    background: var(--card-soft);
  }
  .kpi-item { padding: 20px 22px; border-right: 1px solid var(--hairline); }
  .kpi-item:last-child { border-right: none; }
  .kpi-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 13px;
    color: var(--muted);
    font-weight: 600;
    margin-bottom: 8px;
    gap: 6px;
  }
  .kpi-num { font-size: 25px; font-weight: 800; color: var(--ink); line-height: 1.15; font-variant-numeric: tabular-nums; }
  .kpi-foot { font-size: 13px; color: var(--muted); margin-top: 6px; line-height: 1.48; }

  /* Report Sections */
  .report-sec {
    background: var(--card);
    border: 1px solid var(--hairline);
    border-radius: var(--radius);
    box-shadow: var(--shadow-card);
    padding: 36px 38px;
    margin-bottom: 56px;
  }
  .sec-header {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
    padding-bottom: 18px;
    margin-bottom: 28px;
    border-bottom: 1.5px solid var(--hairline);
    flex-wrap: wrap;
  }
  .sec-eyebrow {
    font-size: 12.5px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: var(--brass);
    text-transform: uppercase;
    margin-bottom: 6px;
  }
  .sec-title { margin: 0; font-family: var(--serif); font-size: 26px; font-weight: 700; color: var(--ink); line-height: 1.28; }
  .sec-meta { font-size: 13px; color: var(--muted); font-weight: 500; font-variant-numeric: tabular-nums; }

  .sub-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
    margin: 32px 0 16px;
  }
  .sub-head:first-child { margin-top: 0; }
  .sub-title { margin: 0; font-family: var(--serif); font-size: 19px; font-weight: 700; color: var(--ink); }
  .sub-note { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }

  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 26px; }
  .seg-cards-grid { display: grid; gap: 22px; }
  .macro-grid-auto { display: grid; gap: 18px; }
  .report-sec, .chart-card, .grid-2 > *, .seg-cards-grid > *, .table-scroll, .svg-scroll-wrap, .cover-hero > * { min-width: 0; }

  /* Full-Width Chart Canvas Cards */
  .chart-card {
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: 12px;
    padding: 24px 24px 18px;
    margin-bottom: 28px;
  }
  .chart-card:last-child { margin-bottom: 0; }
  .chart-card-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
    margin-bottom: 14px;
  }
  .chart-card-title { margin: 0; font-size: 17px; font-weight: 700; color: var(--ink); }
  .chart-card-sub { font-size: 13.5px; font-weight: 600; color: var(--muted); font-variant-numeric: tabular-nums; }

  .svg-scroll-wrap { width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
  .chart-card svg { display: block; width: 100%; height: auto; }
  .mobile-scroll-hint {
    display: none;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--brass);
    text-align: center;
    margin-bottom: 10px;
  }
  .chart-footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px dashed var(--hairline-strong);
    font-size: 13px;
    color: var(--muted);
    flex-wrap: wrap;
  }
  .legend { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
  .legend span { display: inline-flex; align-items: center; gap: 7px; color: var(--ink-2); font-weight: 600; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }

  .hover-bar { cursor: pointer; transition: opacity .15s; }
  .hover-bar:hover { opacity: 0.80; }

  /* Placeholder for Graceful Degradation */
  .placeholder-box {
    background: var(--card);
    border: 1.5px dashed var(--hairline-strong);
    border-radius: 10px;
    padding: 22px 24px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    color: var(--muted);
    font-size: 14px;
  }
  .placeholder-box strong { color: var(--navy); font-size: 15px; }

  /* Tables */
  .table-scroll {
    width: 100%;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
    border-radius: 10px;
    border: 1px solid var(--hairline);
  }
  table.editorial-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 14.5px;
    background: var(--card);
  }
  table.editorial-table th {
    text-align: left;
    font-size: 13px;
    font-weight: 700;
    color: var(--muted);
    background: var(--card-soft);
    border-bottom: 1.5px solid var(--hairline-strong);
    padding: 13px 16px;
    white-space: nowrap;
  }
  table.editorial-table td {
    padding: 14px 16px;
    border-bottom: 1px solid var(--hairline);
    color: var(--ink-2);
    vertical-align: middle;
    line-height: 1.55;
  }
  table.editorial-table tr:last-child td { border-bottom: none; }
  table.editorial-table tr.hi { background: #FEF9EC; }
  table.editorial-table tr.hi td { color: var(--ink); font-weight: 700; }
  table.editorial-table td.up, table.editorial-table tr.hi td.up { color: var(--green); font-weight: 700; }
  table.editorial-table td.warn, table.editorial-table tr.hi td.warn { color: var(--amber); font-weight: 700; }
  table.editorial-table td.down, table.editorial-table tr.hi td.down { color: var(--red); font-weight: 700; }
  .tr { text-align: right !important; }

  /* Callout Boxes */
  .callout { border-radius: 10px; padding: 18px 22px; font-size: 15px; line-height: 1.72; }
  .callout-amber { background: var(--amber-soft); border: 1px solid var(--amber-border); color: #5C2B07; }
  .callout-red { background: var(--red-soft); border: 1px solid var(--red-border); color: #6B1616; }
  .callout-navy { background: var(--navy-soft); border: 1px solid rgba(20, 43, 78, 0.18); color: #142B4E; }
  .callout-green { background: var(--green-soft); border: 1px solid var(--green-border); color: #124A28; }

  /* Segment Stacked Bar + Cards */
  .seg-bar { display: flex; height: 46px; border-radius: 9px; overflow: hidden; gap: 3px; margin-bottom: 20px; }
  .seg-slice {
    display: flex;
    align-items: center;
    justify-content: center;
    color: #FFFFFF;
    font-size: 14.5px;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    padding: 0 10px;
  }
  .seg-card {
    background: var(--card);
    border: 1px solid var(--hairline);
    border-top: 3.5px solid var(--navy);
    border-radius: 10px;
    padding: 20px 22px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .seg-card.green { border-top-color: var(--green-mid); }
  .seg-card.brass { border-top-color: var(--brass); }
  .seg-card-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .seg-card-name { font-size: 16px; font-weight: 700; color: var(--ink); }
  .seg-card-val { font-size: 26px; font-weight: 800; color: var(--ink); line-height: 1.15; font-variant-numeric: tabular-nums; }
  .seg-card-kpi { font-size: 14px; color: var(--ink-2); line-height: 1.62; }

  /* 3x2 Financial Quality Grid */
  .quality-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; }
  .q-card {
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: 10px;
    padding: 20px 22px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .q-label { font-size: 13.5px; font-weight: 600; color: var(--muted); }
  .q-value { font-size: 26px; font-weight: 800; color: var(--ink); line-height: 1.2; font-variant-numeric: tabular-nums; }
  .q-desc { font-size: 13.5px; color: var(--ink-2); line-height: 1.5; }

  /* Pure Equity Entry Panel */
  .strategy-panel {
    margin-top: 28px;
    padding: 28px 30px;
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: 12px;
  }
  .sp-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; flex-wrap: wrap; gap: 10px; }
  .sp-title { margin: 0; font-family: var(--serif); font-size: 20px; color: var(--ink); }
  .tranche-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; margin-bottom: 22px; }
  .tranche-card {
    background: var(--card);
    border: 1px solid var(--hairline);
    border-top: 3.5px solid var(--green-mid);
    border-radius: 10px;
    padding: 18px 20px;
  }
  .tranche-card.t3 { border-top-color: var(--brass); }
  .tc-top { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 10px; gap: 8px; }
  .tc-pct { font-size: 16px; font-weight: 700; color: var(--green); }
  .tranche-card.t3 .tc-pct { color: var(--brass); }
  .tc-range { font-size: 18px; font-weight: 800; color: var(--ink); font-variant-numeric: tabular-nums; }
  .tc-note { font-size: 14px; color: var(--ink-2); line-height: 1.62; }

  .rr-strip {
    display: grid;
    grid-template-columns: 1.2fr 1fr;
    gap: 24px;
    align-items: center;
    padding-top: 20px;
    border-top: 1px solid var(--hairline);
  }
  .rr-bars { display: grid; gap: 12px; }
  .rr-line { display: grid; grid-template-columns: 170px 1fr 84px; align-items: center; gap: 12px; font-size: 14px; font-weight: 600; }
  .rr-track { height: 12px; background: var(--paper-deep); border-radius: 99px; overflow: hidden; }
  .rr-fill { height: 100%; border-radius: 99px; }
  .risk-mini-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .rm-cell {
    background: var(--card);
    border: 1px solid var(--hairline);
    border-radius: 8px;
    padding: 12px 15px;
    font-size: 13px;
    color: var(--muted);
    font-weight: 600;
  }
  .rm-cell strong { display: block; font-size: 16px; margin-top: 4px; font-variant-numeric: tabular-nums; }

  /* SEC Audit Cards */
  .audit-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
  .audit-card {
    border-radius: 12px;
    padding: 26px 28px;
    border: 1px solid var(--hairline);
    background: var(--card-soft);
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .audit-card.risk { border-left: 4px solid var(--red-mid); background: #FEF9F8; border-color: var(--red-border); }
  .audit-card.warn { border-left: 4px solid var(--amber-mid); background: #FEFBF4; border-color: var(--amber-border); }
  .audit-card.clear { border-left: 4px solid var(--green-mid); background: #F5FBF7; border-color: var(--green-border); }
  .audit-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
  .audit-title { margin: 0; font-size: 16.5px; font-weight: 700; color: var(--ink); line-height: 1.45; }
  .audit-list { margin: 0; padding-left: 18px; font-size: 14.5px; color: var(--ink-2); line-height: 1.72; display: grid; gap: 8px; }
  .audit-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: auto; padding-top: 6px; }
  .audit-chip {
    font-size: 12.5px;
    font-weight: 700;
    background: #FFFFFF;
    border: 1px solid var(--hairline-strong);
    padding: 4px 10px;
    border-radius: 5px;
    color: var(--ink);
    font-variant-numeric: tabular-nums;
  }

  /* Macro & Sentiment Radar */
  .macro-row-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; margin-bottom: 18px; }
  .macro-row-2 { display: grid; grid-template-columns: repeat(2, 1fr); gap: 18px; }
  .macro-card {
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: 10px;
    padding: 20px 22px;
  }
  .macro-card.red { border-top: 3.5px solid var(--red-mid); }
  .macro-card.amber { border-top: 3.5px solid var(--amber-mid); }
  .macro-card.green { border-top: 3.5px solid var(--green-mid); }
  .macro-k { font-size: 13.5px; color: var(--muted); font-weight: 700; }
  .macro-v { font-size: 26px; font-weight: 800; margin: 6px 0 8px; font-variant-numeric: tabular-nums; }
  .macro-d { font-size: 14px; color: var(--ink-2); line-height: 1.6; }

  /* Timeline & Redlines */
  .tl-stack { display: grid; gap: 14px; }
  .tl-row {
    display: grid;
    grid-template-columns: 132px 1fr;
    gap: 16px;
    align-items: start;
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: 10px;
    padding: 16px 18px;
  }
  .tl-date {
    font-size: 13px;
    font-weight: 700;
    color: var(--navy);
    background: var(--navy-soft);
    padding: 5px 10px;
    border-radius: 6px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .tl-row.crit .tl-date { background: var(--red-soft); color: var(--red); }
  .tl-body { font-size: 14.5px; color: var(--ink-2); line-height: 1.68; }
  .tl-body strong { color: var(--ink); }

  .redline-panel {
    background: #FEF8F7;
    border: 1.5px solid var(--red-border);
    border-radius: 12px;
    padding: 24px 26px;
  }
  .redline-panel h3 { margin: 0 0 16px; font-family: var(--serif); font-size: 19px; color: var(--red); }
  .rl-list { margin: 0; padding: 0; list-style: none; display: grid; gap: 14px; }
  .rl-list li {
    display: grid;
    grid-template-columns: 28px 1fr;
    gap: 12px;
    font-size: 14.5px;
    color: var(--ink-2);
    line-height: 1.66;
    padding-bottom: 12px;
    border-bottom: 1px dashed rgba(192, 57, 43, 0.24);
  }
  .rl-list li:last-child { border-bottom: none; padding-bottom: 0; }
  .rl-num {
    width: 26px; height: 26px; border-radius: 50%;
    background: var(--red-mid); color: #fff;
    font-size: 13px; font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center;
    margin-top: 2px;
  }

  /* Editorial Footer */
  .editorial-footer {
    background: var(--card-soft);
    border: 1px solid var(--hairline);
    border-radius: var(--radius);
    padding: 26px 30px;
    font-size: 13.5px;
    color: var(--muted);
    line-height: 1.72;
  }
  .editorial-footer h4 { margin: 0 0 12px; font-family: var(--serif); font-size: 17px; color: var(--ink); }
  .src-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 28px; margin-bottom: 14px; }
  .legal-line { padding-top: 14px; border-top: 1px solid var(--hairline); color: var(--ink-2); }

  /* Interactive Tooltip */
  .chart-tooltip {
    position: fixed;
    pointer-events: none;
    z-index: 999;
    background: rgba(15, 23, 42, 0.96);
    color: #FFFFFF;
    padding: 11px 15px;
    border-radius: 8px;
    font-size: 13.5px;
    line-height: 1.58;
    box-shadow: var(--shadow-float);
    max-width: 320px;
    opacity: 0;
    transition: opacity .12s ease;
  }
  .chart-tooltip.show { opacity: 1; }
  .chart-tooltip strong { color: #F5CE74; }

  /* Responsive: Tablet & Mobile (390px) */
  @media (max-width: 1060px) {
    .cover-hero, .grid-2, .audit-grid, .rr-strip, .src-grid, .macro-row-2 { grid-template-columns: 1fr; }
    .kpi-strip { grid-template-columns: repeat(2, 1fr) !important; }
    .kpi-item { border-bottom: 1px solid var(--hairline); }
    .kpi-item:last-child { grid-column: 1 / -1; border-right: none; }
    .quality-grid, .seg-cards-grid, .tranche-grid, .macro-row-3, .macro-grid-auto { grid-template-columns: repeat(2, 1fr) !important; }
  }

  @media (max-width: 720px) {
    html { font-size: 15px; }
    .top-bar-inner { padding: 10px 14px; flex-wrap: wrap; gap: 8px; }
    .brand-sub { display: none; }
    .toc-nav { order: 3; width: 100%; padding-top: 8px; border-top: 1px solid var(--hairline); }
    .toc-link { padding: 6px 10px; font-size: 13px; }
    .icon-btn { min-height: 40px; padding: 6px 10px; font-size: 12.5px; }
    .icon-btn .btn-txt-hide-sm { display: none; }

    .page-shell { padding: 18px 12px 64px; }
    .cover-card { margin-bottom: 32px; max-width: 100%; overflow: hidden; }
    .cover-topbar { padding: 12px 16px; font-size: 12.5px; }
    .cover-hero { padding: 20px 16px; gap: 22px; }
    .cover-title { font-size: 28px; }
    .cover-subtitle { font-size: 14.5px; }
    .price-figure { font-size: 36px; }
    .editorial-thesis { padding: 14px 16px; font-size: 14.5px; }
    .verdict-panel { padding: 18px 16px; }
    .verdict-seal-cn { font-size: 22px; }
    .kpi-item { padding: 15px 16px; }
    .kpi-num { font-size: 21px; }

    .report-sec { padding: 22px 16px; margin-bottom: 32px; max-width: 100%; overflow: hidden; }
    .sec-title { font-size: 21px; }
    .chart-card { padding: 16px 14px; }
    .quality-grid, .seg-cards-grid, .tranche-grid, .macro-row-3, .macro-grid-auto { grid-template-columns: 1fr !important; }
    .rr-line { grid-template-columns: 128px 1fr 68px; font-size: 13px; }
    .risk-mini-grid { grid-template-columns: 1fr; }
    .tl-row { grid-template-columns: 1fr; gap: 8px; }
    .tl-date { width: fit-content; }
    .seg-bar { height: 42px; }
    .seg-slice { font-size: 12.5px; padding: 0 4px; }

    .mobile-scroll-hint { display: block; }
    .svg-scroll-wrap svg.wide-svg { min-width: 820px; }
    .svg-scroll-wrap svg.med-svg { min-width: 680px; }
  }

  /* Clean Print / Export PDF */
  @media print {
    body { background: #fff !important; }
    .read-progress, .top-bar, .mobile-scroll-hint, .fictional-banner { display: none !important; }
    .page-shell { max-width: 100%; padding: 0; }
    .cover-card, .report-sec, .editorial-footer, .chart-card {
      box-shadow: none !important;
      break-inside: avoid;
      page-break-inside: avoid;
    }
  }
"""

JS_RUNTIME = """
<script>
(function () {
  function updateScrollState() {
    var doc = document.documentElement;
    var scrollTop = window.scrollY || doc.scrollTop || 0;
    var maxScroll = Math.max(1, doc.scrollHeight - window.innerHeight);
    var pct = Math.min(100, Math.max(0, (scrollTop / maxScroll) * 100));
    var bar = document.getElementById('read-progress');
    if (bar) bar.style.width = pct.toFixed(1) + '%';

    var links = document.querySelectorAll('#toc-equity .toc-link');
    var currentId = null;
    links.forEach(function (link) {
      var targetId = link.getAttribute('href').slice(1);
      var sec = document.getElementById(targetId);
      if (sec) {
        var rect = sec.getBoundingClientRect();
        if (rect.top <= 185) currentId = targetId;
      }
    });
    if (!currentId && links.length) currentId = links[0].getAttribute('href').slice(1);
    links.forEach(function (link) {
      link.classList.toggle('active', link.getAttribute('href') === '#' + currentId);
    });
  }
  window.addEventListener('scroll', updateScrollState, { passive: true });
  window.addEventListener('resize', updateScrollState, { passive: true });
  updateScrollState();

  var tip = document.getElementById('chart-tooltip');
  if (tip) {
    document.querySelectorAll('[data-tip]').forEach(function (el) {
      el.addEventListener('mouseenter', function (e) {
        tip.innerHTML = el.getAttribute('data-tip');
        tip.classList.add('show');
        moveTip(e);
      });
      el.addEventListener('mousemove', moveTip);
      el.addEventListener('mouseleave', function () { tip.classList.remove('show'); });
    });
  }
  function moveTip(e) {
    if (!tip) return;
    var pad = 14;
    var x = e.clientX + pad;
    var y = e.clientY + pad;
    var r = tip.getBoundingClientRect();
    if (x + r.width > window.innerWidth - 12) x = e.clientX - r.width - pad;
    if (y + r.height > window.innerHeight - 12) y = e.clientY - r.height - pad;
    tip.style.left = Math.max(8, x) + 'px';
    tip.style.top = Math.max(8, y) + 'px';
  }
})();
</script>
"""


def render_report(data: dict[str, Any]) -> str:
    meta = data.get("meta") or {}
    ticker = str(meta.get("ticker") or "STOCK").upper()
    company = str(meta.get("company_name") or ticker)
    report_date = str(meta.get("report_date") or "")
    monogram = str(meta.get("brand_monogram") or ticker[:2]).upper()
    page_title = meta.get("page_title") or f"{ticker} ({company}) · 机构级股票深度研报 · {report_date}"

    toc_links = [
        ("#eq-cover", "总览"),
        ("#eq-ladder", "期权区位"),
        ("#eq-fin", "财务与同业"),
        ("#eq-sec", "SEC审计"),
        ("#eq-consensus", "共识与13F"),
        ("#eq-redline", "催化与红线"),
    ]
    toc_html = "\n".join(
        f'<a class="toc-link{" active" if i == 0 else ""}" href="{href}">{label}</a>'
        for i, (href, label) in enumerate(toc_links)
    )

    body_sections = "\n".join(
        [
            render_cover(data),
            render_section_ladder(data),
            render_section_financials(data),
            render_section_sec_audit(data),
            render_section_consensus_macro(data),
            render_section_catalysts_redlines(data),
            render_footer(data),
        ]
    )

    # 虚构演示情景横幅：payload 声明 meta.fictional=true 时在报告最顶部
    # 渲染醒目横幅，防止示例数据被误读为真实研报（审计修复点）
    fictional_banner = ""
    if meta.get("fictional"):
        fictional_banner = (
            '<div class="fictional-banner" role="alert">'
            "⚠️ 示例数据 · FICTIONAL DEMO — 本报告为虚构演示情景，全部数字为示例，"
            "非真实市场数据或投资建议"
            "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
<title>{esc(page_title)}</title>
<style>
{CSS_STYLES}
</style>
</head>
<body>

<div id="read-progress" class="read-progress"></div>
{fictional_banner}

<nav class="top-bar" aria-label="主导航">
  <div class="top-bar-inner">
    <div class="brand-stamp">
      <span class="brand-mark">{esc(monogram)}</span>
      <div class="brand-meta">
        <span class="brand-title">{esc(ticker)}{" · " + esc(report_date) if report_date else ""}</span>
        <span class="brand-sub">INSTITUTIONAL RESEARCH</span>
      </div>
    </div>

    <div class="toc-nav" aria-label="章节跳转">
      <div id="toc-equity" class="toc-group">
        {toc_html}
      </div>
    </div>

    <div class="top-actions">
      <button class="icon-btn" onclick="window.print()" title="打印或另存为 PDF">
        <svg viewBox="0 0 24 24"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>
        <span class="btn-txt-hide-sm">导出 PDF</span>
      </button>
    </div>
  </div>
</nav>

<main class="page-shell">
{body_sections}
</main>

<div id="chart-tooltip" class="chart-tooltip" role="tooltip"></div>
{JS_RUNTIME}
</body>
</html>
"""


def validate_payload(data: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    meta = data.get("meta")
    if not isinstance(meta, dict):
        warnings.append("Missing required top-level object: meta")
    else:
        for req in ("ticker", "company_name", "report_date", "current_price"):
            if not meta.get(req):
                warnings.append(f"meta.{req} is missing or empty")
    if not data.get("verdict"):
        warnings.append("Missing top-level object: verdict")
    if not (data.get("financials") or {}).get("quarterly_revenue_margin"):
        warnings.append("financials.quarterly_revenue_margin is empty (placeholder will be rendered)")
    if not (data.get("price_ladder") or {}).get("oi_walls"):
        warnings.append("price_ladder.oi_walls is empty (options walls degraded gracefully)")
    if not (data.get("institutional_13f") or {}).get("top_holders"):
        warnings.append("institutional_13f.top_holders is empty (13F table degraded gracefully)")
    return warnings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render a structured US stock research JSON file into a standalone flagship HTML report."
    )
    parser.add_argument("input_json", help="Path to structured research JSON file")
    parser.add_argument(
        "-o", "--output",
        help="Output HTML file path (default: same stem with .html extension)",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Print schema completeness warnings before rendering",
    )
    args = parser.parse_args()

    in_path = Path(args.input_json)
    if not in_path.is_file():
        print(f"Error: input JSON not found: {in_path}", file=sys.stderr)
        return 1

    # parse_constant 将 NaN/Infinity 映射为 None —— 下游按缺失字段优雅降级，
    # 防止 '$nan' 文本或坐标轴比例失真（审计修复点）
    data = json.loads(
        in_path.read_text(encoding="utf-8"),
        parse_constant=lambda _c: None,
    )
    if args.validate:
        warns = validate_payload(data)
        for w in warns:
            print(f"[WARN] {w}", file=sys.stderr)

    html_out = render_report(data)
    out_path = Path(args.output) if args.output else in_path.with_suffix(".html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8", newline="\n")
    print(f"Generated HTML report: {out_path} ({len(html_out.encode('utf-8')):,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
