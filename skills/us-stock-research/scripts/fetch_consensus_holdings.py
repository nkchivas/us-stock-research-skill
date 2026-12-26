#!/usr/bin/env python3
"""
免费卖方一致目标价、评级动态与 13F 机构持仓数据采集脚本（只读、免 API Key、零第三方依赖）

覆盖数据源（按实测稳定性主备分层）：
1. 主源 · Yahoo Finance quoteSummary v10（fc.yahoo.com Cookie + getcrumb，query2/query1 自动容灾）：
   - 卖方一致目标价：分析师覆盖数、目标价均值/中位数/最高/最低、相对现价隐含空间、综合评级；
   - 评级分布与趋势：近 4 个月（0m/-1m/-2m/-3m）Strong Buy / Buy / Hold / Sell / Strong Sell 分布；
   - 近期券商动态：最新 N 条机构评级调整与目标价变化；
   - 13F 机构持仓汇总：机构持股比例、占流通股比例、内部人持股比例、持仓机构总数、前 N 大机构持仓明细
     （机构名、持股数、市值、占总股本比例、季度变动比例/方向、报告期）及前 5 大公募/ETF 持仓补充。
2. 备源 / 交叉校验 · StockAnalysis（stockanalysis.com/stocks/{ticker}/forecast/）：
   - 免 Key HTML 结构化对象提取（consensus、target low/high/median/average/count/updated），
     用于 Yahoo 主源异常时自动降级，或在正常时提供跨源目标价对照。
3. 备源 · Finviz（finviz.com/quote.ashx?t={ticker}）：
   - 当 Yahoo majorHoldersBreakdown 缺失时补充机构持股比例（Inst Own）、机构变动（Inst Trans）与卖空比例。
4. 现价兜底 · Backpack 公开快照（/wapi/v1/stocks/snapshots）：
   - 若 Yahoo 缺失 currentPrice 时自动补齐现价，以计算目标价隐含空间。

已知阻塞源说明（2026-12-25 实测）：
- Nasdaq 官网接口（api.nasdaq.com/api/analyst/* 与 institutional-holdings）存在 Akamai 反爬拦截
  （curl HTTP/2 与 HTTP/1.1 均 0 字节超时，urllib 返回 HTTP 403），故不作为默认主源。

风控与口径声明：
- 纯只读公开 GET 请求，免 API Key，零第三方依赖，各数据源独立容错降级，绝不编造缺失值。
- 13F 为季度披露且存在最长 T+45 天滞后，仅反映美股多头持仓，不含空头/衍生品对冲与季中调仓。

用法：
  python scripts/fetch_consensus_holdings.py NVDA
  python scripts/fetch_consensus_holdings.py SPCX
  python scripts/fetch_consensus_holdings.py SPCX --top-holders 10 --recent-ratings 10
  python scripts/fetch_consensus_holdings.py NVDA --json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

YAHOO_HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
YAHOO_MODULES = (
    "price,financialData,recommendationTrend,upgradeDowngradeHistory,"
    "majorHoldersBreakdown,institutionOwnership,fundOwnership"
)

ACTION_CN: dict[str, str] = {
    "up": "上调评级",
    "down": "下调评级",
    "init": "首次覆盖",
    "main": "维持评级",
    "reit": "重申评级",
}

PT_ACTION_CN: dict[str, str] = {
    "Raises": "上调目标价",
    "Lowers": "下调目标价",
    "Maintains": "维持目标价",
    "Announces": "首次目标价",
    "Reiterates": "重申目标价",
}


def to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, dict):
        val = val.get("raw")
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def to_int(val: Any) -> int | None:
    num = to_float(val)
    return int(round(num)) if num is not None else None


def fmt_num(val: Any, digits: int = 2, suffix: str = "") -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    abs_n = abs(num)
    if abs_n >= 1e12:
        return f"{num / 1e12:.{digits}f}T{suffix}"
    if abs_n >= 1e9:
        return f"{num / 1e9:.{digits}f}B{suffix}"
    if abs_n >= 1e6:
        return f"{num / 1e6:.{digits}f}M{suffix}"
    if abs_n >= 1e3:
        return f"{num / 1e3:.{digits}f}K{suffix}"
    return f"{num:.{digits}f}{suffix}"


def fmt_usd(val: Any, digits: int = 2) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    sign = "-" if num < 0 else ""
    return f"{sign}${fmt_num(abs(num), digits=digits)}"


def fmt_price(val: Any, digits: int = 2) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    return f"${num:,.{digits}f}"


def fmt_pct(val: Any, already_percent: bool = False, signed: bool = True) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    if not already_percent:
        num *= 100.0
    sign = "+" if (signed and num > 0) else ""
    return f"{sign}{num:.2f}%"


def fmt_shares(val: Any) -> str:
    num = to_float(val)
    if num is None:
        return "N/A"
    if abs(num) >= 1e6:
        return fmt_num(num, digits=2)
    return f"{int(round(num)):,}"


def http_get_simple(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 18,
    retries: int = 3,
) -> tuple[bool, int | None, str]:
    """带指数退避重试的 HTTP 获取（审计修复：原先单次请求即成败）。

    429/5xx/网络错误重试，403/404 不重试；保持原 curl 优先、urllib 兜底
    的双路径与返回 schema 不变。
    """
    last_status: int | None = None
    last_err = "no attempt"
    for attempt in range(max(1, retries)):
        ok, status, body_or_err = _http_get_once(url, headers, timeout)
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
    timeout: int = 18,
) -> tuple[bool, int | None, str]:
    req_headers = {"User-Agent": CHROME_UA}
    if headers:
        req_headers.update(headers)

    curl_bin = shutil.which("curl")
    if curl_bin:
        cmd = [
            curl_bin,
            "-sS",
            "-L",
            "--compressed",
            "--max-time",
            str(timeout),
            "-w",
            "\n%{http_code}",
        ]
        for k, v in req_headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.append(url)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout + 5,
            )
            if proc.returncode != 0:
                err = proc.stderr.decode("utf-8", errors="replace").strip()
                return False, None, err or f"curl exit {proc.returncode}"
            raw_out = proc.stdout.decode("utf-8", errors="replace")
            body, sep, code_str = raw_out.rpartition("\n")
            if not sep:
                return False, None, "unexpected curl output"
            status = int(code_str.strip()) if code_str.strip().isdigit() else None
            if status and 200 <= status < 300:
                return True, status, body
            return False, status, f"HTTP {status}"
        except Exception as exc:
            return False, None, str(exc)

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


def normalize_yahoo_symbol(sym: str) -> str:
    """Yahoo Finance / Finviz 对类别股使用连字符（如 BRK.B -> BRK-B）。"""
    return sym.strip().upper().replace(".US", "").replace(".", "-")


def fetch_yahoo_quote_summary(sym: str, timeout: int = 20) -> dict[str, Any]:
    """通过 Yahoo Finance cookie + crumb 机制拉取 quoteSummary v10。"""
    y_sym = normalize_yahoo_symbol(sym)
    analysis_url = f"https://finance.yahoo.com/quote/{urllib.parse.quote(y_sym)}/analysis/"
    holders_url = f"https://finance.yahoo.com/quote/{urllib.parse.quote(y_sym)}/holders/"
    curl_bin = shutil.which("curl")
    last_err = "unknown error"

    if curl_bin:
        tf = tempfile.NamedTemporaryFile(delete=False)
        cookie_jar = tf.name
        tf.close()
        try:
            # 1) 获取 Yahoo 会话 Cookie
            subprocess.run(
                [
                    curl_bin,
                    "-sS",
                    "-L",
                    "-c",
                    cookie_jar,
                    "-b",
                    cookie_jar,
                    "--max-time",
                    str(timeout),
                    "-H",
                    f"User-Agent: {CHROME_UA}",
                    "https://fc.yahoo.com",
                ],
                capture_output=True,
                timeout=timeout + 5,
            )

            # 2) 获取 Crumb 并拉取 quoteSummary（query2 / query1 自动容灾）
            for host in YAHOO_HOSTS:
                try:
                    p_crumb = subprocess.run(
                        [
                            curl_bin,
                            "-sS",
                            "-L",
                            "-c",
                            cookie_jar,
                            "-b",
                            cookie_jar,
                            "--max-time",
                            str(timeout),
                            "-w",
                            "\n%{http_code}",
                            "-H",
                            f"User-Agent: {CHROME_UA}",
                            f"https://{host}/v1/test/getcrumb",
                        ],
                        capture_output=True,
                        timeout=timeout + 5,
                    )
                    crumb_out = p_crumb.stdout.decode("utf-8", errors="replace")
                    crumb_body, _, c_code = crumb_out.rpartition("\n")
                    crumb = crumb_body.strip()
                    if c_code.strip() != "200" or not crumb or "Too Many Requests" in crumb:
                        last_err = f"{host} getcrumb HTTP {c_code.strip()}"
                        continue

                    qs_url = (
                        f"https://{host}/v10/finance/quoteSummary/"
                        f"{urllib.parse.quote(y_sym)}"
                        f"?modules={YAHOO_MODULES}&crumb={urllib.parse.quote(crumb)}"
                    )
                    p_qs = subprocess.run(
                        [
                            curl_bin,
                            "-sS",
                            "-L",
                            "--compressed",
                            "-b",
                            cookie_jar,
                            "--max-time",
                            str(timeout),
                            "-w",
                            "\n%{http_code}",
                            "-H",
                            f"User-Agent: {CHROME_UA}",
                            qs_url,
                        ],
                        capture_output=True,
                        timeout=timeout + 5,
                    )
                    qs_out = p_qs.stdout.decode("utf-8", errors="replace")
                    qs_body, _, q_code = qs_out.rpartition("\n")
                    if q_code.strip() != "200":
                        last_err = f"{host} quoteSummary HTTP {q_code.strip()}"
                        continue
                    payload = json.loads(qs_body)
                    qs_obj = payload.get("quoteSummary") or {}
                    if qs_obj.get("error"):
                        last_err = f"{host} API error: {qs_obj['error']}"
                        continue
                    results = qs_obj.get("result") or []
                    if not results:
                        last_err = f"{host} empty result for {y_sym}"
                        continue
                    return {
                        "ok": True,
                        "host": host,
                        "symbol_used": y_sym,
                        "url": analysis_url,
                        "holders_url": holders_url,
                        "data": results[0],
                    }
                except Exception as exc:
                    last_err = f"{host}: {exc}"
                    continue
        except Exception as exc:
            last_err = str(exc)
        finally:
            if os.path.exists(cookie_jar):
                try:
                    os.unlink(cookie_jar)
                except OSError:
                    pass
        return {
            "ok": False,
            "symbol_used": y_sym,
            "url": analysis_url,
            "holders_url": holders_url,
            "error": last_err,
        }

    # Fallback: urllib + CookieJar
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", CHROME_UA)]
    try:
        try:
            opener.open("https://fc.yahoo.com", timeout=timeout).read()
        except Exception:
            pass
        for host in YAHOO_HOSTS:
            try:
                crumb = (
                    opener.open(f"https://{host}/v1/test/getcrumb", timeout=timeout)
                    .read()
                    .decode("utf-8", errors="replace")
                    .strip()
                )
                if not crumb:
                    continue
                qs_url = (
                    f"https://{host}/v10/finance/quoteSummary/"
                    f"{urllib.parse.quote(y_sym)}"
                    f"?modules={YAHOO_MODULES}&crumb={urllib.parse.quote(crumb)}"
                )
                raw = opener.open(qs_url, timeout=timeout).read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
                results = (payload.get("quoteSummary") or {}).get("result") or []
                if results:
                    return {
                        "ok": True,
                        "host": host,
                        "symbol_used": y_sym,
                        "url": analysis_url,
                        "holders_url": holders_url,
                        "data": results[0],
                    }
            except Exception as exc:
                last_err = f"{host}: {exc}"
    except Exception as exc:
        last_err = str(exc)
    return {
        "ok": False,
        "symbol_used": y_sym,
        "url": analysis_url,
        "holders_url": holders_url,
        "error": last_err,
    }


def extract_balanced_braces(text: str, open_pos: int, max_scan: int = 4000) -> str:
    """从 open_pos ('{') 提取配对花括号块，避免嵌套对象提前截断。"""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "{":
        return ""
    depth = 0
    in_str: str | None = None
    esc = False
    end_limit = min(len(text), open_pos + max_scan)
    for i in range(open_pos, end_limit):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_pos + 1 : i]
    return text[open_pos + 1 : end_limit]


def parse_stockanalysis_html(html: str, url: str) -> dict[str, Any]:
    """解析 StockAnalysis Forecast 页面内嵌结构化目标价与共识评级对象。"""
    m_start = re.search(r"targets:\{", html)
    m_cons = re.search(r'consensus:"([^"]+)"', html)
    if not m_start and not m_cons:
        return {"ok": False, "url": url, "error": "no structured target block found"}

    blob = ""
    if m_start:
        full_block = extract_balanced_braces(html, m_start.end() - 1)
        # 去掉嵌套 chart 数组，防止子对象同名字段干扰顶层键匹配
        blob = re.sub(r"\bchart:\[.*?\]", "", full_block, flags=re.S)

    def extract_num(src: str, key: str) -> float | None:
        m = re.search(rf"\b{key}:(-?\d+(?:\.\d+)?)", src)
        return float(m.group(1)) if m else None

    def extract_str(src: str, key: str) -> str | None:
        m = re.search(rf'\b{key}:"([^"]+)"', src)
        return m.group(1) if m else None

    parsed = {
        "ok": True,
        "url": url,
        "consensus": m_cons.group(1) if m_cons else None,
        "analyst_count": to_int(extract_num(blob, "count")),
        "target_mean": extract_num(blob, "average"),
        "target_median": extract_num(blob, "median"),
        "target_high": extract_num(blob, "high"),
        "target_low": extract_num(blob, "low"),
        "updated": extract_str(blob, "updated"),
        "currency": extract_str(blob, "currency") or "USD",
    }
    if parsed["target_mean"] is None and parsed["target_median"] is None:
        return {"ok": False, "url": url, "error": "target fields empty"}
    return parsed


def fetch_stockanalysis_forecast(sym: str) -> dict[str, Any]:
    """备源/交叉核验：从 StockAnalysis Forecast 页面提取内嵌结构化目标价与评级对象。"""
    sa_sym = sym.strip().lower().replace(".us", "").replace("-", ".")
    url = f"https://stockanalysis.com/stocks/{urllib.parse.quote(sa_sym)}/forecast/"
    ok, status, html = http_get_simple(url, timeout=15)
    if not ok:
        return {"ok": False, "url": url, "error": html}
    return parse_stockanalysis_html(html, url)


def parse_finviz_html(html: str, url: str) -> dict[str, Any]:
    fields = {}
    for key in ("Inst Own", "Inst Trans", "Insider Own", "Insider Trans", "Short Float", "Price"):
        m = re.search(
            rf">{re.escape(key)}<.*?<b[^>]*>([^<]+)<",
            html,
            re.S,
        )
        if m:
            val = m.group(1).strip()
            if val and val != "-":
                fields[key] = val
    if not fields:
        return {"ok": False, "url": url, "error": "no Finviz holder fields parsed"}
    return {"ok": True, "url": url, "fields": fields}


def fetch_finviz_holders(sym: str) -> dict[str, Any]:
    """备源：从 Finviz 个股页提取机构持股占比、机构季度变动、内部人持股与卖空比例。"""
    fv_sym = normalize_yahoo_symbol(sym)
    url = f"https://finviz.com/quote.ashx?t={urllib.parse.quote(fv_sym)}"
    ok, status, html = http_get_simple(url, timeout=15)
    if not ok:
        return {"ok": False, "url": url, "error": html}
    return parse_finviz_html(html, url)


def fetch_backpack_price(sym: str) -> float | None:
    url = f"https://api.backpack.exchange/wapi/v1/stocks/snapshots?tickers={urllib.parse.quote(sym)}"
    ok, _, body = http_get_simple(url, timeout=10)
    if not ok:
        return None
    try:
        rows = json.loads(body)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            snap = rows[0]
            for k in ("overnightPrice", "fmv"):
                if snap.get(k) is not None:
                    return to_float(snap[k])
            lt = snap.get("lastTrade") or {}
            if isinstance(lt, dict) and lt.get("price") is not None:
                return to_float(lt["price"])
    except Exception:
        return None
    return None


def classify_change_direction(pct_change: float | None) -> str:
    if pct_change is None:
        return "未知"
    if pct_change > 0.0005:
        return "增持"
    if pct_change < -0.0005:
        return "减持"
    return "基本持平"


def calc_implied_pct(target: float | None, price: float | None) -> float | None:
    if target is None or price is None or price <= 0:
        return None
    return (target - price) / price


def parse_yahoo_bundle(
    raw: dict[str, Any],
    top_holders: int = 10,
    recent_ratings: int = 10,
) -> dict[str, Any]:
    price_obj = raw.get("price") or {}
    fin = raw.get("financialData") or {}
    rec_trend = (raw.get("recommendationTrend") or {}).get("trend") or []
    upgrades = (raw.get("upgradeDowngradeHistory") or {}).get("history") or []
    major = raw.get("majorHoldersBreakdown") or {}
    inst_list = (raw.get("institutionOwnership") or {}).get("ownershipList") or []
    fund_list = (raw.get("fundOwnership") or {}).get("ownershipList") or []

    cur_price = to_float(fin.get("currentPrice")) or to_float(price_obj.get("regularMarketPrice"))
    currency = (
        fin.get("financialCurrency")
        or price_obj.get("currency")
        or "USD"
    )
    short_name = price_obj.get("longName") or price_obj.get("shortName") or ""

    mean_pt = to_float(fin.get("targetMeanPrice"))
    med_pt = to_float(fin.get("targetMedianPrice"))
    high_pt = to_float(fin.get("targetHighPrice"))
    low_pt = to_float(fin.get("targetLowPrice"))

    consensus = {
        "source": "Yahoo Finance (quoteSummary/financialData)",
        "current_price": cur_price,
        "currency": currency,
        "analyst_count": to_int(fin.get("numberOfAnalystOpinions")),
        "target_mean": mean_pt,
        "target_median": med_pt,
        "target_high": high_pt,
        "target_low": low_pt,
        "implied_mean_pct": calc_implied_pct(mean_pt, cur_price),
        "implied_median_pct": calc_implied_pct(med_pt, cur_price),
        "implied_high_pct": calc_implied_pct(high_pt, cur_price),
        "implied_low_pct": calc_implied_pct(low_pt, cur_price),
        "recommendation_key": fin.get("recommendationKey"),
        "recommendation_mean": to_float(fin.get("recommendationMean")),
    }

    trend_rows = []
    for row in rec_trend[:4]:
        sb = to_int(row.get("strongBuy")) or 0
        b = to_int(row.get("buy")) or 0
        h = to_int(row.get("hold")) or 0
        s = to_int(row.get("sell")) or 0
        ss = to_int(row.get("strongSell")) or 0
        tot = sb + b + h + s + ss
        trend_rows.append(
            {
                "period": row.get("period"),
                "strong_buy": sb,
                "buy": b,
                "hold": h,
                "sell": s,
                "strong_sell": ss,
                "total": tot,
                "buy_ratio": ((sb + b) / tot) if tot > 0 else None,
            }
        )

    rating_events = []
    for ev in upgrades[:recent_ratings]:
        ts = ev.get("epochGradeDate")
        ev_date = (
            dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")
            if isinstance(ts, (int, float))
            else "N/A"
        )
        cur_pt = to_float(ev.get("currentPriceTarget"))
        prior_pt = to_float(ev.get("priorPriceTarget"))
        rating_events.append(
            {
                "date": ev_date,
                "firm": (ev.get("firm") or "").strip(),
                "action": ev.get("action") or "",
                "action_cn": ACTION_CN.get(ev.get("action") or "", ev.get("action") or ""),
                "from_grade": ev.get("fromGrade") or "",
                "to_grade": ev.get("toGrade") or "",
                "price_target_action": ev.get("priceTargetAction") or "",
                "price_target_action_cn": PT_ACTION_CN.get(
                    ev.get("priceTargetAction") or "", ev.get("priceTargetAction") or ""
                ),
                "current_target": cur_pt if (cur_pt is not None and cur_pt > 0) else None,
                "prior_target": prior_pt if (prior_pt is not None and prior_pt > 0) else None,
            }
        )

    def parse_holder_list(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
        out = []
        for idx, item in enumerate(items[:limit], start=1):
            pct_chg = to_float(item.get("pctChange"))
            rd = item.get("reportDate") or {}
            report_date = rd.get("fmt") if isinstance(rd, dict) else str(rd or "N/A")
            out.append(
                {
                    "rank": idx,
                    "organization": re.sub(r"\s+", " ", (item.get("organization") or "N/A")).strip(),
                    "shares": to_int(item.get("position")),
                    "value_usd": to_float(item.get("value")),
                    "pct_held": to_float(item.get("pctHeld")),
                    "pct_change": pct_chg,
                    "direction": classify_change_direction(pct_chg),
                    "report_date": report_date or "N/A",
                }
            )
        return out

    holdings = {
        "source": "Yahoo Finance (quoteSummary/13F institutional & fund ownership)",
        "institutions_percent_held": to_float(major.get("institutionsPercentHeld")),
        "institutions_float_percent_held": to_float(major.get("institutionsFloatPercentHeld")),
        "insiders_percent_held": to_float(major.get("insidersPercentHeld")),
        "institutions_count": to_int(major.get("institutionsCount")),
        "top_institutions": parse_holder_list(inst_list, top_holders),
        "top_funds": parse_holder_list(fund_list, min(5, top_holders)),
    }

    return {
        "company_name": short_name,
        "consensus": consensus,
        "recommendation_trend": trend_rows,
        "recent_ratings": rating_events,
        "holdings": holdings,
    }


def collect_consensus_holdings(
    ticker: str,
    top_holders: int = 10,
    recent_ratings: int = 10,
) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    fetched_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # UTC ISO，与其他脚本 sampled_at_utc 口径一致

    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_yahoo = pool.submit(fetch_yahoo_quote_summary, sym)
        fut_sa = pool.submit(fetch_stockanalysis_forecast, sym)
        fut_fv = pool.submit(fetch_finviz_holders, sym)
        res_yahoo = fut_yahoo.result()
        res_sa = fut_sa.result()
        res_fv = fut_fv.result()

    bundle: dict[str, Any] = {
        "ok": False,
        "ticker": sym,
        "fetched_at": fetched_at,
        "company_name": "",
        "sources_status": {
            "yahoo_finance": {
                "ok": res_yahoo.get("ok", False),
                "host": res_yahoo.get("host"),
                "symbol_used": res_yahoo.get("symbol_used"),
                "url": res_yahoo.get("url"),
                "holders_url": res_yahoo.get("holders_url"),
                "error": res_yahoo.get("error"),
            },
            "stockanalysis": {
                "ok": res_sa.get("ok", False),
                "url": res_sa.get("url"),
                "error": res_sa.get("error"),
            },
            "finviz": {
                "ok": res_fv.get("ok", False),
                "url": res_fv.get("url"),
                "error": res_fv.get("error"),
            },
        },
        "consensus": {},
        "consensus_crosscheck": res_sa if res_sa.get("ok") else None,
        "recommendation_trend": [],
        "recent_ratings": [],
        "holdings": {},
        "finviz_supplement": res_fv.get("fields") if res_fv.get("ok") else None,
        "limitations": [
            "13F 机构持仓为 SEC 季度披露（季末后最长 T+45 天公布），仅覆盖美股多头仓位与看涨/看跌期权，不含空头敞口及季中调仓；Yahoo 展示的持股市值按最新市价动态折算（持股数 × 现价），非季末报告日历史市值。",
            "卖方目标价与评级分布来自公开汇总源（主源 Yahoo Finance，备源/对照 StockAnalysis），样本数与彭博/FactSet 终端可能存在小幅差异。",
            "Nasdaq 公开接口（api.nasdaq.com）经实测存在 Akamai 反爬拦截（超时/403），本脚本默认绕过并采用 Yahoo Finance + StockAnalysis 双源容灾。",
        ],
    }

    if res_yahoo.get("ok"):
        parsed = parse_yahoo_bundle(
            res_yahoo["data"],
            top_holders=top_holders,
            recent_ratings=recent_ratings,
        )
        bundle["company_name"] = parsed["company_name"]
        bundle["consensus"] = parsed["consensus"]
        bundle["recommendation_trend"] = parsed["recommendation_trend"]
        bundle["recent_ratings"] = parsed["recent_ratings"]
        bundle["holdings"] = parsed["holdings"]

    # 如果 Yahoo 现价缺失，用 Finviz 或 Backpack 补齐现价
    cur_price = to_float(bundle["consensus"].get("current_price"))
    if cur_price is None and res_fv.get("ok"):
        cur_price = to_float((res_fv.get("fields") or {}).get("Price"))
    if cur_price is None:
        cur_price = fetch_backpack_price(sym)

    # 如果 Yahoo 卖方目标价失败或全空，自动切换 StockAnalysis 备源
    if (
        not bundle["consensus"]
        or (
            bundle["consensus"].get("target_mean") is None
            and bundle["consensus"].get("target_median") is None
        )
    ) and res_sa.get("ok"):
        bundle["consensus"] = {
            "source": f"StockAnalysis 备源 ({res_sa.get('url')})",
            "current_price": cur_price,
            "currency": res_sa.get("currency") or "USD",
            "analyst_count": res_sa.get("analyst_count"),
            "target_mean": res_sa.get("target_mean"),
            "target_median": res_sa.get("target_median"),
            "target_high": res_sa.get("target_high"),
            "target_low": res_sa.get("target_low"),
            "implied_mean_pct": calc_implied_pct(res_sa.get("target_mean"), cur_price),
            "implied_median_pct": calc_implied_pct(res_sa.get("target_median"), cur_price),
            "implied_high_pct": calc_implied_pct(res_sa.get("target_high"), cur_price),
            "implied_low_pct": calc_implied_pct(res_sa.get("target_low"), cur_price),
            "recommendation_key": res_sa.get("consensus"),
            "recommendation_mean": None,
            "updated": res_sa.get("updated"),
        }
    elif bundle["consensus"] and cur_price is not None and bundle["consensus"].get("current_price") is None:
        bundle["consensus"]["current_price"] = cur_price
        for k_t, k_i in (
            ("target_mean", "implied_mean_pct"),
            ("target_median", "implied_median_pct"),
            ("target_high", "implied_high_pct"),
            ("target_low", "implied_low_pct"),
        ):
            bundle["consensus"][k_i] = calc_implied_pct(bundle["consensus"].get(k_t), cur_price)

    # 如果 Yahoo 13F 汇总缺失，用 Finviz 兜底基础持股比例
    if not bundle["holdings"] and res_fv.get("ok"):
        fv = res_fv.get("fields") or {}
        def parse_pct_str(s: str | None) -> float | None:
            if not s:
                return None
            return to_float(s.replace("%", "").strip()) / 100.0 if to_float(s.replace("%", "").strip()) is not None else None

        bundle["holdings"] = {
            "source": f"Finviz 备源（仅总量占比，无前十大明细；{res_fv.get('url')}）",
            "institutions_percent_held": parse_pct_str(fv.get("Inst Own")),
            "institutions_float_percent_held": None,
            "insiders_percent_held": parse_pct_str(fv.get("Insider Own")),
            "institutions_count": None,
            "top_institutions": [],
            "top_funds": [],
        }

    has_consensus = bool(
        bundle["consensus"]
        and (
            bundle["consensus"].get("target_mean") is not None
            or bundle["consensus"].get("target_median") is not None
        )
    )
    has_holdings = bool(
        bundle["holdings"]
        and (
            bundle["holdings"].get("institutions_percent_held") is not None
            or bundle["holdings"].get("top_institutions")
        )
    )
    bundle["ok"] = has_consensus or has_holdings
    return bundle


def render_markdown(bundle: dict[str, Any]) -> str:
    sym = bundle["ticker"]
    name = bundle.get("company_name") or ""
    title_suffix = f" ({name})" if name else ""
    src_st = bundle.get("sources_status") or {}
    yf_st = src_st.get("yahoo_finance") or {}
    sa_st = src_st.get("stockanalysis") or {}
    fv_st = src_st.get("finviz") or {}

    link_parts = []
    if yf_st.get("url"):
        link_parts.append(f"[Yahoo Analysis]({yf_st['url']})")
    if yf_st.get("holders_url"):
        link_parts.append(f"[Yahoo Holders]({yf_st['holders_url']})")
    if sa_st.get("url"):
        link_parts.append(f"[StockAnalysis]({sa_st['url']})")
    if fv_st.get("url"):
        link_parts.append(f"[Finviz]({fv_st['url']})")

    lines: list[str] = [
        f"# {sym}{title_suffix} 卖方目标价与 13F 机构持仓汇总",
        f"> 采样时间：`{bundle['fetched_at']}` ｜ 数据源状态："
        + " / ".join(
            f"{k}:{'OK' if v.get('ok') else 'ERR(' + str(v.get('error')) + ')'}"
            for k, v in src_st.items()
        ),
        *(
            [f"> 来源直达：" + " ｜ ".join(link_parts)]
            if link_parts
            else []
        ),
        "",
    ]

    # 1. 卖方一致目标价
    cons = bundle.get("consensus") or {}
    lines.append("## 1. 卖方一致目标价（Sell-Side Consensus）")
    if not cons or (cons.get("target_mean") is None and cons.get("target_median") is None):
        lines.append("- ⚠️ 暂未获取到卖方一致目标价数据（主备源均无有效覆盖）。")
    else:
        lines.append(f"- **主口径来源**：{cons.get('source', 'N/A')}")
        lines.append(
            f"- **参考现价**：`{fmt_price(cons.get('current_price'))}` ({cons.get('currency', 'USD')}) ｜ "
            f"**分析师覆盖人数**：`{cons.get('analyst_count') if cons.get('analyst_count') is not None else 'N/A'}` ｜ "
            f"**综合评级**：`{cons.get('recommendation_key') or 'N/A'}`"
            + (
                f"（均分 `{cons['recommendation_mean']:.2f}`，1=强买 ~ 5=卖出）"
                if cons.get("recommendation_mean") is not None
                else ""
            )
        )
        lines.append("")
        lines.append("| 指标 | 目标价 | 相对现价隐含空间 |")
        lines.append("| :--- | :---: | :---: |")
        lines.append(
            f"| **均值（Mean）** | `{fmt_price(cons.get('target_mean'))}` | `{fmt_pct(cons.get('implied_mean_pct'))}` |"
        )
        lines.append(
            f"| **中位数（Median）** | `{fmt_price(cons.get('target_median'))}` | `{fmt_pct(cons.get('implied_median_pct'))}` |"
        )
        lines.append(
            f"| **最高（High）** | `{fmt_price(cons.get('target_high'))}` | `{fmt_pct(cons.get('implied_high_pct'))}` |"
        )
        lines.append(
            f"| **最低（Low）** | `{fmt_price(cons.get('target_low'))}` | `{fmt_pct(cons.get('implied_low_pct'))}` |"
        )

        # 备源交叉对照
        sa = bundle.get("consensus_crosscheck")
        if sa and "StockAnalysis" not in str(cons.get("source")):
            lines.append("")
            lines.append(
                f"- **备源交叉核验（StockAnalysis，更新 `{sa.get('updated') or 'N/A'}`）**："
                f"覆盖 `{sa.get('analyst_count')}` 家 ｜ 共识 `{sa.get('consensus')}` ｜ "
                f"均值 `{fmt_price(sa.get('target_mean'))}` / 中位 `{fmt_price(sa.get('target_median'))}` / "
                f"区间 `{fmt_price(sa.get('target_low'))}–{fmt_price(sa.get('target_high'))}`"
            )
    lines.append("")

    # 1.2 评级分布与近 4 月趋势
    trend = bundle.get("recommendation_trend") or []
    lines.append("### 1.1 卖方评级分布与近月趋势")
    if not trend:
        lines.append("- 暂无分档评级分布数据。")
    else:
        lines.append("| 周期 | Strong Buy | Buy | Hold | Sell | Strong Sell | 总计 | Buy 占比 |")
        lines.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for row in trend:
            lines.append(
                f"| `{row['period']}` | {row['strong_buy']} | {row['buy']} | {row['hold']} | "
                f"{row['sell']} | {row['strong_sell']} | {row['total']} | "
                f"`{fmt_pct(row.get('buy_ratio'), signed=False)}` |"
            )
    lines.append("")

    # 1.3 近期券商评级与目标价动态
    ratings = bundle.get("recent_ratings") or []
    lines.append("### 1.2 近期券商评级与目标价动态")
    if not ratings:
        lines.append("- 暂无近期券商评级动态。")
    else:
        lines.append("| 日期 | 券商/机构 | 动作 | 评级变化 | 目标价动作 | 目标价变动 |")
        lines.append("| :---: | :--- | :---: | :--- | :---: | :--- |")
        for ev in ratings:
            grade_str = (
                f"{ev['from_grade']} → {ev['to_grade']}"
                if ev["from_grade"] and ev["from_grade"] != ev["to_grade"]
                else (ev["to_grade"] or "N/A")
            )
            if ev["current_target"] is not None and ev["prior_target"] is not None:
                pt_str = f"{fmt_price(ev['prior_target'])} → {fmt_price(ev['current_target'])}"
            elif ev["current_target"] is not None:
                pt_str = fmt_price(ev["current_target"])
            else:
                pt_str = "N/A"
            lines.append(
                f"| `{ev['date']}` | {ev['firm']} | {ev['action_cn']} | {grade_str} | "
                f"{ev['price_target_action_cn'] or 'N/A'} | `{pt_str}` |"
            )
    lines.append("")

    # 2. 13F 机构持仓汇总
    hold = bundle.get("holdings") or {}
    lines.append("## 2. 13F 机构持仓汇总（季度披露，T+45 滞后）")
    if not hold:
        lines.append("- ⚠️ 暂未获取到 13F 机构持仓数据。")
    else:
        lines.append(f"- **来源**：{hold.get('source', 'N/A')}")
        inst_cnt = hold.get("institutions_count")
        lines.append(
            f"- **机构持股比例**：`{fmt_pct(hold.get('institutions_percent_held'), signed=False)}` ｜ "
            f"**占流通股比例**：`{fmt_pct(hold.get('institutions_float_percent_held'), signed=False)}` ｜ "
            f"**内部人持股比例**：`{fmt_pct(hold.get('insiders_percent_held'), signed=False)}` ｜ "
            f"**持仓机构总数**：`{f'{inst_cnt:,}' if inst_cnt is not None else 'N/A'}`"
        )
        fv = bundle.get("finviz_supplement")
        if fv:
            extras = []
            if fv.get("Inst Own"):
                extras.append(f"Inst Own `{fv['Inst Own']}`")
            if fv.get("Inst Trans"):
                extras.append(f"Inst Trans `{fv['Inst Trans']}`")
            if fv.get("Short Float"):
                extras.append(f"Short Float `{fv['Short Float']}`")
            if extras:
                lines.append(f"- **Finviz 辅助参考**：" + " ｜ ".join(extras))
        lines.append("")

        top_inst = hold.get("top_institutions") or []
        lines.append("### 2.1 前十大 13F 机构持仓明细")
        if not top_inst:
            lines.append("- 暂无前十大机构持仓明细。")
        else:
            lines.append("| 排名 | 机构名称 | 持股数 | 持股市值 | 占总股本 | 变动比例 | 方向 | 报告期 |")
            lines.append("| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
            for h in top_inst:
                lines.append(
                    f"| {h['rank']} | {h['organization']} | `{fmt_shares(h['shares'])}` | "
                    f"`{fmt_usd(h['value_usd'])}` | `{fmt_pct(h['pct_held'], signed=False)}` | "
                    f"`{fmt_pct(h['pct_change'])}` | {h['direction']} | `{h['report_date']}` |"
                )
        lines.append("")

        top_funds = hold.get("top_funds") or []
        if top_funds:
            lines.append("### 2.2 前五大公募/ETF 基金持仓补充（N-PORT / 季报）")
            lines.append("| 排名 | 基金名称 | 持股数 | 持股市值 | 占总股本 | 变动比例 | 方向 | 报告期 |")
            lines.append("| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
            for h in top_funds:
                lines.append(
                    f"| {h['rank']} | {h['organization']} | `{fmt_shares(h['shares'])}` | "
                    f"`{fmt_usd(h['value_usd'])}` | `{fmt_pct(h['pct_held'], signed=False)}` | "
                    f"`{fmt_pct(h['pct_change'])}` | {h['direction']} | `{h['report_date']}` |"
                )
            lines.append("")

    # 3. 更新频率与局限性提示
    lines.append("## 3. 数据更新频率与局限性提示")
    for note in bundle.get("limitations") or []:
        lines.append(f"- {note}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="免费卖方一致目标价、评级动态与 13F 机构持仓数据采集（只读、免 API Key）"
    )
    parser.add_argument("ticker", help="美股股票代码，例如 NVDA、SPCX、TTWO")
    parser.add_argument(
        "--top-holders",
        type=int,
        default=10,
        help="展示前 N 大机构持仓明细（默认 10）",
    )
    parser.add_argument(
        "--recent-ratings",
        type=int,
        default=10,
        help="展示近期 N 条券商评级与目标价动态（默认 10）",
    )
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出")
    args = parser.parse_args()

    bundle = collect_consensus_holdings(
        args.ticker,
        top_holders=max(1, args.top_holders),
        recent_ratings=max(1, args.recent_ratings),
    )
    if args.json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(bundle))
    return 0 if bundle.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
