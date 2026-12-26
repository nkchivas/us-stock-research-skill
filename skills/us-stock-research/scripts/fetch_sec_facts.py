#!/usr/bin/env python3
"""
SEC EDGAR companyfacts API 三表关键科目结构化提取（只读、免 API Key、纯标准库）

核心能力：
1. Ticker 自动解析 CIK：主源 SEC company_tickers.json，带 24h 本地临时缓存 + 原子写。
2. 调用 SEC companyfacts API（https://data.sec.gov/api/xbrl/companyfacts/CIK{10位}.json），
   提取关键 us-gaap 标签并输出结构化 JSON bundle。
3. 关键标签（首个有数据者生效，后者为回退）：
   - 营收：RevenueFromContractWithCustomerExcludingAssessedTax -> Revenues
   - 净利润：NetIncomeLoss
   - 营业利润：OperatingIncomeLoss
   - 总资产 / 总负债 / 股东权益：Assets / Liabilities / StockholdersEquity
   - 经营现金流：NetCashProvidedByUsedInOperatingActivities
   - 资本开支：PaymentsToAcquirePropertyPlantAndEquipment
   - 流通股数：CommonStockSharesOutstanding
4. 期别规则：
   - 流量科目（营收/净利/营业利润/OCF/CapEx）季度值 = 时长 70-110 天的条目
     （10-Q 三个月值；10-K 内披露的 Q4 三个月值也计入，因 Q4 无 10-Q），
     按 (fy, fp) 去重保留最新 filed，按 fy/fp 排序取最近 8 个季度；
     年度值 = 时长 300-400 天的条目，按 fy 去重保留最新 filed，取最近 2 个年度。
   - 存量科目（资产/负债/权益/股数）季度值 = 全部 10-Q/10-K 期末条目按 end 去重
     （保留最新 filed），按 end 排序取最近 8 个期末；年度值 = fp=FY 条目按 fy 去重取最近 2 个。

合规与风控说明：
- 合规 User-Agent（环境变量 SEC_USER_AGENT 覆盖，默认带联系邮箱）。
- 全局限速 <= 5.5 req/s（min_interval=0.19s，低于 SEC 10 req/s 上限）。
- 429/5xx 指数退避重试、超时控制。
- 纯只读公开请求，绝不编造缺失值；缺标签时记入 limitations。

用法：
  python scripts/fetch_sec_facts.py --ticker AAPL
  python scripts/fetch_sec_facts.py --ticker AAPL --out aapl_sec_facts.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_SEC_UA = os.environ.get(
    "SEC_USER_AGENT",
    "USStockResearchSkill/1.0 (contact@example.com)",
)

# SEC 要求 <= 10 req/s；0.19s 间隔 => 最多约 5.26 req/s
MIN_INTERVAL_SEC = 0.19
TICKERS_CACHE_PATH = os.path.join(tempfile.gettempdir(), "sec_company_tickers_cache.json")
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANYFACTS_URL_TMPL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"

QUARTER_FORMS = ("10-Q", "10-Q/A", "10-K", "10-K/A")
QUARTER_DURATION_DAYS = (70, 110)
ANNUAL_DURATION_DAYS = (300, 400)
QUARTER_LIMIT = 8
ANNUAL_LIMIT = 2
SHARES_LIMIT = 4

# (输出键, [标签优先级], 是否流量科目)
TAG_SPECS: list[tuple[str, list[str], bool]] = [
    ("revenue", ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"], True),
    ("net_income", ["NetIncomeLoss"], True),
    ("operating_income", ["OperatingIncomeLoss"], True),
    ("assets", ["Assets"], False),
    ("liabilities", ["Liabilities"], False),
    ("stockholders_equity", ["StockholdersEquity"], False),
    ("ocf", ["NetCashProvidedByUsedInOperatingActivities"], True),
    ("capex", ["PaymentsToAcquirePropertyPlantAndEquipment"], True),
]

SHARES_TAGS = ["CommonStockSharesOutstanding"]


class _RateLimiter:
    """全局限速器：任意两次请求间隔 >= min_interval 秒。"""

    def __init__(self, min_interval: float = MIN_INTERVAL_SEC) -> None:
        self.min_interval = min_interval
        self._last_ts = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last_ts
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_ts = time.monotonic()


_limiter = _RateLimiter()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get_json(url: str, timeout: int = 25, retries: int = 2, user_agent: str | None = None) -> tuple[bool, Any, str]:
    """带限速、超时与 429/5xx 退避重试的 JSON GET。返回 (ok, payload, err)。"""
    ua = user_agent or DEFAULT_SEC_UA
    last_err = "unknown error"
    for attempt in range(retries + 1):
        _limiter.wait()
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": ua,
                "Accept": "application/json, */*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read().decode("utf-8", errors="replace")
            return True, json.loads(data), ""
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
                continue
            return False, None, last_err
        except Exception as exc:  # URLError / TimeoutError / json decode 等
            last_err = str(exc)
            if attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
                continue
            return False, None, last_err
    return False, None, last_err


def resolve_cik(ticker: str, explicit_cik: str | None = None, user_agent: str | None = None) -> dict[str, Any]:
    """ticker -> CIK（SEC company_tickers.json，24h 本地缓存 + 原子写）。"""
    sym = ticker.strip().upper().replace(".US", "")
    if explicit_cik:
        digits = "".join(ch for ch in explicit_cik if ch.isdigit())
        if digits:
            return {"ok": True, "cik10": digits.zfill(10), "title": "", "source": "CLI --cik"}

    tickers_data: dict[str, Any] | None = None
    source_label = "SEC company_tickers.json"
    try:
        if os.path.exists(TICKERS_CACHE_PATH):
            age = time.time() - os.path.getmtime(TICKERS_CACHE_PATH)
            if age < 86400:
                with open(TICKERS_CACHE_PATH, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                    if isinstance(cached, dict) and len(cached) >= 1000:
                        tickers_data = cached
                        source_label = "SEC company_tickers.json (24h cache)"
    except Exception:
        tickers_data = None

    if tickers_data is None:
        ok, data, _ = http_get_json(COMPANY_TICKERS_URL, timeout=25, user_agent=user_agent)
        if ok and isinstance(data, dict):
            tickers_data = data
            if len(data) >= 1000:
                try:
                    tmp_path = f"{TICKERS_CACHE_PATH}.{os.getpid()}.tmp"
                    with open(tmp_path, "w", encoding="utf-8") as fh:
                        json.dump(data, fh)
                    os.replace(tmp_path, TICKERS_CACHE_PATH)
                except Exception:
                    pass

    if isinstance(tickers_data, dict):
        sym_candidates = {sym, sym.replace(".", "-"), sym.replace("-", ".")}
        for item in tickers_data.values():
            if isinstance(item, dict) and str(item.get("ticker", "")).upper() in sym_candidates:
                cik_num = int(item["cik_str"])
                return {
                    "ok": True,
                    "cik10": str(cik_num).zfill(10),
                    "title": item.get("title") or "",
                    "source": source_label,
                }

    return {"ok": False, "error": f"Unable to resolve CIK for ticker {sym} via SEC company_tickers.json"}


def _parse_date(s: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def _fmt_entry(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "start": e.get("start"),
        "end": e.get("end"),
        "val": e.get("val"),
        "fy": e.get("fy"),
        "fp": e.get("fp"),
        "filed": e.get("filed"),
        "form": e.get("form"),
        "accn": e.get("accn"),
    }


def _dedupe_keep_latest_filed(rows: list[dict[str, Any]], key_fn) -> list[dict[str, Any]]:
    """按 key_fn 去重，同一 key 保留 filed 最新的一条。"""
    best: dict[Any, dict[str, Any]] = {}
    for e in rows:
        k = key_fn(e)
        if k is None:
            continue
        cur = best.get(k)
        if cur is None or str(e.get("filed") or "") > str(cur.get("filed") or ""):
            best[k] = e
    return list(best.values())


def _extract_flow(
    entries: list[dict[str, Any]],
    duration_range: tuple[int, int],
    dedupe_key_fn,
) -> list[dict[str, Any]]:
    """流量科目：按时长过滤条目，按 dedupe_key_fn 去重保留最新 filed 并排序。"""
    lo, hi = duration_range
    rows: list[dict[str, Any]] = []
    for e in entries:
        if e.get("form") not in QUARTER_FORMS:
            continue
        start_d = _parse_date(e.get("start"))
        end_d = _parse_date(e.get("end"))
        if start_d is None or end_d is None:
            continue
        duration = (end_d - start_d).days
        if not (lo <= duration <= hi):
            continue
        rows.append(e)
    deduped = _dedupe_keep_latest_filed(rows, key_fn=dedupe_key_fn)
    deduped.sort(key=lambda e: (int(e.get("fy") or 0), str(e.get("fp") or "")))
    return [_fmt_entry(e) for e in deduped]


def extract_quarters(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # 按期 (start,end) 去重而非 (fy,fp)：10-K/10-Q 的比较期列带申报文件自身的
    # fy/fp（实测 NVDA 10-K 的所有季度比较列均为 fp=FY），按 (fy,fp) 去重会把
    # 同一申报文件里的多个季度折叠成一个键，丢掉最近季度（实测丢 3 个季度）。
    rows = _extract_flow(
        entries,
        QUARTER_DURATION_DAYS,
        dedupe_key_fn=lambda e: (e.get("start"), e.get("end")),
    )
    rows.sort(key=lambda e: str(e.get("end") or ""))
    return rows[-QUARTER_LIMIT:]


def extract_annuals(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # 同期理由：年度比较列同样带申报文件的 fy，按期去重才能对齐真实报告期。
    rows = _extract_flow(
        entries,
        ANNUAL_DURATION_DAYS,
        dedupe_key_fn=lambda e: (e.get("start"), e.get("end")),
    )
    rows.sort(key=lambda e: str(e.get("end") or ""))
    return rows[-ANNUAL_LIMIT:]


def extract_instants(
    entries: list[dict[str, Any]], annual: bool
) -> list[dict[str, Any]]:
    """存量科目：季度 = 全部 10-Q/10-K 期末条目按 end 去重；年度 = fp=FY 按 fy 去重。"""
    rows = [e for e in entries if e.get("form") in QUARTER_FORMS and e.get("end")]
    if annual:
        rows = [e for e in rows if e.get("fp") == "FY"]
        deduped = _dedupe_keep_latest_filed(rows, key_fn=lambda e: e.get("fy"))
        deduped.sort(key=lambda e: int(e.get("fy") or 0))
        return [_fmt_entry(e) for e in deduped[-ANNUAL_LIMIT:]]
    deduped = _dedupe_keep_latest_filed(rows, key_fn=lambda e: e.get("end"))
    deduped.sort(key=lambda e: str(e.get("end") or ""))
    return [_fmt_entry(e) for e in deduped[-QUARTER_LIMIT:]]


def _pick_tag(facts: dict[str, Any], tags: list[str]) -> tuple[str | None, list[dict[str, Any]]]:
    """在候选标签中挑选数据最新鲜的标签，返回 (命中标签, 单位条目列表)。

    不以声明优先级直接取首个有数据的标签：公司可能中途换 XBRL 标签
    （实测 NVDA 2022 年后弃用 RevenueFromContractWithCustomerExcludingAssessedTax
    改报 Revenues，旧标签数据停在 2022 但仍在 API 中）。故按「最新 filed 日期」
    在全部有数据的候选中择优，并列时取条目数多者，再并列取列表靠前（原优先级）。
    """
    us_gaap = facts.get("us-gaap") if isinstance(facts, dict) else None
    if not isinstance(us_gaap, dict):
        return None, []
    candidates: list[tuple[str, str, int, int]] = []  # (tag, max_filed, count, priority)
    for prio, tag in enumerate(tags):
        node = us_gaap.get(tag)
        if not isinstance(node, dict):
            continue
        units = node.get("units")
        if not isinstance(units, dict) or not units:
            continue
        best_unit = max(units.values(), key=lambda u: len(u) if isinstance(u, list) else 0)
        if not isinstance(best_unit, list) or not best_unit:
            continue
        entries = [e for e in best_unit if isinstance(e, dict)]
        max_filed = max((str(e.get("filed") or "") for e in entries), default="")
        candidates.append((tag, max_filed, len(entries), prio))
    if not candidates:
        return None, []
    # 最新 filed 优先 -> 条目数多者优先 -> 原列表优先级
    tag, _filed, _cnt, _prio = max(candidates, key=lambda c: (c[1], c[2], -c[3]))
    node = us_gaap.get(tag) or {}
    units = node.get("units") or {}
    best_unit = max(units.values(), key=lambda u: len(u) if isinstance(u, list) else 0)
    return tag, [e for e in best_unit if isinstance(e, dict)]


def extract_facts(companyfacts: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """从 companyfacts 响应提取结构化 facts。返回 (facts, tags_used, limitations)。"""
    facts_root = companyfacts.get("facts") if isinstance(companyfacts, dict) else None
    out: dict[str, Any] = {}
    tags_used: dict[str, str] = {}
    limitations: list[str] = []

    for key, tags, is_flow in TAG_SPECS:
        hit_tag, entries = _pick_tag(facts_root or {}, tags)
        if hit_tag is None:
            limitations.append(f"us-gaap 标签 {' / '.join(tags)} 均无数据，{key} 未提取。")
            out[f"{key}_q"] = []
            out[f"{key}_a"] = []
            continue
        tags_used[key] = hit_tag
        if is_flow:
            out[f"{key}_q"] = extract_quarters(entries)
            out[f"{key}_a"] = extract_annuals(entries)
        else:
            out[f"{key}_q"] = extract_instants(entries, annual=False)
            out[f"{key}_a"] = extract_instants(entries, annual=True)

    shares_tag, shares_entries = _pick_tag(facts_root or {}, SHARES_TAGS)
    if shares_tag is None:
        limitations.append("us-gaap 标签 CommonStockSharesOutstanding 无数据，shares_outstanding 未提取。")
        out["shares_outstanding"] = []
    else:
        tags_used["shares_outstanding"] = shares_tag
        rows = [e for e in shares_entries if e.get("form") in QUARTER_FORMS and e.get("end")]
        deduped = _dedupe_keep_latest_filed(rows, key_fn=lambda e: e.get("end"))
        deduped.sort(key=lambda e: str(e.get("end") or ""))
        out["shares_outstanding"] = [_fmt_entry(e) for e in deduped[-SHARES_LIMIT:]]

    # 完整性对账：流量年度 vs 期内季度覆盖。XBRL 常缺 Q4 单季值（10-K 不含
    # 单季比较列，Q4 只见于 8-K 业绩稿，不进 companyfacts 定期条目），消费者
    # 直接加总会把年度重构得低 30-50%（实测 NVDA/AAPL），必须显式标注缺失。
    completeness: dict[str, list[dict[str, Any]]] = {}
    for key, _tags, is_flow in TAG_SPECS:
        if not is_flow:
            continue
        qs = out.get(f"{key}_q") or []
        ans = out.get(f"{key}_a") or []
        if not ans or not qs:
            continue
        q_ends: list[dt.date] = [
            d for d in (_parse_date(q.get("end")) for q in qs) if d is not None
        ]
        gaps: list[dict[str, Any]] = []
        for a in ans:
            start_d = _parse_date(a.get("start"))
            end_d = _parse_date(a.get("end"))
            if start_d is None or end_d is None:
                continue
            n_expected = max(1, round((end_d - start_d).days / 91.25))
            n_present = sum(1 for qe in q_ends if start_d <= qe <= end_d)
            if n_present < n_expected:
                gaps.append({
                    "annual_end": str(a.get("end")),
                    "quarters_present": n_present,
                    "quarters_expected": n_expected,
                })
        if gaps:
            completeness[key] = gaps
    if completeness:
        out["completeness"] = completeness
        detail = "；".join(
            f"{k} 缺 {sum(g['quarters_expected'] - g['quarters_present'] for g in v)} 个单季"
            for k, v in sorted(completeness.items())
        )
        limitations.append(
            f"季度序列不完整（{detail}）：XBRL 常缺 Q4 单季值，**切勿将 8 个季度直接加总当年报使用**。"
        )

    # 拆股/并股跳变告警：相邻条目股数比 ≥3 视为单位不连续（未复权），
    # 否则消费者会看到假的 ~900% 股数增长（实测 NVDA 2024-06 拆股 10:1）。
    sh = out.get("shares_outstanding") or []
    sh_sorted = sorted(
        (s for s in sh if _parse_date(s.get("end")) is not None),
        key=lambda s: str(s.get("end") or ""),
    )
    for prev, cur in zip(sh_sorted, sh_sorted[1:]):
        pv, cv = prev.get("val"), cur.get("val")
        if isinstance(pv, (int, float)) and isinstance(cv, (int, float)) and pv > 0:
            ratio = cv / pv
            if ratio >= 3 or ratio <= (1 / 3):
                limitations.append(
                    f"shares_outstanding 在 {prev.get('end')}（{pv:,.0f} 股）与 {cur.get('end')}"
                    f"（{cv:,.0f} 股）之间出现 {ratio:.1f}x 跳变，疑似拆股/并股未复权，"
                    "跨期股数比较前须自行复权。"
                )
                break

    # 数据新鲜度告警：任一科目最新 filed 距今年数过长则提示（XBRL 标签漂移防护）
    today = dt.date.today()
    stale_keys = []
    for key, rows in out.items():
        if not isinstance(rows, list):
            continue
        latest = max((str(r.get("filed") or "")[:10] for r in rows if isinstance(r, dict)), default="")
        try:
            filed_d = dt.date.fromisoformat(latest)
        except ValueError:
            continue
        if (today - filed_d).days > 540:
            stale_keys.append(key)
    if stale_keys:
        limitations.append(
            "以下科目最新 XBRL 条目 filed 已超 18 个月（公司可能更换了披露标签，"
            "本脚本已按最新 filed 自动择优标签，仍请核对原文）：" + ", ".join(sorted(stale_keys))
        )

    limitations.append(
        "季度流量值取时长 70-110 天的条目；缺季常见于 Q4（10-K 无单季比较列）"
        "或公司仅披露累计 YTD 值（Q2/Q3），缺失已在 completeness 字段逐项标注，"
        "需以年报或原文核对。"
    )
    limitations.append(
        "companyfacts 为公司自报 XBRL 汇总，可能与财报展示口径（重分类/重述）存在差异；"
        "重仓决策前请核对最新 filed 的 10-Q/10-K 原文。"
    )
    return out, tags_used, limitations


def collect_sec_facts(
    ticker: str,
    explicit_cik: str | None = None,
    user_agent: str = DEFAULT_SEC_UA,
) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    cik_info = resolve_cik(sym, explicit_cik=explicit_cik, user_agent=user_agent)
    if not cik_info.get("ok"):
        return {"ok": False, "ticker": sym, "sampled_at_utc": utc_now_iso(), "error": cik_info.get("error")}

    cik10 = cik_info["cik10"]
    url = COMPANYFACTS_URL_TMPL.format(cik10=cik10)
    ok, payload, err = http_get_json(url, timeout=30, user_agent=user_agent)
    if not ok or not isinstance(payload, dict):
        return {
            "ok": False,
            "ticker": sym,
            "cik": cik10,
            "sampled_at_utc": utc_now_iso(),
            "error": f"Failed to fetch SEC companyfacts ({url}): {err}",
        }

    facts, tags_used, limitations = extract_facts(payload)
    return {
        "ok": True,
        "ticker": sym,
        "cik": cik10,
        "entity_name": payload.get("entityName") or cik_info.get("title") or sym,
        "sampled_at_utc": utc_now_iso(),
        "cik_source": cik_info.get("source"),
        "companyfacts_url": url,
        "tags_used": tags_used,
        "facts": facts,
        "limitations": limitations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="SEC EDGAR companyfacts API 三表关键科目结构化提取（只读、免 API Key）"
    )
    parser.add_argument("--ticker", required=True, help="美股股票代码，例如 AAPL、NVDA")
    parser.add_argument("--cik", default=None, help="可选：手动指定 SEC CIK（跳过自动解析）")
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_SEC_UA,
        help="合规 SEC User-Agent（默认读取 SEC_USER_AGENT 环境变量）",
    )
    parser.add_argument("--out", default=None, help="可选：将 JSON bundle 写入文件（同时仍打印到 stdout）")
    args = parser.parse_args(argv)

    bundle = collect_sec_facts(ticker=args.ticker, explicit_cik=args.cik, user_agent=args.user_agent)
    text = json.dumps(bundle, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0 if bundle.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
