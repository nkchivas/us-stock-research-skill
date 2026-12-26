#!/usr/bin/env python3
"""
Backpack 美股投研公开数据采集脚本（只读、免 API Key、零第三方依赖）

统一封装 Backpack 官方 Exchange API 与官网公开 wapi 接口，
用于一键拉取单只美股的快照、公司档案、估值、财报预期差、完整财务三表与机构级指标
（含短投真实可用现金/净负债、ROIC/ROCE、EV/EBITDA、EV/FCF、P/FCF、Fwd PEG、
盈利质量 OCF/NI、SBC/回购/增发、CapEx 强度、DIO/DSO/CCC 周转与商誉/递延收入排雷）、
内部人买卖统计/明细、同业对比、SEC 公告、新闻、公司行为、外部 K 线及美股永续衍生品数据；
同时支持观察池批量财报与除息日历排雷模式（earningsCalendar + dividendsCalendar）。

风控说明：
- 纯只读公开 GET 请求，不读取私钥，不执行任何下单或资金操作。
- /wapi/v1/stocks/* 属 Backpack 官网公开接口（非正式 Exchange API 文档接口），
  脚本对每个子接口均做独立容错降级；关键财务数据仍须与 SEC 原文交叉复核。

用法：
  python scripts/fetch_backpack_stock.py SPCX
  python scripts/fetch_backpack_stock.py NVDA --klines 30
  python scripts/fetch_backpack_stock.py SPCX --period annual
  python scripts/fetch_backpack_stock.py SPCX --json
  python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers SPCX,MU,NVDA,MRVL,AMD,MSTR,NFLX,TTWO
  python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers SPCX,MU,NVDA --json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# http_common 与本脚本同目录：脚本被直接执行时 sys.path[0] 已是脚本目录；
# 若被其他入口以模块方式导入（此时 sys.path 可能不含脚本目录），兜底加入。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
import http_common  # noqa: E402

BASE_URL = "https://api.backpack.exchange"
USER_AGENT = "USStockResearch/1.0 (+https://docs.backpack.exchange)"

_BACKPACK_HOST = urllib.parse.urlparse(BASE_URL).netloc
# 全局限速（默认 ≤5.5 req/s）+ 单 host 并发槽（默认 2），替代原先 10 并发裸打单主机
_LIMITER = http_common.RateLimiter()


def fetch_json(path: str, timeout: int = 15) -> tuple[bool, Any]:
    """签名与返回 schema 保持不变：成功 (True, JSON)，失败 (False, 错误字符串)。

    内部委托 http_common.fetch_text：真指数退避重试 429/5xx、尊重 Retry-After、
    403/404 不重试直接报错，并经 _LIMITER 全局限速 + per-host 并发槽。
    """
    url = f"{BASE_URL}{path}"
    try:
        with _LIMITER.throttle(_BACKPACK_HOST):
            text, _headers = http_common.fetch_text(
                url,
                timeout=timeout,
                retries=3,
                headers=http_common.headers_with_ua({"User-Agent": USER_AGENT}),
            )
        return True, json.loads(text)
    except http_common.HttpError as exc:
        return False, f"HTTP {exc.status}"
    except Exception as exc:
        return False, str(exc)


def to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def fmt_num(val: Any, digits: int = 2, suffix: str = "") -> str:
    num = to_float(val)
    if num is None:
        return "N/A" if val in (None, "") else str(val)
    abs_n = abs(num)
    if abs_n >= 1e12:
        return f"{num / 1e12:.{digits}f}T{suffix}"
    if abs_n >= 1e9:
        return f"{num / 1e9:.{digits}f}B{suffix}"
    if abs_n >= 1e6:
        return f"{num / 1e6:.{digits}f}M{suffix}"
    return f"{num:.{digits}f}{suffix}"


def fmt_usd(val: Any, digits: int = 2, signed: bool = False) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    sign = "-" if num < 0 else ("+" if signed and num > 0 else "")
    return f"{sign}${fmt_num(abs(num), digits=digits)}"


def fmt_pct(val: Any, already_percent: bool = False, signed: bool = True) -> str:
    num = to_float(val)
    if num is None:
        return "N/A" if val in (None, "") else str(val)
    if not already_percent:
        num *= 100.0
    sign = "+" if (signed and num > 0) else ""
    return f"{sign}{num:.2f}%"


def fmt_mult(val: Any, digits: int = 2, suffix: str = "x") -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    return f"{num:.{digits}f}{suffix}"


def fmt_days(val: Any, digits: int = 1) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    return f"{num:.{digits}f}d"


def first_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        return obj[0]
    return {}


def sum_field(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [to_float(r.get(key)) for r in rows]
    valid = [v for v in vals if v is not None]
    return sum(valid) if valid else None


def resolve_ref_price(snapshot: dict[str, Any]) -> tuple[Any, str]:
    """参考价优先级：overnightPrice -> fmv -> lastTrade.price -> day.close"""
    if snapshot.get("overnightPrice") is not None:
        return snapshot["overnightPrice"], "overnightPrice"
    if snapshot.get("fmv") is not None:
        return snapshot["fmv"], "fmv"
    last_trade = snapshot.get("lastTrade") or {}
    if isinstance(last_trade, dict) and last_trade.get("price") is not None:
        return last_trade["price"], "lastTrade"
    day = snapshot.get("day") or {}
    if isinstance(day, dict) and day.get("close") is not None:
        return day["close"], "day.close"
    return None, "unknown"


def collect_stock_bundle(
    ticker: str, klines_days: int = 0, period: str = "quarter"
) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    period_norm = "annual" if period == "annual" else "quarter"
    today = dt.date.today()
    sec_from = (today - dt.timedelta(days=365)).isoformat()
    sec_to = today.isoformat()
    now_ts = int(time.time())

    endpoints = {
        "market_status": "/wapi/v1/stocks/marketStatus",
        "overview": f"/wapi/v1/stocks/{sym}",
        "profile": f"/wapi/v1/stocks/{sym}/profile",
        "snapshot": f"/wapi/v1/stocks/snapshots?tickers={urllib.parse.quote(sym)}",
        "stats": f"/wapi/v1/stocks/{sym}/stats",
        "earnings_forecast": f"/wapi/v1/stocks/{sym}/earningsForecast?limit=8",
        "fundamentals": f"/wapi/v1/stocks/{sym}/fundamentals",
        "income_quarter": f"/wapi/v1/stocks/{sym}/incomeStatement?period={period_norm}&limit=5",
        "balance_sheet": f"/wapi/v1/stocks/{sym}/balanceSheetStatement?period={period_norm}&limit=5",
        "cash_flow": f"/wapi/v1/stocks/{sym}/cashFlowStatement?period={period_norm}&limit=5",
        "key_metrics_ttm": f"/wapi/v1/stocks/{sym}/keyMetricsTtm",
        "ratios_ttm": f"/wapi/v1/stocks/{sym}/ratiosTtm",
        "key_metrics_series": f"/wapi/v1/stocks/{sym}/keyMetrics?period={period_norm}&limit=5",
        "ratios_series": f"/wapi/v1/stocks/{sym}/ratios?period={period_norm}&limit=5",
        "insider_statistics": f"/wapi/v1/stocks/{sym}/insider/statistics",
        "insider_transactions": f"/wapi/v1/stocks/{sym}/insider/transactions",
        "related": f"/wapi/v1/stocks/{sym}/related",
        "news": f"/wapi/v1/stocks/news?ticker={urllib.parse.quote(sym)}",
        "sec_filings": f"/wapi/v1/stocks/secFilings?symbol={urllib.parse.quote(sym)}&from={sec_from}&to={sec_to}&limit=10",
        "dividends": f"/wapi/v1/stocks/{sym}/dividends?limit=8",
        "corporate_actions": f"/api/v1/stocks/corporateActions?symbol={urllib.parse.quote(sym)}.US",
        "indicative_quote_bid": f"/api/v1/stockIndicativeQuote?symbol={urllib.parse.quote(sym)}.US&side=Bid&quantity=1",
        "perp_mark": f"/api/v1/markPrices?symbol={urllib.parse.quote(sym)}.US_USDC_PERP",
        "perp_oi": f"/api/v1/openInterest?symbol={urllib.parse.quote(sym)}.US_USDC_PERP",
        "perp_funding": f"/api/v1/fundingRates?symbol={urllib.parse.quote(sym)}.US_USDC_PERP&limit=6",
    }
    if klines_days > 0:
        start_ts = now_ts - klines_days * 86400
        endpoints["external_klines_1d"] = (
            f"/api/v1/klines?symbol={urllib.parse.quote(sym)}.US_USDC"
            f"&interval=1d&startTime={start_ts}&source=External"
        )

    bundle: dict[str, Any] = {
        "ticker": sym,
        "statement_period": period_norm,
        "sampled_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": BASE_URL,
        "data": {},
        "errors": {},
    }

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {key: pool.submit(fetch_json, path) for key, path in endpoints.items()}
        for key, fut in futures.items():
            ok, payload = fut.result()
            if ok:
                bundle["data"][key] = payload
            else:
                bundle["errors"][key] = payload

    return bundle


def parse_ticker_list(raw: str) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for part in raw.split(","):
        sym = part.strip().upper().replace(".US", "")
        if sym and sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def collect_calendar_bundle(
    days: int = 30, tickers: list[str] | None = None, from_date: str = ""
) -> dict[str, Any]:
    start_d = dt.date.fromisoformat(from_date) if from_date else dt.date.today()
    end_d = start_d + dt.timedelta(days=max(days, 1))
    from_s = start_d.isoformat()
    to_s = end_d.isoformat()
    filter_list = tickers or []
    filter_set = set(filter_list)

    endpoints = {
        "earnings_calendar": f"/wapi/v1/stocks/earningsCalendar?from={from_s}&to={to_s}",
        "dividends_calendar": f"/wapi/v1/stocks/dividendsCalendar?from={from_s}&to={to_s}",
    }

    raw_data: dict[str, Any] = {}
    errors: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {key: pool.submit(fetch_json, path) for key, path in endpoints.items()}
        for key, fut in futures.items():
            ok, payload = fut.result()
            if ok:
                raw_data[key] = payload
            else:
                errors[key] = payload

    def _enrich_and_filter(rows: Any) -> tuple[int, list[dict[str, Any]]]:
        if not isinstance(rows, list):
            return 0, []
        total_cnt = len(rows)
        matched: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or "").strip().upper()
            if filter_set and sym not in filter_set:
                continue
            item = dict(row)
            d_str = str(item.get("date") or "")[:10]
            try:
                item["daysUntil"] = (dt.date.fromisoformat(d_str) - start_d).days
            except ValueError:
                item["daysUntil"] = None
            matched.append(item)
        matched.sort(key=lambda r: (str(r.get("date") or "9999-99-99"), str(r.get("symbol") or "")))
        return total_cnt, matched

    earnings_total, earnings_matched = _enrich_and_filter(raw_data.get("earnings_calendar"))
    dividends_total, dividends_matched = _enrich_and_filter(raw_data.get("dividends_calendar"))

    return {
        "mode": "calendar_screening",
        "sampled_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": BASE_URL,
        "window": {"from": from_s, "to": to_s, "days": days},
        "tickers": filter_list,
        "counts": {
            "earnings_total": earnings_total,
            "earnings_matched": len(earnings_matched),
            "dividends_total": dividends_total,
            "dividends_matched": len(dividends_matched),
        },
        "earnings": earnings_matched,
        "dividends": dividends_matched,
        "errors": errors,
    }


def render_calendar_markdown(bundle: dict[str, Any]) -> str:
    win = bundle["window"]
    tickers: list[str] = bundle["tickers"]
    counts = bundle["counts"]
    earnings: list[dict[str, Any]] = bundle["earnings"]
    dividends: list[dict[str, Any]] = bundle["dividends"]
    errors: dict[str, Any] = bundle["errors"]

    lines: list[str] = []
    lines.append(
        f"# Backpack 美股观察池批量财报与除息日历排雷（{win['from']} ~ {win['to']}，未来 {win['days']} 天）"
    )
    lines.append(
        f"- **采样时间 (UTC)**：`{bundle['sampled_at_utc']}` | **来源**：`{bundle['source']}`"
    )
    scope_desc = f"`{', '.join(tickers)}`（共 {len(tickers)} 只）" if tickers else "全市场（未限定标的）"
    lines.append(
        f"- **扫描范围**：{scope_desc} | 全市场原始事件：财报 `{counts['earnings_total']}` 条、除息 `{counts['dividends_total']}` 条 | 命中：财报 `{counts['earnings_matched']}` 条、除息 `{counts['dividends_matched']}` 条"
    )

    if tickers:
        earn_by_sym: dict[str, list[dict[str, Any]]] = {}
        for r in earnings:
            earn_by_sym.setdefault(str(r.get("symbol") or "").upper(), []).append(r)
        div_by_sym: dict[str, list[dict[str, Any]]] = {}
        for r in dividends:
            div_by_sym.setdefault(str(r.get("symbol") or "").upper(), []).append(r)

        lines.append("\n## 1. 标的事件风险状态总览")
        lines.append("| 标的 | 事件风险状态 | 近期财报日（距今） | 财报一致预期（EPS / 营收） | 近期除息日（距今） | 每股分红 / 支付日 |")
        lines.append("| :--- | :--- | :---: | :---: | :---: | :---: |")
        for sym in tickers:
            e_list = earn_by_sym.get(sym, [])
            d_list = div_by_sym.get(sym, [])
            e0 = e_list[0] if e_list else None
            d0 = d_list[0] if d_list else None

            if e0 and d0:
                d_until = e0.get("daysUntil")
                status = "🔴 高危（7日内财报+除息）" if (d_until is not None and d_until <= 7) else "🟠 预警（财报+除息）"
            elif e0:
                d_until = e0.get("daysUntil")
                status = "🔴 高危（7日内财报）" if (d_until is not None and d_until <= 7) else "🟠 预警（窗口内财报）"
            elif d0:
                status = "🟡 注意（窗口内除息）"
            else:
                status = "🟢 暂无事件"

            if e0:
                e_days = f"T+{e0['daysUntil']}d" if e0.get("daysUntil") is not None else "N/A"
                e_date_col = f"`{e0.get('date', 'N/A')}` ({e_days})"
                e_est_col = f"{fmt_usd(e0.get('epsEstimated'))} / {fmt_usd(e0.get('revenueEstimated'))}"
            else:
                e_date_col = "-"
                e_est_col = "-"

            if d0:
                d_days = f"T+{d0['daysUntil']}d" if d0.get("daysUntil") is not None else "N/A"
                d_date_col = f"`{d0.get('date', 'N/A')}` ({d_days})"
                pay_s = d0.get("paymentDate") or "N/A"
                d_val_col = f"{fmt_usd(d0.get('dividend'))} / {pay_s}"
            else:
                d_date_col = "-"
                d_val_col = "-"

            lines.append(
                f"| `{sym}` | {status} | {e_date_col} | {e_est_col} | {d_date_col} | {d_val_col} |"
            )

    lines.append("\n## 2. 财报日历明细（Earnings Calendar）")
    if earnings:
        display_e = earnings if tickers else earnings[:50]
        lines.append("| 财报日 | 距今 | 标的 | EPS 一致预期 | 营收一致预期 | 更新时间 |")
        lines.append("| :---: | :---: | :--- | :---: | :---: | :---: |")
        for r in display_e:
            du = f"T+{r['daysUntil']}d" if r.get("daysUntil") is not None else "N/A"
            lines.append(
                f"| `{r.get('date', 'N/A')}` | {du} | `{r.get('symbol', 'N/A')}` | "
                f"{fmt_usd(r.get('epsEstimated'))} | {fmt_usd(r.get('revenueEstimated'))} | {r.get('lastUpdated', 'N/A')} |"
            )
        if not tickers and len(earnings) > 50:
            lines.append(f"\n*（仅展示前 50 条，共 {len(earnings)} 条；完整数据请加 `--tickers` 或 `--json`）*")
    else:
        lines.append("- 当前窗口内未检出匹配财报事件。")

    lines.append("\n## 3. 除息日历明细（Dividends Calendar）")
    if dividends:
        display_d = dividends if tickers else dividends[:50]
        lines.append("| 除息日 | 距今 | 标的 | 每股分红 | 股息率 | 频率 | 登记日 | 支付日 |")
        lines.append("| :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: |")
        for r in display_d:
            du = f"T+{r['daysUntil']}d" if r.get("daysUntil") is not None else "N/A"
            dy = fmt_pct(r.get("dividendYield"), already_percent=True, signed=False)
            lines.append(
                f"| `{r.get('date', 'N/A')}` | {du} | `{r.get('symbol', 'N/A')}` | "
                f"{fmt_usd(r.get('dividend'))} | {dy} | {r.get('frequency') or 'N/A'} | "
                f"{r.get('recordDate') or 'N/A'} | {r.get('paymentDate') or 'N/A'} |"
            )
        if not tickers and len(dividends) > 50:
            lines.append(f"\n*（仅展示前 50 条，共 {len(dividends)} 条；完整数据请加 `--tickers` 或 `--json`）*")
    else:
        lines.append("- 当前窗口内未检出匹配除息事件。")

    if errors:
        lines.append("\n## 接口降级/未覆盖提示")
        for k, v in errors.items():
            lines.append(f"- `{k}`: `{v}`")

    return "\n".join(lines)


def _render_financial_quality_section(bundle: dict[str, Any], lines: list[str]) -> None:
    data = bundle["data"]
    period_norm = bundle.get("statement_period", "quarter")
    km_ttm = first_dict(data.get("key_metrics_ttm"))
    rt_ttm = first_dict(data.get("ratios_ttm"))
    km_series = data.get("key_metrics_series") if isinstance(data.get("key_metrics_series"), list) else []
    rt_series = data.get("ratios_series") if isinstance(data.get("ratios_series"), list) else []
    bs_list = data.get("balance_sheet") if isinstance(data.get("balance_sheet"), list) else []
    cf_list = data.get("cash_flow") if isinstance(data.get("cash_flow"), list) else []
    fund = data.get("fundamentals") if isinstance(data.get("fundamentals"), dict) else {}

    km0 = km_series[0] if km_series else {}
    rt0 = rt_series[0] if rt_series else {}
    bs0 = bs_list[0] if bs_list else {}
    cf0 = cf_list[0] if cf_list else {}

    lines.append("\n## 3. 财务质量、现金流与股东回报")

    has_new = any([km_ttm, rt_ttm, bs0, cf0])
    if not has_new:
        # 降级回退至旧 fundamentals 汇总接口
        ratios = fund.get("ratios") or []
        bs_old = fund.get("balanceSheets") or []
        r0 = first_dict(ratios)
        b0 = first_dict(bs_old)
        if r0:
            lines.append(
                f"- **财务比率（{r0.get('date', 'N/A')}，fundamentals 降级口径）**：ROE `{fmt_pct(r0.get('returnOnEquity'))}` | ROA `{fmt_pct(r0.get('returnOnAssets'))}` | 流动比率 `{fmt_num(r0.get('currentRatio'))}` | 负债权益比 `{fmt_num(r0.get('debtToEquity'))}` | PB `{fmt_num(r0.get('priceToBook'))}x` | 股息率 `{fmt_pct(r0.get('dividendYield'), signed=False)}`"
            )
        if b0:
            lines.append(
                f"- **最近季报资产负债（FY{b0.get('fiscalYear', '')} {b0.get('fiscalPeriod', '')}）**：现金 `{fmt_usd(b0.get('cashAndEquivalents'))}` | 流动资产 `{fmt_usd(b0.get('currentAssets'))}` | 流动负债 `{fmt_usd(b0.get('currentLiabilities'))}` | 长期负债 `{fmt_usd(b0.get('longTermDebt'))}` | 股东权益 `{fmt_usd(b0.get('totalEquity'))}`"
            )
        return

    # 3.1 机构级估值与资本回报（TTM）
    if km_ttm or rt_ttm:
        fwd_peg_ttm = to_float(rt_ttm.get("forwardPriceToEarningsGrowthRatioTTM"))
        fwd_peg_q = to_float(rt0.get("forwardPriceToEarningsGrowthRatio"))
        if fwd_peg_ttm is None or fwd_peg_ttm == 0:
            if fwd_peg_q is not None and fwd_peg_q != 0:
                fwd_peg_s = f"N/A（TTM=0；最新单期 {fwd_peg_q:.2f}x）"
            else:
                fwd_peg_s = "N/A"
        else:
            fwd_peg_s = f"{fwd_peg_ttm:.2f}x"

        iq_ttm = to_float(km_ttm.get("incomeQualityTTM"))
        iq_q = to_float(km0.get("incomeQuality"))
        if iq_ttm is None:
            iq_s = "N/A"
        elif iq_ttm < 0 and iq_q is not None:
            iq_s = f"{iq_ttm:.2f}x（TTM 净利为负；最新单期 {iq_q:.2f}x）"
        else:
            iq_s = f"{iq_ttm:.2f}x"

        lines.append(
            f"- **机构级估值 (TTM)**：EV `{fmt_usd(km_ttm.get('enterpriseValueTTM', rt_ttm.get('enterpriseValueTTM')))}` | "
            f"EV/EBITDA `{fmt_mult(km_ttm.get('evToEBITDATTM'))}` | EV/FCF `{fmt_mult(km_ttm.get('evToFreeCashFlowTTM'))}` | "
            f"EV/Sales `{fmt_mult(km_ttm.get('evToSalesTTM'))}` | P/FCF `{fmt_mult(rt_ttm.get('priceToFreeCashFlowRatioTTM'))}` | "
            f"Fwd PEG `{fwd_peg_s}` | FCF Yield `{fmt_pct(km_ttm.get('freeCashFlowYieldTTM'))}`"
        )
        lines.append(
            f"- **资本回报与盈利质量 (TTM)**：ROIC `{fmt_pct(km_ttm.get('returnOnInvestedCapitalTTM'))}` | "
            f"ROCE `{fmt_pct(km_ttm.get('returnOnCapitalEmployedTTM'))}` | ROE `{fmt_pct(km_ttm.get('returnOnEquityTTM'))}` | "
            f"EBITDA 利润率 `{fmt_pct(rt_ttm.get('ebitdaMarginTTM'), signed=False)}` | 有效税率 `{fmt_pct(rt_ttm.get('effectiveTaxRateTTM'), signed=False)}` | "
            f"每股 FCF `{fmt_usd(rt_ttm.get('freeCashFlowPerShareTTM'))}` | 盈利质量 (OCF/NI) `{iq_s}`"
        )
        lines.append(
            f"- **研发、CapEx 与 SBC 强度 (TTM)**：SBC/营收 `{fmt_pct(km_ttm.get('stockBasedCompensationToRevenueTTM'), signed=False)}` | "
            f"R&D/营收 `{fmt_pct(km_ttm.get('researchAndDevelopementToRevenueTTM'), signed=False)}` | "
            f"CapEx/营收 `{fmt_pct(km_ttm.get('capexToRevenueTTM'), signed=False)}` | "
            f"CapEx/OCF `{fmt_mult(km_ttm.get('capexToOperatingCashFlowTTM'))}` | CapEx/D&A `{fmt_mult(km_ttm.get('capexToDepreciationTTM'))}`"
        )
        lines.append(
            f"- **偿债与营运周转 (TTM)**：流动比率 `{fmt_mult(rt_ttm.get('currentRatioTTM', km_ttm.get('currentRatioTTM')))}` | "
            f"速动比率 `{fmt_mult(rt_ttm.get('quickRatioTTM'))}` | 利息保障倍数 `{fmt_mult(rt_ttm.get('interestCoverageRatioTTM'))}` | "
            f"DSCR `{fmt_mult(rt_ttm.get('debtServiceCoverageRatioTTM'))}` | Net Debt/EBITDA `{fmt_mult(km_ttm.get('netDebtToEBITDATTM'))}` | "
            f"DIO `{fmt_days(km_ttm.get('daysOfInventoryOutstandingTTM'))}` / DSO `{fmt_days(km_ttm.get('daysOfSalesOutstandingTTM'))}` / "
            f"DPO `{fmt_days(km_ttm.get('daysOfPayablesOutstandingTTM'))}` / CCC `{fmt_days(km_ttm.get('cashConversionCycleTTM'))}` | "
            f"存货周转 `{fmt_mult(rt_ttm.get('inventoryTurnoverTTM'))}` / 应收周转 `{fmt_mult(rt_ttm.get('receivablesTurnoverTTM'))}`"
        )

    # 3.2 最新资产负债表（含短投真实可用现金、负债与排雷项）
    if bs0:
        cash_eq = to_float(bs0.get("cashAndCashEquivalents"))
        cash_st = to_float(bs0.get("cashAndShortTermInvestments"))
        st_debt = to_float(bs0.get("shortTermDebt"))
        lt_debt = to_float(bs0.get("longTermDebt"))
        tot_debt = to_float(bs0.get("totalDebt"))
        if tot_debt is None and (st_debt is not None or lt_debt is not None):
            tot_debt = (st_debt or 0.0) + (lt_debt or 0.0)
        net_debt_rep = to_float(bs0.get("netDebt"))
        broad_net_debt = (tot_debt - cash_st) if (tot_debt is not None and cash_st is not None) else None

        tot_assets = to_float(bs0.get("totalAssets"))
        goodwill = to_float(bs0.get("goodwill"))
        gw_pct = f"（占总资产 {goodwill / tot_assets * 100:.1f}%）" if (goodwill is not None and tot_assets and tot_assets > 0) else ""
        def_rev_cur = to_float(bs0.get("deferredRevenue")) or 0.0
        def_rev_nc = to_float(bs0.get("deferredRevenueNonCurrent")) or 0.0
        def_rev_tot = def_rev_cur + def_rev_nc

        bs_label = f"FY{bs0.get('fiscalYear', '')} {bs0.get('period', '')} / {bs0.get('date', 'N/A')}"
        lines.append(
            f"- **真实可用现金与负债（{bs_label}）**：含短投总现金 `{fmt_usd(cash_st)}`（其中现金及等价物 `{fmt_usd(cash_eq)}`）| "
            f"总债务 `{fmt_usd(tot_debt)}`（短债 `{fmt_usd(st_debt)}` + 长债 `{fmt_usd(lt_debt)}`）| "
            f"净负债(财报口径) `{fmt_usd(net_debt_rep)}` | 广义净负债(扣短投) `{fmt_usd(broad_net_debt)}` | 留存收益 `{fmt_usd(bs0.get('retainedEarnings'))}`"
        )
        lines.append(
            f"- **资产负债排雷项（{bs_label}）**：存货 `{fmt_usd(bs0.get('inventory'))}` | 应收账款 `{fmt_usd(bs0.get('accountsReceivables'))}` | "
            f"递延收入 `{fmt_usd(def_rev_tot)}`（流动 `{fmt_usd(bs0.get('deferredRevenue'))}` + 非流动 `{fmt_usd(bs0.get('deferredRevenueNonCurrent'))}`）| "
            f"商誉 `{fmt_usd(goodwill)}`{gw_pct}"
        )

    # 3.3 现金流与股东回报（近 4 季滚动汇总 + 最新单期）
    if cf_list:
        if period_norm == "quarter" and len(cf_list) >= 4:
            ttm_rows = cf_list[:4]
            ocf_4q = sum_field(ttm_rows, "operatingCashFlow")
            capex_4q = sum_field(ttm_rows, "capitalExpenditure")
            fcf_4q = sum_field(ttm_rows, "freeCashFlow")
            sbc_4q = sum_field(ttm_rows, "stockBasedCompensation")
            rep_4q = sum_field(ttm_rows, "commonStockRepurchased")
            iss_4q = sum_field(ttm_rows, "commonStockIssuance")
            net_eq_4q = (iss_4q or 0.0) + (rep_4q or 0.0) if (iss_4q is not None or rep_4q is not None) else None
            div_4q = sum_field(ttm_rows, "commonDividendsPaid")
            acq_4q = sum_field(ttm_rows, "acquisitionsNet")
            debt_4q = sum_field(ttm_rows, "netDebtIssuance")
            wc_4q = sum_field(ttm_rows, "changeInWorkingCapital")
            lines.append(
                f"- **近 4 季现金流与资本配置（合计）**：OCF `{fmt_usd(ocf_4q)}` | CapEx `{fmt_usd(capex_4q)}` | FCF `{fmt_usd(fcf_4q)}` | "
                f"营运资本变动 `{fmt_usd(wc_4q, signed=True)}` | SBC `{fmt_usd(sbc_4q)}` | "
                f"股票回购 `{fmt_usd(rep_4q)}` / 增发 `{fmt_usd(iss_4q)}`（净股本融资 `{fmt_usd(net_eq_4q, signed=True)}`）| "
                f"现金分红 `{fmt_usd(div_4q)}` | 并购净额 `{fmt_usd(acq_4q)}` | 债务净发行 `{fmt_usd(debt_4q, signed=True)}`"
            )
        elif cf0:
            rep0 = to_float(cf0.get("commonStockRepurchased"))
            iss0 = to_float(cf0.get("commonStockIssuance"))
            net_eq0 = (iss0 or 0.0) + (rep0 or 0.0) if (iss0 is not None or rep0 is not None) else None
            lines.append(
                f"- **最新财期现金流与资本配置（FY{cf0.get('fiscalYear', '')} {cf0.get('period', '')}）**：OCF `{fmt_usd(cf0.get('operatingCashFlow'))}` | "
                f"CapEx `{fmt_usd(cf0.get('capitalExpenditure'))}` | FCF `{fmt_usd(cf0.get('freeCashFlow'))}` | "
                f"SBC `{fmt_usd(cf0.get('stockBasedCompensation'))}` | 回购 `{fmt_usd(rep0)}` / 增发 `{fmt_usd(iss0)}`（净额 `{fmt_usd(net_eq0, signed=True)}`）| "
                f"分红 `{fmt_usd(cf0.get('commonDividendsPaid'))}` | 并购净额 `{fmt_usd(cf0.get('acquisitionsNet'))}` | 债务净发行 `{fmt_usd(cf0.get('netDebtIssuance'), signed=True)}`"
            )

        # 紧凑趋势表（近 4 期现金流 + 关键资产负债排雷项）
        bs_by_date = {str(r.get("date") or ""): r for r in bs_list}
        period_cn = "年度" if period_norm == "annual" else "季度"
        lines.append(f"\n**近 {min(len(cf_list), 4)} 期现金流与资产负债排雷趋势（{period_cn}）**：")
        lines.append("| 财期 (截止日) | 净利 | OCF | CapEx | FCF | SBC | 回购 / 增发 | 含短投现金 | 总债务 | 递延收入(流动) | 商誉 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for cf in cf_list[:4]:
            d_key = str(cf.get("date") or "")
            bs_m = bs_by_date.get(d_key, {})
            label = f"FY{cf.get('fiscalYear', '')} {cf.get('period', '')} ({d_key})"
            rep_s = fmt_usd(cf.get("commonStockRepurchased"))
            iss_s = fmt_usd(cf.get("commonStockIssuance"))
            lines.append(
                f"| {label} | {fmt_usd(cf.get('netIncome'))} | {fmt_usd(cf.get('operatingCashFlow'))} | "
                f"{fmt_usd(cf.get('capitalExpenditure'))} | {fmt_usd(cf.get('freeCashFlow'))} | "
                f"{fmt_usd(cf.get('stockBasedCompensation'))} | {rep_s} / {iss_s} | "
                f"{fmt_usd(bs_m.get('cashAndShortTermInvestments'))} | {fmt_usd(bs_m.get('totalDebt'))} | "
                f"{fmt_usd(bs_m.get('deferredRevenue'))} | {fmt_usd(bs_m.get('goodwill'))} |"
            )


def render_markdown(bundle: dict[str, Any]) -> str:
    sym = bundle["ticker"]
    data = bundle["data"]
    errors = bundle["errors"]
    lines: list[str] = []
    lines.append(f"# {sym} Backpack 美股投研数据快照")
    lines.append(
        f"- **采样时间 (UTC)**：`{bundle['sampled_at_utc']}` | **来源**：`{bundle['source']}` | **财报周期**：`{bundle.get('statement_period', 'quarter')}`"
    )

    ms = data.get("market_status")
    if isinstance(ms, dict):
        lines.append(
            f"- **美股市场状态**：`{ms.get('market')}`（earlyHours={ms.get('earlyHours')}, afterHours={ms.get('afterHours')}, serverTime={ms.get('serverTime')}）"
        )

    # 1. Price, Profile & Overview
    snap_list = data.get("snapshot")
    snap = snap_list[0] if isinstance(snap_list, list) and snap_list else {}
    stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
    overview = data.get("overview") if isinstance(data.get("overview"), dict) else {}
    profile = first_dict(data.get("profile"))
    ref_price, ref_src = resolve_ref_price(snap)

    lines.append("\n## 1. 价格快照、公司档案与核心估值")
    comp_name = profile.get("companyName") or overview.get("name") or sym
    sector = stats.get("sector") or profile.get("sector") or "N/A"
    industry = stats.get("industry") or profile.get("industry") or "N/A"
    lines.append(f"- **名称 / 板块**：{comp_name} | {sector} / {industry}")
    if profile:
        flags = []
        if profile.get("isAdr"):
            flags.append("ADR")
        if profile.get("isEtf"):
            flags.append("ETF")
        if profile.get("isFund"):
            flags.append("Fund")
        flag_s = "/".join(flags) if flags else "普通股"
        lines.append(
            f"- **公司档案 (Profile)**：CEO `{profile.get('ceo', 'N/A')}` | IPO `{profile.get('ipoDate', 'N/A')}` | "
            f"交易所 `{profile.get('exchange', 'N/A')}` | 类型 `{flag_s}` | "
            f"CIK `{profile.get('cik', 'N/A')}` / CUSIP `{profile.get('cusip', 'N/A')}` / ISIN `{profile.get('isin', 'N/A')}` | "
            f"最新年股息 `{fmt_usd(profile.get('lastDividend'))}`"
        )
    lines.append(
        f"- **参考价**：`${ref_price}`（来源：`{ref_src}`）| 前收：`${snap.get('previousClose', stats.get('previousClose', 'N/A'))}` | 52 周区间：`${stats.get('low52w', 'N/A')} – ${stats.get('high52w', 'N/A')}`"
    )
    ic = snap.get("intervalChanges") if isinstance(snap.get("intervalChanges"), dict) else {}
    if ic:
        lines.append(
            f"- **多周期涨跌**：1D `{fmt_pct(ic.get('1d'), True)}` | 1W `{fmt_pct(ic.get('1w'), True)}` | 1M `{fmt_pct(ic.get('1m'), True)}` | 6M `{fmt_pct(ic.get('6m'), True)}` | 1Y `{fmt_pct(ic.get('1y'), True)}`"
        )
    lines.append(
        f"- **市值 / 估值**：市值 `{fmt_usd(stats.get('marketCap', profile.get('marketCap', overview.get('marketCap'))))}` | Forward PE `{fmt_mult(stats.get('forwardPe'))}` | PE (TTM) `{fmt_mult(stats.get('peTtm'))}` | PS (TTM) `{fmt_mult(stats.get('priceToSalesTtm'))}` | Beta `{fmt_num(stats.get('beta', profile.get('beta')))}`"
    )
    lines.append(
        f"- **盈利与现金流 (TTM)**：营收 `{fmt_usd(stats.get('revenueTtm'))}` | 净利 `{fmt_usd(stats.get('netIncomeTtm'))}` | 毛利率 `{fmt_pct(stats.get('grossMarginTtm'), signed=False)}` | FCF `{fmt_usd(stats.get('freeCashFlowTtm'))}` | EPS `{fmt_usd(stats.get('epsTtm'))}`"
    )

    iq = data.get("indicative_quote_bid")
    if isinstance(iq, dict):
        lines.append(
            f"- **Backpack 官方指示性买价 (`{iq.get('session')}`)**：available=`{iq.get('available')}` | estimatedPrice=`${iq.get('estimatedPrice')}` | price=`${iq.get('price')}` | restingLimitBound=`${iq.get('restingLimitBound')}`"
        )

    # 2. Earnings Forecast & Surprise
    ef = data.get("earnings_forecast")
    if isinstance(ef, list) and ef:
        lines.append("\n## 2. 财报日历与华尔街预期差（近 6 期）")
        lines.append("| 财季 | 财报日 | EPS 预期 | EPS 实际 | EPS 偏差 | 营收预期 | 营收实际 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
        for row in ef[:6]:
            fq = f"FY{row.get('fiscalYear', '')} Q{row.get('fiscalQuarter', '')}"
            eps_est = row.get("epsEstimated")
            eps_act = row.get("epsActual")
            beat = "未公布"
            _ea, _ee = to_float(eps_act), to_float(eps_est)
            if _ea is not None and _ee not in (None, 0.0):
                beat = fmt_pct((_ea - _ee) / abs(_ee))
            lines.append(
                f"| {fq} | {row.get('date', 'N/A')} | {fmt_usd(eps_est)} | "
                f"{fmt_usd(eps_act) if eps_act is not None else '-'} | {beat} | "
                f"{fmt_usd(row.get('revenueEstimated'))} | "
                f"{fmt_usd(row.get('revenueActual')) if row.get('revenueActual') is not None else '-'} |"
            )

    # 3. Financial Quality, Cash Flow & Capital Allocation
    _render_financial_quality_section(bundle, lines)

    # 4. Insider Trading
    ins_stats = data.get("insider_statistics")
    ins_tx = data.get("insider_transactions")
    lines.append("\n## 4. 内部人交易（Form 4 统计与明细）")
    if isinstance(ins_stats, list) and ins_stats:
        lines.append("| 季度 | 买入笔数 | 卖出笔数 | 买入股数 | 卖出股数 | 买卖比 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
        for row in ins_stats[:4]:
            acq = row.get("totalAcquired")
            disp = row.get("totalDisposed")
            acq_s = fmt_num(acq, 2) if (acq or 0) >= 1e6 else f"{int(acq or 0):,}"
            disp_s = fmt_num(disp, 2) if (disp or 0) >= 1e6 else f"{int(disp or 0):,}"
            lines.append(
                f"| {row.get('year')} Q{row.get('quarter')} | {row.get('acquiredTransactions', 0)} | "
                f"{row.get('disposedTransactions', 0)} | {acq_s} | "
                f"{disp_s} | {fmt_num(row.get('acquiredDisposedRatio'))} |"
            )
    if isinstance(ins_tx, list) and ins_tx:
        lines.append("\n**最近 5 条内部人申报记录**：")
        for tx in ins_tx[:5]:
            fills = tx.get("fills") or []
            first_fill = fills[0] if fills else {}
            name = tx.get("reportingName") or tx.get("insiderName") or first_fill.get("reportingName") or "内部人"
            role = tx.get("typeOfOwner") or first_fill.get("typeOfOwner") or ""
            price = first_fill.get("price")
            lines.append(
                f"- `{tx.get('filingDate', 'N/A')}` | {name} {f'({role})' if role else ''} | "
                f"买入 `{int(tx.get('acquiredShares') or 0):,}` 股 / 卖出 `{int(tx.get('disposedShares') or 0):,}` 股"
                f"{f' @ ${price}' if price is not None else ''} | filingId=`{tx.get('filingId', '')}`"
            )

    # 5. Related Peers
    rel = data.get("related")
    if isinstance(rel, list) and rel:
        lines.append("\n## 5. 同业对比（Backpack Related）")
        lines.append("| 标的 | 市值 | Forward PE | 毛利率 (TTM) | 涨跌幅 |")
        lines.append("| :--- | :---: | :---: | :---: | :---: |")
        for peer in rel[:6]:
            lines.append(
                f"| `{peer.get('ticker', peer.get('symbol', 'N/A'))}` | "
                f"{fmt_usd(peer.get('marketCap'))} | {fmt_mult(peer.get('forwardPe'))} | "
                f"{fmt_pct(peer.get('grossMarginTtm'), signed=False)} | {fmt_pct(peer.get('changePercent'), True)} |"
            )

    # 6. Backpack Perp Sentiment (if available)
    perp_mark = data.get("perp_mark")
    perp_oi = data.get("perp_oi")
    if isinstance(perp_mark, list) and perp_mark:
        pm = perp_mark[0]
        oi_val = perp_oi[0].get("openInterest") if isinstance(perp_oi, list) and perp_oi else "N/A"
        fr_raw = pm.get("fundingRate")
        fr_str = "N/A"
        fr_f = to_float(fr_raw)
        if fr_f is not None:
            fr_str = f"{fr_f * 100:+.4f}%/h（年化 {fr_f * 24 * 365 * 100:+.2f}%）"
        lines.append("\n## 6. Backpack 美股永续衍生品情绪")
        lines.append(
            f"- **合约**：`{pm.get('symbol')}` | Mark=`${pm.get('markPrice')}` | Index=`${pm.get('indexPrice')}` | "
            f"当前资金费率=`{fr_str}` | OI=`{oi_val}`"
        )

    # 7. Latest News & SEC Filings
    news = data.get("news")
    if isinstance(news, list) and news:
        lines.append("\n## 7. 最新资讯（Top 5）")
        for item in news[:5]:
            lines.append(
                f"- [{item.get('title', '无标题')}]({item.get('articleUrl', '')})（{item.get('author', '')} | {item.get('publishedUtc', item.get('publishedDate', ''))}）"
            )

    filings = data.get("sec_filings")
    if isinstance(filings, list) and filings:
        lines.append("\n## 8. 最近 SEC 公告（Top 5）")
        for f in filings[:5]:
            lines.append(
                f"- `{str(f.get('filingDate', ''))[:10]}` **{f.get('formType', '')}** — [SEC 原文]({f.get('finalLink') or f.get('link') or ''})"
            )

    if errors:
        lines.append("\n## 接口降级/未覆盖提示")
        for k, v in errors.items():
            lines.append(f"- `{k}`: `{v}`")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backpack 美股公开投研数据拉取与观察池批量日历排雷（只读免 Key）"
    )
    parser.add_argument("ticker", nargs="?", help="美股代码，如 SPCX、NVDA、MU（日历排雷模式下可省略）")
    parser.add_argument(
        "--period",
        choices=["quarter", "annual"],
        default="quarter",
        help="三表与历史比率周期（默认 quarter，可选 annual）",
    )
    parser.add_argument(
        "--klines", type=int, default=0, help="额外拉取近 N 天外部美股日 K 线（source=External）"
    )
    parser.add_argument(
        "--calendar-days",
        type=int,
        default=0,
        help="启用观察池批量财报与除息日历排雷模式：拉取未来 N 天的 earningsCalendar 与 dividendsCalendar",
    )
    parser.add_argument(
        "--calendar-from",
        type=str,
        default="",
        help="排雷起始日期 YYYY-MM-DD（默认今日，配合 --calendar-days 使用）",
    )
    parser.add_argument(
        "--tickers",
        type=str,
        default="",
        help="逗号分隔的标的清单（如 SPCX,MU,NVDA,MRVL,AMD,MSTR,NFLX,TTWO），用于过滤批量排雷日历",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出原始 JSON")
    args = parser.parse_args()

    if args.calendar_days > 0:
        ticker_list = parse_ticker_list(args.tickers)
        if not ticker_list and args.ticker:
            ticker_list = parse_ticker_list(args.ticker)
        cal_bundle = collect_calendar_bundle(
            days=args.calendar_days,
            tickers=ticker_list,
            from_date=args.calendar_from,
        )
        if args.as_json:
            print(json.dumps(cal_bundle, ensure_ascii=False, indent=2))
        else:
            print(render_calendar_markdown(cal_bundle))
        return 0

    if not args.ticker:
        parser.error("请提供美股代码 ticker，或使用 --calendar-days N 启用批量日历排雷模式。")

    bundle = collect_stock_bundle(args.ticker, klines_days=args.klines, period=args.period)
    if args.as_json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(bundle))
    return 0


if __name__ == "__main__":
    sys.exit(main())
