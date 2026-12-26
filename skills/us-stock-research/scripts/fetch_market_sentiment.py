#!/usr/bin/env python3
"""
免费市场情绪、传统机构仓位与个股期权链数据采集脚本（只读、免 API Key、零第三方依赖）

覆盖数据源：
1. FRED（IPv4 直连 CSV）：高收益债信用利差 BAMLH0A0HYM2、10Y 美债 DGS10、10Y-2Y 利差 T10Y2Y、
   VIXCLS、芝加哥联储金融条件指数 NFCI（最新值 + 近 5 期 / 近 1 月变动）。
2. CFTC 官方每周 COT（TFF 金融期货 FinFutWk.txt）：E-MINI S&P 500 与 NASDAQ MINI 的
   Asset Manager（传统资管）与 Leveraged Funds（对冲/杠杆基金）多空及净头寸。
3. CNN Fear & Greed 官方 JSON：总分、评级及 7 个子指标评分。
4. CBOE 每日全市场 Put/Call 统计：自动回溯最近 6 个自然日，输出 Total / Index / Equity / ETP。
5. CBOE 个股延迟期权链与报价（传入 TICKER 时）：汇总 IV30、总 Call/Put 成交量与 OI 及 Put/Call 比、
   近月及全到期日 Top Call OI Wall（压力位）与 Top Put OI Wall（支撑位），并自动校验 CDN 快照时效。
6. NAAIM 明确说明：NAAIM 自 2026 年起已转为付费订阅制，脚本不编造数值。

风控说明：
- 纯只读公开 GET 请求，免 API Key，零第三方依赖，各数据源并发抓取且独立降级。
- 仅用于投研决策辅助，不执行任何下单或资金操作。

用法：
  python scripts/fetch_market_sentiment.py
  python scripts/fetch_market_sentiment.py TTWO
  python scripts/fetch_market_sentiment.py NVDA --json
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
import datetime as dt
import io
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

FRED_SERIES: list[tuple[str, str, str, str]] = [
    ("BAMLH0A0HYM2", "高收益债 OAS 信用利差", "%", "日频（T+1）"),
    ("DGS10", "10Y 美债收益率", "%", "日频（T+1）"),
    ("T10Y2Y", "10Y-2Y 美债利差", "%", "日频（T+1）"),
    ("VIXCLS", "CBOE VIX 收盘", "", "日频（T+1）"),
    ("NFCI", "芝加哥联储金融条件指数", "", "周频（滞后约 1 周，负值=宽松）"),
]

CNN_SUB_LABELS: list[tuple[str, str]] = [
    ("market_momentum_sp500", "市场动量 (S&P 500 vs 125DMA)"),
    ("stock_price_strength", "股价强度 (52周新高/新低)"),
    ("stock_price_breadth", "市场宽度 (McClellan 成交量)"),
    ("put_call_options", "期权 Put/Call 情绪"),
    ("market_volatility_vix", "市场波动率 (VIX)"),
    ("junk_bond_demand", "高收益债需求 (信用利差)"),
    ("safe_haven_demand", "避险需求 (股债 20 日收益差)"),
]

CFTC_TARGETS: dict[str, str] = {
    "13874A": "E-MINI S&P 500",
    "209742": "NASDAQ MINI",
}

OCC_RE = re.compile(r"^([A-Z0-9]+?)(\d{6})([CP])(\d{8})$")


def http_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 25,
    force_ipv4: bool = False,
    send_chrome_ua: bool = True,
    retries: int = 3,
) -> tuple[bool, int | None, str]:
    """带指数退避重试的 HTTP 获取（审计修复：原先单次请求即成败）。

    429/5xx/网络错误重试，403/404 不重试；保持原 curl 优先、urllib 兜底
    的双路径与返回 schema 不变。
    """
    last_status: int | None = None
    last_err = "no attempt"
    for attempt in range(max(1, retries)):
        ok, status, body_or_err = _http_get_once(
            url, headers, timeout, force_ipv4, send_chrome_ua
        )
        if ok:
            return True, status, body_or_err
        last_status, last_err = status, body_or_err
        if status in (403, 404):
            break  # 客户端错误重试无意义
        if attempt < retries - 1:
            time.sleep(min(1.0 * (2 ** attempt), 8.0))
    return False, last_status, last_err


def _http_get_once(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 25,
    force_ipv4: bool = False,
    send_chrome_ua: bool = True,
) -> tuple[bool, int | None, str]:
    """优先使用系统 curl（稳定支持 IPv4 强制与 307 重定向），缺失时降级 urllib。"""
    req_headers: dict[str, str] = {}
    if send_chrome_ua:
        req_headers["User-Agent"] = CHROME_UA
    if headers:
        req_headers.update(headers)

    curl_bin = shutil.which("curl")
    if curl_bin:
        cmd = [
            curl_bin,
            "-sS",
            "-L",
            "--max-time",
            str(timeout),
            "-w",
            "\n%{http_code}",
        ]
        if force_ipv4:
            cmd.append("-4")
        for k, v in req_headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout + 5,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or "").strip() or f"curl exit {proc.returncode}"
                return False, None, err_msg
            body, sep, code_str = proc.stdout.rpartition("\n")
            if not sep:
                return False, None, "unexpected curl output"
            try:
                status = int(code_str.strip())
            except ValueError:
                return False, None, f"invalid status: {code_str.strip()}"
            if 200 <= status < 300:
                return True, status, body
            return False, status, f"HTTP {status}"
        except Exception as exc:
            return False, None, str(exc)

    # Fallback: urllib
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read().decode("utf-8", errors="replace")
            return True, status, body
    except urllib.error.HTTPError as exc:
        return False, exc.code, f"HTTP {exc.code}"
    except Exception as exc:
        return False, None, str(exc)


def fetch_fred_series(series_id: str, label: str, unit: str, freq: str) -> dict[str, Any]:
    cosd = (dt.date.today() - dt.timedelta(days=120)).isoformat()
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={cosd}"
    ok, status, text = http_get(url, timeout=30, force_ipv4=True, send_chrome_ua=False)
    if not ok:
        return {
            "series_id": series_id,
            "label": label,
            "unit": unit,
            "frequency": freq,
            "ok": False,
            "error": text,
        }

    rows: list[tuple[dt.date, float]] = []
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2:
        return {
            "series_id": series_id,
            "label": label,
            "unit": unit,
            "frequency": freq,
            "ok": False,
            "error": "invalid CSV header",
        }
    for row in reader:
        if len(row) < 2:
            continue
        d_str, v_str = row[0].strip(), row[1].strip()
        if not v_str or v_str == ".":
            continue
        try:
            d_val = dt.date.fromisoformat(d_str)
            v_val = float(v_str)
            rows.append((d_val, v_val))
        except ValueError:
            continue

    if not rows:
        return {
            "series_id": series_id,
            "label": label,
            "unit": unit,
            "frequency": freq,
            "ok": False,
            "error": "no valid observations",
        }

    latest_date, latest_val = rows[-1]
    prev5_date, prev5_val = rows[-6] if len(rows) >= 6 else rows[0]
    chg5 = round(latest_val - prev5_val, 4)

    target_1m = latest_date - dt.timedelta(days=30)
    prev1m_date, prev1m_val = rows[0]
    for d_val, v_val in rows:
        if d_val <= target_1m:
            prev1m_date, prev1m_val = d_val, v_val
        else:
            break
    chg1m = round(latest_val - prev1m_val, 4)

    return {
        "series_id": series_id,
        "label": label,
        "unit": unit,
        "frequency": freq,
        "ok": True,
        "latest_date": latest_date.isoformat(),
        "latest_value": latest_val,
        "prev_5_date": prev5_date.isoformat(),
        "prev_5_value": prev5_val,
        "change_5_obs": chg5,
        "prev_1m_date": prev1m_date.isoformat(),
        "prev_1m_value": prev1m_val,
        "change_1m": chg1m,
        "recent_5": [{"date": d.isoformat(), "value": v} for d, v in rows[-5:]],
    }


def _to_int(val: str) -> int | None:
    s = val.strip()
    if not s or s == ".":
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _to_float(val: str) -> float | None:
    s = val.strip()
    if not s or s == ".":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_cftc_cot() -> dict[str, Any]:
    url = "https://www.cftc.gov/dea/newcot/FinFutWk.txt"
    ok, status, text = http_get(url, timeout=25)
    if not ok:
        return {"ok": False, "source": url, "error": text}

    found: dict[str, dict[str, Any]] = {}
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 50:
            continue
        code = row[3].strip()
        market_name = row[0].strip()
        matched_label: str | None = None
        if code in CFTC_TARGETS:
            matched_label = CFTC_TARGETS[code]
        elif market_name.upper().startswith("E-MINI S&P 500 -"):
            matched_label = "E-MINI S&P 500"
        elif market_name.upper().startswith("NASDAQ MINI -"):
            matched_label = "NASDAQ MINI"

        if not matched_label:
            continue

        am_long = _to_int(row[11]) or 0
        am_short = _to_int(row[12]) or 0
        am_long_chg = _to_int(row[28])
        am_short_chg = _to_int(row[29])
        lf_long = _to_int(row[14]) or 0
        lf_short = _to_int(row[15]) or 0
        lf_long_chg = _to_int(row[31])
        lf_short_chg = _to_int(row[32])

        found[matched_label] = {
            "market": market_name,
            "cftc_code": code,
            "report_date": row[2].strip(),
            "open_interest": _to_int(row[7]),
            "open_interest_change": _to_int(row[24]),
            "asset_manager": {
                "long": am_long,
                "short": am_short,
                "net": am_long - am_short,
                "long_change": am_long_chg,
                "short_change": am_short_chg,
                "net_change": (am_long_chg - am_short_chg)
                if (am_long_chg is not None and am_short_chg is not None)
                else None,
                "pct_oi_long": _to_float(row[45]),
                "pct_oi_short": _to_float(row[46]),
            },
            "leveraged_funds": {
                "long": lf_long,
                "short": lf_short,
                "net": lf_long - lf_short,
                "long_change": lf_long_chg,
                "short_change": lf_short_chg,
                "net_change": (lf_long_chg - lf_short_chg)
                if (lf_long_chg is not None and lf_short_chg is not None)
                else None,
                "pct_oi_long": _to_float(row[48]),
                "pct_oi_short": _to_float(row[49]),
            },
        }

    if not found:
        return {"ok": False, "source": url, "error": "target contracts not found in FinFutWk.txt"}

    return {"ok": True, "source": url, "contracts": found}


def fetch_cnn_fear_greed() -> dict[str, Any]:
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    ok, status, text = http_get(
        url,
        headers={
            "Referer": "https://edition.cnn.com/",
            "Accept": "application/json, text/plain, */*",
        },
        timeout=20,
    )
    if not ok:
        return {"ok": False, "source": url, "error": text}
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"ok": False, "source": url, "error": f"JSON decode error: {exc}"}

    fg = raw.get("fear_and_greed") or {}
    sub_indicators: list[dict[str, Any]] = []
    for key, label in CNN_SUB_LABELS:
        item = raw.get(key)
        if isinstance(item, dict):
            ts_ms = item.get("timestamp")
            ts_iso = None
            if isinstance(ts_ms, (int, float)):
                ts_iso = dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.timezone.utc).strftime(
                    "%Y-%m-%d %H:%M UTC"
                )
            sub_indicators.append(
                {
                    "key": key,
                    "label": label,
                    "score": round(float(item["score"]), 2) if item.get("score") is not None else None,
                    "rating": item.get("rating"),
                    "updated_utc": ts_iso,
                }
            )

    return {
        "ok": True,
        "source": url,
        "score": round(float(fg["score"]), 2) if fg.get("score") is not None else None,
        "rating": fg.get("rating"),
        "timestamp": fg.get("timestamp"),
        "previous_close": round(float(fg["previous_close"]), 2)
        if fg.get("previous_close") is not None
        else None,
        "previous_1_week": round(float(fg["previous_1_week"]), 2)
        if fg.get("previous_1_week") is not None
        else None,
        "previous_1_month": round(float(fg["previous_1_month"]), 2)
        if fg.get("previous_1_month") is not None
        else None,
        "previous_1_year": round(float(fg["previous_1_year"]), 2)
        if fg.get("previous_1_year") is not None
        else None,
        "sub_indicators": sub_indicators,
    }


def fetch_cboe_daily_pcr() -> dict[str, Any]:
    today = dt.date.today()
    tried: list[str] = []
    for offset in range(6):
        day = (today - dt.timedelta(days=offset)).isoformat()
        url = f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{day}_daily_options"
        ok, status, text = http_get(
            url,
            headers={"Referer": "https://www.cboe.com/"},
            timeout=15,
        )
        tried.append(f"{day}:{status or 'ERR'}")
        if not ok:
            continue
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            continue

        ratios_raw = raw.get("ratios") or []
        ratio_map: dict[str, str] = {}
        for r in ratios_raw:
            name = str(r.get("name") or "").strip().upper()
            val = str(r.get("value") or "").strip()
            if name:
                ratio_map[name] = val

        return {
            "ok": True,
            "date": day,
            "source": url,
            "tried": tried,
            "total": _to_float(ratio_map.get("TOTAL PUT/CALL RATIO", "")),
            "index": _to_float(ratio_map.get("INDEX PUT/CALL RATIO", "")),
            "equity": _to_float(ratio_map.get("EQUITY PUT/CALL RATIO", "")),
            "etp": _to_float(ratio_map.get("EXCHANGE TRADED PRODUCTS PUT/CALL RATIO", "")),
            "vix": _to_float(ratio_map.get("CBOE VOLATILITY INDEX (VIX) PUT/CALL RATIO", "")),
            "spx": _to_float(ratio_map.get("SPX + SPXW + SPXO PUT/CALL RATIO", "")),
        }

    return {
        "ok": False,
        "error": f"no CBOE daily options file found in last 6 calendar days ({', '.join(tried)})",
    }


def _parse_cboe_timestamp(ts_str: str | None) -> dt.date | None:
    if not ts_str:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(ts_str).strip())
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def fetch_cboe_ticker_options(ticker: str) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    opt_url = f"https://cdn.cboe.com/api/global/delayed_quotes/options/{sym}.json"
    quote_url = f"https://cdn.cboe.com/api/global/delayed_quotes/quotes/{sym}.json"
    headers = {
        "Referer": "https://www.cboe.com/",
        "Accept": "application/json, text/plain, */*",
    }

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_opt = pool.submit(http_get, opt_url, headers, 25, False)
        f_q = pool.submit(http_get, quote_url, headers, 15, False)
        opt_ok, _, opt_text = f_opt.result()
        q_ok, _, q_text = f_q.result()

    quote_meta: dict[str, Any] = {}
    if q_ok:
        try:
            q_raw = json.loads(q_text)
            q_data = q_raw.get("data") or {}
            quote_meta = {
                "timestamp": q_raw.get("timestamp"),
                "current_price": q_data.get("current_price"),
                "close": q_data.get("close"),
                "prev_day_close": q_data.get("prev_day_close"),
                "iv30": q_data.get("iv30"),
                "iv30_change": q_data.get("iv30_change"),
                "iv30_change_percent": q_data.get("iv30_change_percent"),
                "last_trade_time": q_data.get("last_trade_time"),
                "source": quote_url,
            }
        except json.JSONDecodeError:
            quote_meta = {}

    if not opt_ok:
        return {
            "ok": False,
            "ticker": sym,
            "source": opt_url,
            "quote": quote_meta or None,
            "error": opt_text,
        }

    try:
        raw = json.loads(opt_text)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "ticker": sym,
            "source": opt_url,
            "quote": quote_meta or None,
            "error": f"JSON decode error: {exc}",
        }

    data = raw.get("data") or {}
    options = data.get("options") or []
    opt_ts = raw.get("timestamp")
    opt_date = _parse_cboe_timestamp(opt_ts)
    quote_date = _parse_cboe_timestamp(quote_meta.get("timestamp"))
    today = dt.date.today()

    stale_days = None
    stale_warning = None
    ref_date = quote_date or today
    if opt_date is not None:
        stale_days = (ref_date - opt_date).days
        if stale_days >= 3:
            stale_warning = (
                f"CBOE options/{sym}.json CDN 快照停留在 {opt_ts}（滞后 {stale_days} 天）；"
                f"实时 IV30/参考价请以 quotes/{sym}.json（{quote_meta.get('timestamp', 'N/A')}）为准，"
                f"下方 OI/成交量分布仅反映 {opt_date.isoformat()} 快照结构。"
            )

    total_call_vol = 0
    total_put_vol = 0
    total_call_oi = 0
    total_put_oi = 0

    by_expiry_calls: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_expiry_puts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_call_oi_by_strike: dict[float, int] = defaultdict(int)
    all_put_oi_by_strike: dict[float, int] = defaultdict(int)
    active_call_oi_by_strike: dict[float, int] = defaultdict(int)
    active_put_oi_by_strike: dict[float, int] = defaultdict(int)

    today_iso = today.isoformat()

    for opt in options:
        code = str(opt.get("option") or "")
        m = OCC_RE.match(code)
        if not m:
            continue
        _, yymmdd, cp, strike_raw = m.groups()
        exp_iso = f"20{yymmdd[0:2]}-{yymmdd[2:4]}-{yymmdd[4:6]}"
        strike = int(strike_raw) / 1000.0
        vol = int(opt.get("volume") or 0)
        oi = int(opt.get("open_interest") or 0)
        iv = opt.get("iv")

        row = {"strike": strike, "oi": oi, "volume": vol, "iv": iv, "option": code}
        if cp == "C":
            total_call_vol += vol
            total_call_oi += oi
            by_expiry_calls[exp_iso].append(row)
            all_call_oi_by_strike[strike] += oi
            if exp_iso >= today_iso:
                active_call_oi_by_strike[strike] += oi
        else:
            total_put_vol += vol
            total_put_oi += oi
            by_expiry_puts[exp_iso].append(row)
            all_put_oi_by_strike[strike] += oi
            if exp_iso >= today_iso:
                active_put_oi_by_strike[strike] += oi

    all_expiries = sorted(set(by_expiry_calls.keys()) | set(by_expiry_puts.keys()))
    active_expiries = [e for e in all_expiries if e >= today_iso]
    near_expiry = active_expiries[0] if active_expiries else (all_expiries[0] if all_expiries else None)

    near_call_walls: list[dict[str, Any]] = []
    near_put_walls: list[dict[str, Any]] = []
    if near_expiry:
        near_call_walls = sorted(
            by_expiry_calls.get(near_expiry, []),
            key=lambda x: (x["oi"], x["volume"]),
            reverse=True,
        )[:5]
        near_put_walls = sorted(
            by_expiry_puts.get(near_expiry, []),
            key=lambda x: (x["oi"], x["volume"]),
            reverse=True,
        )[:5]

    use_call_agg = active_call_oi_by_strike if active_expiries else all_call_oi_by_strike
    use_put_agg = active_put_oi_by_strike if active_expiries else all_put_oi_by_strike
    all_call_walls = [
        {"strike": k, "oi": v}
        for k, v in sorted(use_call_agg.items(), key=lambda kv: kv[1], reverse=True)[:5]
        if v > 0
    ]
    all_put_walls = [
        {"strike": k, "oi": v}
        for k, v in sorted(use_put_agg.items(), key=lambda kv: kv[1], reverse=True)[:5]
        if v > 0
    ]

    pcr_vol = round(total_put_vol / total_call_vol, 3) if total_call_vol > 0 else None
    pcr_oi = round(total_put_oi / total_call_oi, 3) if total_call_oi > 0 else None

    effective_iv30 = quote_meta.get("iv30") if quote_meta.get("iv30") is not None else data.get("iv30")
    effective_price = (
        quote_meta.get("current_price")
        if quote_meta.get("current_price") is not None
        else data.get("current_price")
    )

    return {
        "ok": True,
        "ticker": sym,
        "source": opt_url,
        "quote_source": quote_url if quote_meta else None,
        "options_timestamp": opt_ts,
        "options_last_trade_time": data.get("last_trade_time"),
        "quote_timestamp": quote_meta.get("timestamp"),
        "quote_last_trade_time": quote_meta.get("last_trade_time"),
        "stale_days": stale_days,
        "stale_warning": stale_warning,
        "current_price": effective_price,
        "close": quote_meta.get("close", data.get("close")),
        "iv30": effective_iv30,
        "iv30_change": quote_meta.get("iv30_change", data.get("iv30_change")),
        "iv30_change_percent": quote_meta.get("iv30_change_percent", data.get("iv30_change_percent")),
        "options_chain_iv30": data.get("iv30"),
        "contracts_count": len(options),
        "expiries_count": len(all_expiries),
        "active_expiries_count": len(active_expiries),
        "total_call_volume": total_call_vol,
        "total_put_volume": total_put_vol,
        "put_call_volume_ratio": pcr_vol,
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "put_call_oi_ratio": pcr_oi,
        "near_expiry": near_expiry,
        "near_call_oi_walls": near_call_walls,
        "near_put_oi_walls": near_put_walls,
        "all_expiries_scope": "active_only" if active_expiries else "all_in_snapshot",
        "all_call_oi_walls": all_call_walls,
        "all_put_oi_walls": all_put_walls,
    }


def collect_sentiment_bundle(ticker: str | None = None) -> dict[str, Any]:
    bundle: dict[str, Any] = {
        "sampled_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ticker": ticker.strip().upper().replace(".US", "") if ticker else None,
        "fred": {},
        "cftc_cot": {},
        "cnn_fear_greed": {},
        "cboe_daily_pcr": {},
        "cboe_ticker_options": None,
        "naaim": {
            "status": "paid_only_since_2026",
            "note": (
                "NAAIM Exposure Index 自 2026 年起已转为付费订阅制，官网不再免费公开周度历史与最新数值；"
                "本脚本不编造估算值。免费机构仓位替代指标请参考上方 CFTC 官方 TFF 金融期货持仓（Asset Manager / Leveraged Funds）。"
            ),
        },
    }

    with ThreadPoolExecutor(max_workers=10) as pool:
        fred_futures = {
            sid: pool.submit(fetch_fred_series, sid, label, unit, freq)
            for sid, label, unit, freq in FRED_SERIES
        }
        f_cftc = pool.submit(fetch_cftc_cot)
        f_cnn = pool.submit(fetch_cnn_fear_greed)
        f_pcr = pool.submit(fetch_cboe_daily_pcr)
        f_opt = pool.submit(fetch_cboe_ticker_options, ticker) if ticker else None

        for sid, fut in fred_futures.items():
            bundle["fred"][sid] = fut.result()
        bundle["cftc_cot"] = f_cftc.result()
        bundle["cnn_fear_greed"] = f_cnn.result()
        bundle["cboe_daily_pcr"] = f_pcr.result()
        if f_opt is not None:
            bundle["cboe_ticker_options"] = f_opt.result()

    return bundle


def _fmt_signed(val: float | int | None, digits: int = 2, suffix: str = "") -> str:
    if val is None:
        return "N/A"
    if isinstance(val, int):
        return f"{val:+,}{suffix}"
    return f"{val:+.{digits}f}{suffix}"


def render_markdown(bundle: dict[str, Any]) -> str:
    lines: list[str] = []
    title_suffix = f" + `{bundle['ticker']}` 期权链" if bundle.get("ticker") else ""
    lines.append(f"# 免费市场情绪与机构仓位快照{title_suffix}")
    lines.append(f"- **采样时间 (UTC)**：`{bundle['sampled_at_utc']}` | **属性**：纯只读公开免费源（免 API Key）")

    # 1. FRED
    lines.append("\n## 1. FRED 信用利差与宏观利率（IPv4 官方 CSV）")
    lines.append("| 指标代码 | 名称 | 最新日期 | 最新值 | 近 5 期变动 | 近 1 月变动 | 更新频率 |")
    lines.append("| :--- | :--- | :---: | :---: | :---: | :---: | :--- |")
    for sid, label, unit, freq in FRED_SERIES:
        item = bundle["fred"].get(sid) or {}
        if not item.get("ok"):
            lines.append(f"| `{sid}` | {label} | 降级失败 | `ERR: {item.get('error')}` | - | - | {freq} |")
            continue
        digits = 3 if sid == "NFCI" else 2
        val_s = f"{item['latest_value']:.{digits}f}{unit}"
        c5_s = f"{_fmt_signed(item['change_5_obs'], digits, unit)} (vs {item['prev_5_date']})"
        c1m_s = f"{_fmt_signed(item['change_1m'], digits, unit)} (vs {item['prev_1m_date']})"
        lines.append(f"| `{sid}` | {label} | `{item['latest_date']}` | **{val_s}** | {c5_s} | {c1m_s} | {freq} |")

    # 2. CFTC COT
    lines.append("\n## 2. CFTC 官方每周 COT 机构期货仓位（TFF 金融期货，周频滞后 3 日）")
    cftc = bundle.get("cftc_cot") or {}
    if not cftc.get("ok"):
        lines.append(f"- **降级提示**：抓取失败（`{cftc.get('error')}`）")
    else:
        lines.append("| 合约 | 报告日 | 总未平仓 (OI) | Asset Manager 多/空/净头寸 (周变动) | Leveraged Funds 多/空/净头寸 (周变动) |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for name in ("E-MINI S&P 500", "NASDAQ MINI"):
            c = (cftc.get("contracts") or {}).get(name)
            if not c:
                continue
            am = c["asset_manager"]
            lf = c["leveraged_funds"]
            oi_s = f"{c['open_interest']:,} ({_fmt_signed(c['open_interest_change'])})" if c.get("open_interest") else "N/A"
            am_s = (
                f"多 `{am['long']:,}` / 空 `{am['short']:,}` / **净 `{am['net']:+,}`** "
                f"(周 `{_fmt_signed(am['net_change'])}`, 多占OI `{am['pct_oi_long']}%`)"
            )
            lf_s = (
                f"多 `{lf['long']:,}` / 空 `{lf['short']:,}` / **净 `{lf['net']:+,}`** "
                f"(周 `{_fmt_signed(lf['net_change'])}`, 空占OI `{lf['pct_oi_short']}%`)"
            )
            lines.append(f"| **{name}** (`{c['cftc_code']}`) | `{c['report_date']}` | {oi_s} | {am_s} | {lf_s} |")

    # 3. CNN Fear & Greed
    lines.append("\n## 3. CNN Fear & Greed 市场情绪指标")
    cnn = bundle.get("cnn_fear_greed") or {}
    if not cnn.get("ok"):
        lines.append(f"- **降级提示**：抓取失败（`{cnn.get('error')}`）")
    else:
        lines.append(
            f"- **总分**：**`{cnn.get('score')}`（`{cnn.get('rating')}`）** | 更新时间：`{cnn.get('timestamp')}`"
        )
        lines.append(
            f"- **历史对比**：前收 `{cnn.get('previous_close')}` | 1 周前 `{cnn.get('previous_1_week')}` | "
            f"1 月前 `{cnn.get('previous_1_month')}` | 1 年前 `{cnn.get('previous_1_year')}`"
        )
        lines.append("\n| 子指标 | 评分 | 评级 | 更新时间 |")
        lines.append("| :--- | :---: | :---: | :---: |")
        for sub in cnn.get("sub_indicators") or []:
            lines.append(
                f"| {sub['label']} | `{sub['score']}` | `{sub['rating']}` | `{sub.get('updated_utc') or 'N/A'}` |"
            )

    # 4. CBOE Daily Put/Call
    lines.append("\n## 4. CBOE 每日全市场 Put/Call 统计（盘后 T+1 汇总）")
    pcr = bundle.get("cboe_daily_pcr") or {}
    if not pcr.get("ok"):
        lines.append(f"- **降级提示**：抓取失败（`{pcr.get('error')}`）")
    else:
        lines.append(
            f"- **统计日期**：`{pcr.get('date')}` | "
            f"**Total**: `{pcr.get('total')}` | "
            f"**Index**: `{pcr.get('index')}` | "
            f"**Equity**: `{pcr.get('equity')}` | "
            f"**ETP**: `{pcr.get('etp')}`"
            + (f" | VIX: `{pcr.get('vix')}`" if pcr.get("vix") is not None else "")
        )

    # 5. CBOE Ticker Options
    opt = bundle.get("cboe_ticker_options")
    if opt is not None:
        lines.append(f"\n## 5. CBOE 个股延迟期权链汇总：`{opt.get('ticker')}`（15 分钟延迟，无毫秒扫单流）")
        if not opt.get("ok"):
            lines.append(f"- **降级提示**：期权链抓取失败（`{opt.get('error')}`）")
            if opt.get("quote"):
                q = opt["quote"]
                lines.append(
                    f"- **独立延迟报价兜底**：Price=`${q.get('current_price')}` | IV30=`{q.get('iv30')}%` | "
                    f"更新时间=`{q.get('timestamp')}`"
                )
        else:
            if opt.get("stale_warning"):
                lines.append(f"> ⚠️ **时效警告**：{opt['stale_warning']}")
            iv_chg_s = (
                f"（日变动 `{_fmt_signed(opt.get('iv30_change'), 2)}` / `{_fmt_signed(opt.get('iv30_change_percent'), 2, '%')}`）"
                if opt.get("iv30_change") is not None
                else ""
            )
            lines.append(
                f"- **最新参考价 / IV30**：`${opt.get('current_price')}`（前收 `${opt.get('close')}`） | "
                f"**IV30 = `{opt.get('iv30')}%`**{iv_chg_s} | 报价快照：`{opt.get('quote_timestamp') or opt.get('options_timestamp')}`"
            )
            lines.append(
                f"- **期权链总览**（快照 `{opt.get('options_timestamp')}`，共 `{opt.get('contracts_count')}` 份合约 / `{opt.get('expiries_count')}` 个到期日）："
            )
            lines.append(
                f"  - **总成交量**：Call `{opt.get('total_call_volume', 0):,}` vs Put `{opt.get('total_put_volume', 0):,}` "
                f"→ **Put/Call Vol Ratio = `{opt.get('put_call_volume_ratio')}`**"
            )
            lines.append(
                f"  - **总未平仓 (OI)**：Call `{opt.get('total_call_oi', 0):,}` vs Put `{opt.get('total_put_oi', 0):,}` "
                f"→ **Put/Call OI Ratio = `{opt.get('put_call_oi_ratio')}`**"
            )

            if opt.get("near_expiry"):
                lines.append(f"\n**近月到期日（`{opt['near_expiry']}`）Top OI 墙**：")
                c_walls = ", ".join(
                    f"`${w['strike']:g}` (OI {w['oi']:,}, Vol {w['volume']:,})"
                    for w in opt.get("near_call_oi_walls") or []
                    if w["oi"] > 0
                ) or "无显著 OI"
                p_walls = ", ".join(
                    f"`${w['strike']:g}` (OI {w['oi']:,}, Vol {w['volume']:,})"
                    for w in opt.get("near_put_oi_walls") or []
                    if w["oi"] > 0
                ) or "无显著 OI"
                lines.append(f"- **Top Call OI Wall（近月压力位）**：{c_walls}")
                lines.append(f"- **Top Put OI Wall（近月支撑位）**：{p_walls}")

            scope_cn = "全部未到期合约累计" if opt.get("all_expiries_scope") == "active_only" else "快照内全到期日累计"
            lines.append(f"\n**全到期日（{scope_cn}）Top OI 墙**：")
            ac_walls = ", ".join(
                f"`${w['strike']:g}` (OI {w['oi']:,})" for w in opt.get("all_call_oi_walls") or []
            ) or "无显著 OI"
            ap_walls = ", ".join(
                f"`${w['strike']:g}` (OI {w['oi']:,})" for w in opt.get("all_put_oi_walls") or []
            ) or "无显著 OI"
            lines.append(f"- **Top Call OI Wall（全周期压力位）**：{ac_walls}")
            lines.append(f"- **Top Put OI Wall（全周期支撑位）**：{ap_walls}")

    # 6. NAAIM explicit disclosure
    lines.append("\n## 6. NAAIM 主动管理人敞口与免费源局限提示")
    lines.append(f"- **NAAIM 状态**：`付费订阅制（自 2026 年起）` — {bundle['naaim']['note']}")
    lines.append(
        "- **其他已知局限**：FRED 多数日频指标为 T+1 更新、NFCI 为周频；CFTC COT 每周五公布截至周二持仓（滞后 3 个交易日）；"
        "CBOE 全市场 Put/Call 为盘后日频汇总，个股期权链为 15 分钟延迟（且部分低流动性个股在 CBOE CDN 上可能出现缓存滞后，脚本已自动检测告警），"
        "均不包含实时毫秒级期权扫单流（Sweeps）或暗池大单（Dark Pool Prints）。"
    )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="免费市场情绪/机构仓位/期权链采集脚本（只读免 Key）")
    parser.add_argument("ticker", nargs="?", default=None, help="可选：美股代码，如 TTWO、NVDA")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出原始 JSON")
    args = parser.parse_args()

    bundle = collect_sentiment_bundle(args.ticker)
    if args.as_json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(bundle))
    return 0


if __name__ == "__main__":
    sys.exit(main())
