#!/usr/bin/env python3
"""
免费中英双语新闻、英文反方排雷与海外散户社区舆论聚合脚本（只读、免 API Key、零第三方依赖）

核心覆盖渠道（全部并发抓取，各子源独立容错降级，绝不编造缺失数据）：
1. Google News RSS · 英文综合财经新闻（hl=en-US）：近期主流英文媒体报道与情绪风向；
2. Google News RSS · 英文反方/空头/风险专项（hl=en-US）：自动拼接 risk / "bear case" / downgrade /
   lawsuit / investigation / valuation / short 等检索词，专攻第 3 层「强制寻找反方观点」纪律；
3. Google News RSS · 中文财经舆情（hl=zh-CN 主源 + hl=zh-TW 补充）：覆盖简体与繁体中文财经媒体报道；
4. Yahoo Finance News（Search JSON 主源 + Headline RSS 备源）：英文财经权威媒体直达链接与精确发布时间；
5. Reddit 海外投资社区舆论（双通道）：
   - 通道 A（直连检索）：尝试拉取 r/stocks+investing+wallstreetbets+SecurityAnalysis 近期热帖
     （支持多子版块与热度排序；若运行环境 IP 遭遇 Reddit 403/429 限制，如实记录并优雅降级）；
   - 通道 B（ApeWisdom 公开聚合）：拉取 Reddit 全站美股讨论热度排名、24h 提及数、点赞数及 24h 排名变化；
6. StockTwits 公开散户情绪脉搏（辅助）：拉取关注人数及近 30 条帖子中显式标注 Bullish / Bearish 的多空比。

用法：
  python scripts/fetch_news_sentiment.py NVDA --company "Nvidia" --cn-name "英伟达"
  python scripts/fetch_news_sentiment.py SPCX --company "SpaceX" --cn-name "SpaceX" --days 30 --limit 8
  python scripts/fetch_news_sentiment.py NVDA --company "Nvidia" --cn-name "英伟达" --json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import email.utils
import html as htmllib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# http_common 与本脚本同目录：脚本被直接执行时 sys.path[0] 已是脚本目录；
# 若被其他入口以模块方式导入（此时 sys.path 可能不含脚本目录），兜底加入。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
import http_common  # noqa: E402

# Google News 4 路并发共用一个 limiter：全局限速（默认 ≤5.5 req/s）+ 每 host 2 并发槽
_GNEWS_LIMITER = http_common.RateLimiter()
_GNEWS_HOST = "news.google.com"

CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
REDDIT_UA = "python:us-stock-research-skill:v1.0 (read-only public research)"

BEAR_QUERY_CLAUSE = (
    '(risk OR "bear case" OR downgrade OR lawsuit OR investigation OR valuation OR short)'
)
BEAR_KEYWORDS = [
    "downgrade", "lawsuit", "investigation", "sec probe", "antitrust", "short",
    "bear", "overvalued", "valuation", "risk", "bubble", "warning", "cut",
    "decline", "slump", "plunge", "miss", "tariff", "ban", "probe", "debt",
    "dilution", "margin", "competition", "headwind", "concern",
]
NOISE_TITLES = {"META_TITLE_QUOTE", "Yahoo Finance", "Google News"}


# ---------------------------------------------------------------------------
# HTTP & Parsing Helpers
# ---------------------------------------------------------------------------

def http_get_text(
    url: str,
    user_agent: str = CHROME_UA,
    timeout: int = 12,
    accept: str = "*/*",
    prefer_curl: bool = False,
) -> tuple[bool, int, str]:
    """Read-only HTTP GET returning (ok, http_status, body_or_error)."""
    curl_bin = shutil.which("curl")
    if prefer_curl and curl_bin:
        cmd = [
            curl_bin, "-4", "-sS", "-L", "--max-time", str(timeout),
            "-w", "\n__HTTP_CODE__%{http_code}",
            "-H", f"User-Agent: {user_agent}",
            "-H", f"Accept: {accept}",
            url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 4)
            out = proc.stdout.decode("utf-8", errors="replace")
            if "__HTTP_CODE__" in out:
                body, code_s = out.rsplit("__HTTP_CODE__", 1)
                code = int(code_s.strip()) if code_s.strip().isdigit() else 0
                if 200 <= code < 300:
                    return True, code, body
                return False, code, f"HTTP {code}" if code else (proc.stderr.decode("utf-8", errors="replace").strip() or "curl error")
        except Exception as exc:
            return False, 0, str(exc)

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return True, int(resp.status), raw
    except urllib.error.HTTPError as exc:
        return False, int(exc.code), f"HTTP {exc.code} {exc.reason}"
    except Exception as exc:
        return False, 0, str(exc)


def parse_rfc_date(raw: str | None) -> tuple[str, float]:
    """Parse RFC 2822 / ISO date string into (YYYY-MM-DD HH:MM UTC, unix_ts)."""
    if not raw:
        return "N/A", 0.0
    s = raw.strip()
    try:
        parsed = email.utils.parsedate_to_datetime(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        utc_dt = parsed.astimezone(dt.timezone.utc)
        return utc_dt.strftime("%Y-%m-%d %H:%M UTC"), utc_dt.timestamp()
    except Exception:
        pass
    try:
        iso = s.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        utc_dt = parsed.astimezone(dt.timezone.utc)
        return utc_dt.strftime("%Y-%m-%d %H:%M UTC"), utc_dt.timestamp()
    except Exception:
        return s[:19], 0.0


def fmt_unix_ts(ts: Any) -> tuple[str, float]:
    try:
        val = float(ts)
        if val <= 0:
            return "N/A", 0.0
        utc_dt = dt.datetime.fromtimestamp(val, tz=dt.timezone.utc)
        return utc_dt.strftime("%Y-%m-%d %H:%M UTC"), val
    except Exception:
        return "N/A", 0.0


def norm_title_key(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())
    return cleaned[:48]


def split_gnews_title(raw_title: str, explicit_source: str = "") -> tuple[str, str]:
    """Google News RSS titles typically end with ' - Publisher Name'."""
    t = htmllib.unescape(raw_title or "").strip()
    src = htmllib.unescape(explicit_source or "").strip()
    if " - " in t:
        head, tail = t.rsplit(" - ", 1)
        if not src and len(tail) <= 45:
            src = tail.strip()
            t = head.strip()
        elif src and tail.strip().lower() == src.lower():
            t = head.strip()
    return t, src


def is_noise_headline(title: str) -> bool:
    if not title or len(title.strip()) < 6:
        return True
    for bad in NOISE_TITLES:
        if bad.lower() in title.lower():
            return True
    return False


def match_bear_tags(title: str) -> list[str]:
    low = title.lower()
    hits = [kw for kw in BEAR_KEYWORDS if kw in low]
    return hits[:4]


# ---------------------------------------------------------------------------
# Individual Channel Collectors
# ---------------------------------------------------------------------------

def fetch_google_news_rss(
    query: str,
    hl: str,
    gl: str,
    ceid: str,
    limit: int,
    tag_bear: bool = False,
) -> dict[str, Any]:
    url = (
        "https://news.google.com/rss/search?"
        + urllib.parse.urlencode({"q": query, "hl": hl, "gl": gl, "ceid": ceid})
    )
    # 内部委托 http_common.fetch_text：真指数退避重试 429/5xx、尊重 Retry-After、
    # 403/404 不重试直接报错；返回 dict 的 key 与取值口径保持不变。
    try:
        with _GNEWS_LIMITER.throttle(_GNEWS_HOST):
            body, _resp_headers = http_common.fetch_text(
                url,
                timeout=14,
                retries=3,
                headers=http_common.headers_with_ua({
                    "User-Agent": CHROME_UA,
                    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
                }),
            )
        status = 200
    except http_common.HttpError as exc:
        return {"ok": False, "status": exc.status, "error": str(exc), "query": query, "url": url, "items": []}
    except Exception as exc:
        return {"ok": False, "status": 0, "error": str(exc), "query": query, "url": url, "items": []}

    try:
        root = ET.fromstring(body.encode("utf-8"))
    except Exception as exc:
        return {"ok": False, "status": status, "error": f"XML parse error: {exc}", "query": query, "url": url, "items": []}

    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for node in root.findall(".//item"):
        raw_title = node.findtext("title") or ""
        src_el = node.find("source")
        src_name = (src_el.text or "").strip() if src_el is not None else ""
        title, publisher = split_gnews_title(raw_title, src_name)
        if is_noise_headline(title):
            continue
        key = norm_title_key(title)
        if not key or key in seen:
            continue
        seen.add(key)

        pub_str, ts = parse_rfc_date(node.findtext("pubDate"))
        link = (node.findtext("link") or "").strip()
        rec: dict[str, Any] = {
            "title": title,
            "publisher": publisher or "Google News",
            "published_utc": pub_str,
            "ts": ts,
            "url": link,
        }
        if tag_bear:
            rec["risk_tags"] = match_bear_tags(title)
        items.append(rec)

    items.sort(key=lambda x: x["ts"], reverse=True)
    return {
        "ok": True,
        "status": status,
        "query": query,
        "url": url,
        "total_fetched": len(items),
        "items": items[:limit],
    }


def fetch_chinese_news(
    sym: str, company: str, cn_name: str, days: int, limit: int
) -> dict[str, Any]:
    terms: list[str] = [sym]
    if cn_name and cn_name.upper() != sym:
        terms.append(f'"{cn_name}"' if " " in cn_name else cn_name)
    if company and company.upper() != sym and company.lower() != (cn_name or "").lower():
        terms.append(f'"{company}"' if " " in company else company)
    q = f"({' OR '.join(terms)}) when:{days}d"

    cn_res = fetch_google_news_rss(q, hl="zh-CN", gl="CN", ceid="CN:zh-Hans", limit=limit)
    items = list(cn_res.get("items") or [])
    sources_used = ["Google News zh-CN"] if cn_res.get("ok") else []
    errors: list[str] = [] if cn_res.get("ok") else [f"zh-CN: {cn_res.get('error')}"]

    # Supplement with zh-TW if zh-CN returned fewer than limit items
    if len(items) < limit:
        tw_res = fetch_google_news_rss(q, hl="zh-TW", gl="TW", ceid="TW:zh-Hant", limit=limit)
        if tw_res.get("ok"):
            sources_used.append("Google News zh-TW")
            seen = {norm_title_key(it["title"]) for it in items}
            for it in tw_res.get("items") or []:
                k = norm_title_key(it["title"])
                if k and k not in seen:
                    seen.add(k)
                    items.append(it)
        else:
            errors.append(f"zh-TW: {tw_res.get('error')}")

    items.sort(key=lambda x: x["ts"], reverse=True)
    return {
        "ok": bool(sources_used),
        "sources_used": sources_used,
        "query": q,
        "errors": errors,
        "total_fetched": len(items),
        "items": items[:limit],
    }


def fetch_yahoo_news(sym: str, limit: int) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    sources_used: list[str] = []
    errors: list[str] = []

    # Primary: Yahoo Finance Search JSON (query2 -> query1 failover)
    search_ok = False
    for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
        url = (
            f"https://{host}/v1/finance/search?"
            + urllib.parse.urlencode({"q": sym, "newsCount": max(limit * 2, 12), "quotesCount": 1})
        )
        ok, status, body = http_get_text(url, user_agent=CHROME_UA, timeout=12, accept="application/json")
        if ok:
            try:
                payload = json.loads(body)
                for n in payload.get("news") or []:
                    title = htmllib.unescape(n.get("title") or "").strip()
                    if is_noise_headline(title):
                        continue
                    k = norm_title_key(title)
                    if k in seen:
                        continue
                    seen.add(k)
                    pub_str, ts = fmt_unix_ts(n.get("providerPublishTime"))
                    items.append(
                        {
                            "title": title,
                            "publisher": n.get("publisher") or "Yahoo Finance",
                            "published_utc": pub_str,
                            "ts": ts,
                            "url": n.get("link") or "",
                            "related_tickers": n.get("relatedTickers") or [],
                        }
                    )
                search_ok = True
                sources_used.append(f"Yahoo Search JSON ({host})")
                break
            except Exception as exc:
                errors.append(f"{host}: JSON parse error ({exc})")
        else:
            errors.append(f"{host}: {body}")

    # Secondary / Supplement: Yahoo Finance Headline RSS
    if not search_ok or len(items) < limit:
        rss_url = (
            "https://feeds.finance.yahoo.com/rss/2.0/headline?"
            + urllib.parse.urlencode({"s": sym, "region": "US", "lang": "en-US"})
        )
        ok, status, body = http_get_text(
            rss_url,
            user_agent=CHROME_UA,
            timeout=12,
            accept="application/rss+xml, application/xml, text/xml",
        )
        if ok:
            try:
                root = ET.fromstring(body.encode("utf-8"))
                for node in root.findall(".//item"):
                    title = htmllib.unescape(node.findtext("title") or "").strip()
                    if is_noise_headline(title):
                        continue
                    k = norm_title_key(title)
                    if k in seen:
                        continue
                    seen.add(k)
                    pub_str, ts = parse_rfc_date(node.findtext("pubDate"))
                    items.append(
                        {
                            "title": title,
                            "publisher": "Yahoo Finance RSS",
                            "published_utc": pub_str,
                            "ts": ts,
                            "url": (node.findtext("link") or "").strip(),
                            "related_tickers": [sym],
                        }
                    )
                sources_used.append("Yahoo Headline RSS")
            except Exception as exc:
                errors.append(f"Yahoo RSS parse error: {exc}")
        else:
            errors.append(f"Yahoo RSS: {body}")

    items.sort(key=lambda x: x["ts"], reverse=True)
    return {
        "ok": bool(sources_used),
        "sources_used": sources_used,
        "errors": errors,
        "total_fetched": len(items),
        "items": items[:limit],
    }


def _days_to_reddit_t(days: int) -> str:
    if days <= 1:
        return "day"
    if days <= 7:
        return "week"
    if days <= 31:
        return "month"
    return "year"


def fetch_reddit_direct(
    sym: str, company: str, subreddits: list[str], days: int, limit: int
) -> dict[str, Any]:
    """Try Reddit public JSON/RSS directly (works on residential IPs; cleanly degrades on 403/429)."""
    subs_joined = "+".join(subreddits)
    q = f"{sym} OR {company}" if (company and company.upper() != sym) else sym
    t_param = _days_to_reddit_t(days)
    params = urllib.parse.urlencode(
        {"q": q, "restrict_sr": "1", "sort": "top", "t": t_param, "limit": max(limit * 2, 15)}
    )
    attempts = [
        ("www.reddit.com JSON", f"https://www.reddit.com/r/{subs_joined}/search.json?{params}", "json"),
        ("old.reddit.com JSON", f"https://old.reddit.com/r/{subs_joined}/search.json?{params}", "json"),
        ("r/stocks RSS", f"https://www.reddit.com/r/stocks/search.rss?{params}", "rss"),
    ]
    errors: list[str] = []
    seen: set[str] = set()
    posts: list[dict[str, Any]] = []

    for label, url, kind in attempts:
        ok, status, body = http_get_text(
            url,
            user_agent=REDDIT_UA,
            timeout=10,
            accept="application/json" if kind == "json" else "application/atom+xml, application/xml",
            prefer_curl=True,
        )
        if not ok:
            errors.append(f"{label}: {body}")
            continue

        if kind == "json":
            try:
                data = json.loads(body)
                children = (data.get("data") or {}).get("children") or []
                for ch in children:
                    d = ch.get("data") or {}
                    title = htmllib.unescape(d.get("title") or "").strip()
                    if not title:
                        continue
                    k = norm_title_key(title)
                    if k in seen:
                        continue
                    seen.add(k)
                    pub_str, ts = fmt_unix_ts(d.get("created_utc"))
                    permalink = d.get("permalink") or ""
                    full_url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink
                    score = int(d.get("score") or 0)
                    comments = int(d.get("num_comments") or 0)
                    posts.append(
                        {
                            "subreddit": f"r/{d.get('subreddit', '')}",
                            "title": title,
                            "score": score,
                            "num_comments": comments,
                            "engagement": score + comments * 2,
                            "published_utc": pub_str,
                            "ts": ts,
                            "url": full_url,
                        }
                    )
                posts.sort(key=lambda x: (x["engagement"], x["ts"]), reverse=True)
                return {
                    "ok": True,
                    "source": label,
                    "query": q,
                    "subreddits": subreddits,
                    "errors": errors,
                    "items": posts[:limit],
                }
            except Exception as exc:
                errors.append(f"{label}: JSON parse error ({exc})")
        else:
            try:
                root = ET.fromstring(body.encode("utf-8"))
                atom_ns = "{http://www.w3.org/2005/Atom}"
                entries = root.findall(f".//{atom_ns}entry")
                for ent in entries:
                    title = htmllib.unescape(ent.findtext(f"{atom_ns}title") or "").strip()
                    if not title:
                        continue
                    k = norm_title_key(title)
                    if k in seen:
                        continue
                    seen.add(k)
                    link_el = ent.find(f"{atom_ns}link")
                    href = link_el.attrib.get("href", "") if link_el is not None else ""
                    pub_str, ts = parse_rfc_date(ent.findtext(f"{atom_ns}updated"))
                    posts.append(
                        {
                            "subreddit": "r/stocks",
                            "title": title,
                            "score": None,
                            "num_comments": None,
                            "engagement": 0,
                            "published_utc": pub_str,
                            "ts": ts,
                            "url": href,
                        }
                    )
                return {
                    "ok": True,
                    "source": label,
                    "query": q,
                    "subreddits": ["stocks"],
                    "errors": errors,
                    "items": posts[:limit],
                }
            except Exception as exc:
                errors.append(f"{label}: RSS parse error ({exc})")

    return {
        "ok": False,
        "source": "Reddit Direct (unavailable on current IP)",
        "query": q,
        "subreddits": subreddits,
        "errors": errors,
        "note": (
            "Reddit 公开免登录接口常对云主机/代理 IP 返回 HTTP 403/429；"
            "已自动保留下方 ApeWisdom Reddit 热度榜与 StockTwits 散户情绪脉搏，"
            "亦可由宿主 Agent 通过 WebSearch 检索 `site:reddit.com/r/stocks OR site:reddit.com/r/investing TICKER` 补全帖子原文。"
        ),
        "items": [],
    }


def fetch_apewisdom_reddit_buzz(sym: str, max_pages: int = 3) -> dict[str, Any]:
    """Fetch Reddit retail buzz rank, mentions & upvotes via ApeWisdom public free API."""
    errors: list[str] = []
    total_tracked = None
    top5: list[dict[str, Any]] = []

    for page in range(1, max_pages + 1):
        url = f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}"
        ok, status, body = http_get_text(
            url, user_agent=CHROME_UA, timeout=10, accept="application/json", prefer_curl=True
        )
        if not ok:
            errors.append(f"page {page}: {body}")
            break
        try:
            payload = json.loads(body)
        except Exception as exc:
            errors.append(f"page {page}: JSON parse error ({exc})")
            break

        total_tracked = payload.get("count")
        results = payload.get("results") or []
        if page == 1:
            top5 = [
                {
                    "rank": r.get("rank"),
                    "ticker": r.get("ticker"),
                    "mentions": r.get("mentions"),
                    "upvotes": r.get("upvotes"),
                }
                for r in results[:5]
            ]
        for r in results:
            if str(r.get("ticker") or "").upper() == sym:
                mentions = int(r.get("mentions") or 0)
                mentions_24h = int(r.get("mentions_24h_ago") or 0)
                delta_pct = (
                    round((mentions - mentions_24h) / mentions_24h * 100.0, 1)
                    if mentions_24h > 0
                    else None
                )
                return {
                    "ok": True,
                    "found": True,
                    "source": "ApeWisdom (Reddit r/wallstreetbets, r/stocks, r/investing, r/options)",
                    "total_tracked": total_tracked,
                    "rank": r.get("rank"),
                    "rank_24h_ago": r.get("rank_24h_ago"),
                    "mentions_24h": mentions,
                    "mentions_prev_24h": mentions_24h,
                    "mentions_delta_pct": delta_pct,
                    "upvotes_24h": r.get("upvotes"),
                    "market_top5": top5,
                }

    if errors and not top5:
        return {"ok": False, "found": False, "errors": errors}
    return {
        "ok": True,
        "found": False,
        "source": "ApeWisdom (Reddit 全站美股热度前 300)",
        "total_tracked": total_tracked,
        "note": f"${sym} 过去 24h 未进入 Reddit 全站美股讨论热度前 {max_pages * 100} 名（散户讨论偏冷清）。",
        "market_top5": top5,
    }


def fetch_stocktwits_pulse(sym: str, sample_limit: int = 5) -> dict[str, Any]:
    """Fetch public StockTwits stream Bullish/Bearish retail pulse (zero API key)."""
    url = f"https://api.stocktwits.com/api/2/streams/symbol/{urllib.parse.quote(sym)}.json"
    ok, status, body = http_get_text(
        url, user_agent=CHROME_UA, timeout=10, accept="application/json", prefer_curl=True
    )
    if not ok:
        return {"ok": False, "status": status, "error": body, "url": url}

    try:
        payload = json.loads(body)
    except Exception as exc:
        return {"ok": False, "status": status, "error": f"JSON parse error: {exc}", "url": url}

    sym_info = payload.get("symbol") or {}
    msgs = payload.get("messages") or []
    bull = 0
    bear = 0
    untagged = 0
    samples: list[dict[str, Any]] = []

    for m in msgs:
        sent = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        if sent == "Bullish":
            bull += 1
        elif sent == "Bearish":
            bear += 1
        else:
            untagged += 1

        raw_txt = htmllib.unescape(m.get("body") or "").replace("\n", " ").strip()
        raw_txt = re.sub(r"\s+", " ", raw_txt)
        if len(raw_txt) >= 20 and len(samples) < sample_limit:
            pub_str, _ = parse_rfc_date(m.get("created_at"))
            samples.append(
                {
                    "sentiment": sent or "Neutral",
                    "published_utc": pub_str,
                    "text": raw_txt[:160] + ("..." if len(raw_txt) > 160 else ""),
                }
            )

    tagged = bull + bear
    bull_pct = round(bull / tagged * 100.0, 1) if tagged > 0 else None
    return {
        "ok": True,
        "source": "StockTwits Public Symbol Stream",
        "url": f"https://stocktwits.com/symbol/{sym}",
        "watchlist_count": sym_info.get("watchlist_count"),
        "sample_size": len(msgs),
        "bullish": bull,
        "bearish": bear,
        "untagged": untagged,
        "bullish_ratio_pct": bull_pct,
        "samples": samples,
    }


def resolve_company_name(sym: str) -> str:
    """Best-effort auto-resolution of English company name via Yahoo Search when --company is omitted."""
    url = "https://query2.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": sym, "newsCount": 0, "quotesCount": 3}
    )
    ok, _, body = http_get_text(url, user_agent=CHROME_UA, timeout=8, accept="application/json")
    if not ok:
        return ""
    try:
        quotes = json.loads(body).get("quotes") or []
        for q in quotes:
            if str(q.get("symbol") or "").upper() == sym:
                name = str(q.get("shortname") or q.get("longname") or "").strip()
                # Strip legal suffixes for cleaner search queries
                name = re.sub(r",?\s*\b(Inc\.?|Corp\.?|Corporation|Ltd\.?|PLC|Holdings?|Group)\b\.?$", "", name, flags=re.IGNORECASE).strip()
                return name
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Main Orchestrator & Markdown Renderer
# ---------------------------------------------------------------------------

def collect_news_sentiment(
    ticker: str,
    company: str = "",
    cn_name: str = "",
    days: int = 30,
    limit: int = 8,
    subreddits: list[str] | None = None,
) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    comp = company.strip() or resolve_company_name(sym)
    cn = cn_name.strip()
    subs = subreddits or ["stocks", "investing", "wallstreetbets", "SecurityAnalysis"]

    en_entity = f'({sym} OR "{comp}")' if (comp and comp.upper() != sym) else sym
    q_en_general = f"{en_entity} stock when:{days}d"
    q_en_bear = f"{en_entity} {BEAR_QUERY_CLAUSE} when:{days}d"

    with ThreadPoolExecutor(max_workers=6) as pool:
        fut_en = pool.submit(
            fetch_google_news_rss, q_en_general, "en-US", "US", "US:en", limit, False
        )
        fut_bear = pool.submit(
            fetch_google_news_rss, q_en_bear, "en-US", "US", "US:en", limit, True
        )
        fut_zh = pool.submit(fetch_chinese_news, sym, comp, cn, days, limit)
        fut_yh = pool.submit(fetch_yahoo_news, sym, limit)
        fut_rd = pool.submit(fetch_reddit_direct, sym, comp, subs, days, limit)
        fut_ape = pool.submit(fetch_apewisdom_reddit_buzz, sym, 3)
        fut_st = pool.submit(fetch_stocktwits_pulse, sym, min(limit, 6))

        en_general = fut_en.result()
        en_bear = fut_bear.result()
        zh_news = fut_zh.result()
        yahoo_news = fut_yh.result()
        reddit_direct = fut_rd.result()
        apewisdom = fut_ape.result()
        stocktwits = fut_st.result()

    out: dict[str, Any] = {
        "ticker": sym,
        "company": comp,
        "days": days,
        "limit": limit,
        "sampled_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "channels": {
            "google_news_en": en_general,
            "google_news_en_bear": en_bear,
            "google_news_zh": zh_news,
            "yahoo_finance_news": yahoo_news,
            "reddit_direct": reddit_direct,
            "reddit_apewisdom": apewisdom,
            "stocktwits_pulse": stocktwits,
        },
        "limitations": [
            "Google News RSS 链接为 Google News 跳转 URL，代表媒体标题与发布时间索引，深入核查具体财务数字请点开原文并与 SEC 公告比对。",
            "Reddit 公开免登录 JSON/RSS 在部分云主机或代理 IP 下会返回 HTTP 403/429，脚本已自动保留 ApeWisdom（Reddit 全站美股热度统计）与 StockTwits 公开散户情绪作为零配置替代；如需帖子原文，可由宿主 Agent 通过 WebSearch 检索 `site:reddit.com`。",
            "本脚本仅采集公开媒体与社区温度样本，用于第 3 层「多空叙事与背离过滤」，严禁替代一手 SEC 财报事实。",
        ],
    }
    # 未提供中文名时不输出空串字段（静默空值会被下游误认为已填充）
    if cn:
        out["cn_name"] = cn
    return out


def render_markdown(bundle: dict[str, Any]) -> str:
    sym = bundle["ticker"]
    comp = bundle.get("company") or sym
    cn = bundle.get("cn_name") or "-"
    ch = bundle["channels"]

    lines: list[str] = []
    lines.append(f"# {sym} ({comp}) 中英双语新闻与海外社区舆论聚合")
    lines.append(
        f"- **采样时间 (UTC)**：`{bundle['sampled_at_utc']}` | "
        f"**回看窗口**：近 `{bundle['days']}` 天 | **中文名关键词**：`{cn}`"
    )

    # Summary Status Line
    statuses = [
        f"Google EN:{'OK(' + str(len(ch['google_news_en'].get('items') or [])) + ')' if ch['google_news_en'].get('ok') else 'ERR'}",
        f"Google Bear:{'OK(' + str(len(ch['google_news_en_bear'].get('items') or [])) + ')' if ch['google_news_en_bear'].get('ok') else 'ERR'}",
        f"Google ZH:{'OK(' + str(len(ch['google_news_zh'].get('items') or [])) + ')' if ch['google_news_zh'].get('ok') else 'ERR'}",
        f"Yahoo News:{'OK(' + str(len(ch['yahoo_finance_news'].get('items') or [])) + ')' if ch['yahoo_finance_news'].get('ok') else 'ERR'}",
        f"Reddit Direct:{'OK(' + str(len(ch['reddit_direct'].get('items') or [])) + ')' if ch['reddit_direct'].get('ok') else 'DEGRADED'}",
        f"ApeWisdom:{'OK' if ch['reddit_apewisdom'].get('ok') else 'ERR'}",
        f"StockTwits:{'OK' if ch['stocktwits_pulse'].get('ok') else 'ERR'}",
    ]
    lines.append(f"- **各子源状态**：{' | '.join(statuses)}")

    # 1. Google News EN General
    gn_en = ch["google_news_en"]
    lines.append("\n## 1. 英文主流财经新闻（Google News RSS · EN）")
    if gn_en.get("ok") and gn_en.get("items"):
        lines.append(f"- 检索词：`{gn_en['query']}`（共抓取 {gn_en.get('total_fetched', 0)} 条，展示最新 {len(gn_en['items'])} 条）")
        for it in gn_en["items"]:
            lines.append(f"- `{it['published_utc']}` **{it['publisher']}** — [{it['title']}]({it['url']})")
    else:
        lines.append(f"- ⚠️ 抓取失败或无结果：`{gn_en.get('error', 'empty')}`")

    # 2. Google News EN Bear / Risk Audit
    gn_bear = ch["google_news_en_bear"]
    lines.append("\n## 2. 英文反方 / 空头 / 风险排雷专项（Google News RSS · Bear & Risk）")
    if gn_bear.get("ok") and gn_bear.get("items"):
        lines.append(f"- 检索词：`{gn_bear['query']}`（共抓取 {gn_bear.get('total_fetched', 0)} 条，展示最新 {len(gn_bear['items'])} 条）")
        for it in gn_bear["items"]:
            tags = f" `[{', '.join(it['risk_tags'])}]`" if it.get("risk_tags") else ""
            lines.append(f"- `{it['published_utc']}` **{it['publisher']}**{tags} — [{it['title']}]({it['url']})")
    else:
        lines.append(f"- ⚠️ 抓取失败或无结果：`{gn_bear.get('error', 'empty')}`")

    # 3. Google News ZH
    gn_zh = ch["google_news_zh"]
    lines.append("\n## 3. 中文财经媒体与舆论（Google News RSS · ZH-CN / ZH-TW）")
    if gn_zh.get("ok") and gn_zh.get("items"):
        lines.append(
            f"- 检索词：`{gn_zh['query']}` | 来源：`{', '.join(gn_zh.get('sources_used') or [])}`"
            f"（共抓取 {gn_zh.get('total_fetched', 0)} 条，展示最新 {len(gn_zh['items'])} 条）"
        )
        for it in gn_zh["items"]:
            lines.append(f"- `{it['published_utc']}` **{it['publisher']}** — [{it['title']}]({it['url']})")
    else:
        lines.append(f"- ⚠️ 抓取失败或无结果：`{'; '.join(gn_zh.get('errors') or ['empty'])}`")

    # 4. Yahoo Finance News
    yh = ch["yahoo_finance_news"]
    lines.append("\n## 4. Yahoo Finance 个股资讯（Search JSON + Headline RSS）")
    if yh.get("ok") and yh.get("items"):
        lines.append(f"- 通道：`{', '.join(yh.get('sources_used') or [])}`（展示最新 {len(yh['items'])} 条）")
        for it in yh["items"]:
            lines.append(f"- `{it['published_utc']}` **{it['publisher']}** — [{it['title']}]({it['url']})")
    else:
        lines.append(f"- ⚠️ 抓取失败或无结果：`{'; '.join(yh.get('errors') or ['empty'])}`")

    # 5. Reddit Community Sentiment (ApeWisdom Buzz + Direct Posts)
    ape = ch["reddit_apewisdom"]
    rd = ch["reddit_direct"]
    lines.append("\n## 5. Reddit 海外投资社区舆论（热度榜 + 帖子检索）")
    lines.append("### 5.1 Reddit 全站讨论热度量化（ApeWisdom 聚合）")
    if ape.get("ok") and ape.get("found"):
        delta_s = f"{ape['mentions_delta_pct']:+.1f}%" if ape.get("mentions_delta_pct") is not None else "N/A"
        lines.append(
            f"- **全站排名**：`#{ape['rank']}`（24h 前 `#{ape.get('rank_24h_ago')}`） | "
            f"**24h 提及数**：`{ape['mentions_24h']}` 次（前 24h `{ape['mentions_prev_24h']}`，变动 `{delta_s}`） | "
            f"**24h 累计点赞**：`{ape['upvotes_24h']}`"
        )
        top5_s = " / ".join(f"#{x['rank']} {x['ticker']}({x['mentions']})" for x in (ape.get("market_top5") or []))
        if top5_s:
            lines.append(f"- **同期 Reddit 全站 Top 5 热门美股**：{top5_s}")
    elif ape.get("ok"):
        lines.append(f"- {ape.get('note', '未进入前 300 榜单')}")
    else:
        lines.append(f"- ⚠️ ApeWisdom 抓取失败：`{'; '.join(ape.get('errors') or [])}`")

    lines.append("\n### 5.2 Reddit 投资子版块热帖直连（r/stocks, r/investing, r/wallstreetbets, r/SecurityAnalysis）")
    if rd.get("ok") and rd.get("items"):
        lines.append(f"- 通道：`{rd['source']}` | 检索词：`{rd['query']}`")
        for p in rd["items"]:
            meta_s = (
                f"👍 {p['score']} · 💬 {p['num_comments']}"
                if p.get("score") is not None
                else "RSS"
            )
            lines.append(f"- `{p['published_utc']}` `{p['subreddit']}` ({meta_s}) — [{p['title']}]({p['url']})")
    else:
        err_str = "; ".join(rd.get("errors") or ["无结果"])
        lines.append(f"- ⚠️ 直连受限（已降级）：`{err_str}`")
        if rd.get("note"):
            lines.append(f"- 💡 降级说明：{rd['note']}")

    # 6. StockTwits Retail Pulse
    st = ch["stocktwits_pulse"]
    lines.append("\n## 6. StockTwits 海外散户实时多空脉搏")
    if st.get("ok"):
        ratio_s = f"{st['bullish_ratio_pct']:.1f}% 看多" if st.get("bullish_ratio_pct") is not None else "暂无显式多空标注"
        wl_s = f"{st['watchlist_count']:,}" if isinstance(st.get("watchlist_count"), int) else "N/A"
        lines.append(
            f"- **关注人数 (Watchlist)**：`{wl_s}` | **近 {st['sample_size']} 条样本标注**："
            f"Bullish `{st['bullish']}` vs Bearish `{st['bearish']}`（未标注 `{st['untagged']}`，显式多空比：**{ratio_s}**） | "
            f"[主页直达]({st['url']})"
        )
        for sp in st.get("samples") or []:
            lines.append(f"- `{sp['published_utc']}` `[{sp['sentiment']}]` {sp['text']}")
    else:
        lines.append(f"- ⚠️ StockTwits 暂不可用：`{st.get('error', 'unknown')}`")

    lines.append("\n## 7. 数据口径与使用边界")
    for note in bundle.get("limitations") or []:
        lines.append(f"- {note}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="免费中英双语新闻、英文反方排雷与海外社区（Reddit/StockTwits）舆论聚合脚本（只读免 Key）"
    )
    parser.add_argument("ticker", help="美股股票代码，例如 NVDA、SPCX、AAPL")
    parser.add_argument("--company", default="", help="英文公司名（可选，缺省时自动通过 Yahoo Search 补齐）")
    parser.add_argument("--cn-name", default="", help="中文公司名（可选，用于增强中文财经新闻检索，如 英伟达）")
    parser.add_argument("--days", type=int, default=30, help="新闻与社区回看天数（默认 30）")
    parser.add_argument("--limit", type=int, default=8, help="每个频道最多展示条数（默认 8）")
    parser.add_argument(
        "--subreddits",
        default="stocks,investing,wallstreetbets,SecurityAnalysis",
        help="Reddit 检索子版块清单（逗号分隔）",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="以结构化 JSON 格式输出")
    args = parser.parse_args()

    subs = [s.strip() for s in args.subreddits.split(",") if s.strip()]
    bundle = collect_news_sentiment(
        ticker=args.ticker,
        company=args.company,
        cn_name=args.cn_name,
        days=max(1, args.days),
        limit=max(1, args.limit),
        subreddits=subs,
    )
    if args.as_json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(bundle))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
