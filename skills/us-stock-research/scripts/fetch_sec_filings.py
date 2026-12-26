#!/usr/bin/env python3
"""
SEC EDGAR 官方财报与公告自动采集与结构化解析脚本（只读、免 API Key、零第三方依赖）

核心能力：
1. Ticker 自动解析 CIK（主源 SEC company_tickers.json 带 24h 本地临时缓存，备源 Backpack /profile，亦支持 --cik 直传）。
2. Form 4 XML 精准解析：
   - 自动剥离 XSLT 路径前缀直取原始 XML（避免抓取渲染 HTML）；
   - 准确提取报告人、职务、交易日期、transactionCode（严格区分 P 公开买入 / S 公开卖出 / G 慈善捐赠 /
     M 期权行权 / C 类别转换 / F 缴税预扣 / A 股权授予 / D 回售发行人）、股数、价格、成交额及是否勾选
     aff10b5One（Rule 10b5-1 预设交易计划）与关键注脚，杜绝将高管慈善捐赠误判为公开抛售。
3. 近期 Form 8-K 自动结构化摘要：
   - 列出近期 8-K 公告日期、Item 编号与中文映射、正文主题摘要及 sec.gov 原文直达链接。
4. 最新 10-Q / 10-K 原文抓取与 6 大投研附注线索提取：
   - 自动清理 HTML / XBRL 隐藏块并识别财务附注（Note）结构；
   - 按 6 大投研维度定位匹配附注并提取高信噪比段落：
     (1) 分部营收与业务拆解（Segment）
     (2) 大客户集中度（Customer / Concentration）
     (3) 商誉与并购（Goodwill / Acquisition）
     (4) 股权激励与稀释（Stock-based Compensation）
     (5) 债务、融资租赁与增发（Debt / Lease / ATM / Offering）
     (6) 诉讼、监管与重大承诺（Litigation / Investigation / Contingencies）

合规与风控说明：
- 严格遵守 SEC EDGAR 访问规范：携带合规 User-Agent（可通过环境变量 SEC_USER_AGENT 或 --user-agent 覆盖）、
  启用 gzip 压缩、内置全局限速（<= 5.5 req/s，远低于 SEC 10 req/s 上限）与 429/503 退避重试。
- 纯只读公开请求，各模块独立容错降级，绝不编造缺失值。

用法：
  python scripts/fetch_sec_filings.py SPCX
  python scripts/fetch_sec_filings.py NVDA --form4-limit 8 --8k-limit 6
  python scripts/fetch_sec_filings.py SPCX --filing 10-Q
  python scripts/fetch_sec_filings.py NVDA --json
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import datetime as dt
import html as htmllib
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
import xml.etree.ElementTree as ET
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_SEC_UA = os.environ.get(
    "SEC_USER_AGENT",
    "USStockResearchSkill/1.0 (contact@example.com)",
)
BACKPACK_UA = "USStockResearch/1.0 (+https://docs.backpack.exchange)"

FORM4_CODE_MAP: dict[str, tuple[str, str]] = {
    "P": ("公开买入", "Open-market purchase"),
    "S": ("公开卖出", "Open-market sale"),
    "G": ("慈善捐赠/赠与", "Bona fide gift (非公开抛售)"),
    "M": ("期权/衍生品行权", "Exercise/conversion of derivative"),
    "C": ("证券类别转换", "Conversion of derivative (如 B类转A类)"),
    "F": ("缴税预扣股", "Tax withholding (非主动减持)"),
    "A": ("股权授予/奖励", "Grant / award"),
    "D": ("回售发行人", "Disposition to issuer"),
    "J": ("其他变动", "Other acquisition/disposition"),
    "W": ("继承/遗嘱", "Acquisition/disposition by will or laws of descent"),
    "X": ("价内期权行权", "Exercise of in-the-money derivative"),
    "V": ("自愿提前申报", "Voluntary early report"),
    "I": ("自由裁量交易", "Discretionary transaction"),
}

ITEM_8K_MAP: dict[str, str] = {
    "1.01": "签署重大协议 (Material Definitive Agreement)",
    "1.02": "终止重大协议",
    "1.03": "破产或接管",
    "1.05": "重大网络安全事件",
    "2.01": "完成重大收购或资产处置",
    "2.02": "业绩与财务状况发布 (Earnings Release)",
    "2.03": "重大债务或表外融资义务 (Direct Financial Obligation)",
    "2.04": "触发债务加速到期事件",
    "2.05": "重组或退出成本",
    "2.06": "重大资产减值",
    "3.01": "退市或上市规则不合规通知",
    "3.02": "未注册股权证券发行/增发",
    "3.03": "股东权利重大变更",
    "4.01": "更换审计师",
    "4.02": "历史财报重述/不可依赖声明",
    "5.01": "控制权变更",
    "5.02": "董事/核心高管任免或薪酬变更",
    "5.03": "公司章程修订",
    "5.07": "股东大会投票结果",
    "7.01": "Regulation FD 重大信息披露",
    "8.01": "其他重大事件 (Other Events)",
    "9.01": "财务报表与附件 (Exhibits)",
}

# 6 大 10-Q / 10-K 投研附注扫描主题配置
TENQ_THEMES: list[dict[str, Any]] = [
    {
        "key": "segment",
        "title": "分部营收与业务拆解 (Segment)",
        "note_patterns": [r"\bsegment", r"\brevenue\b", r"\bdisaggregat"],
        "keywords": [
            r"\breportable segment",
            r"\bsegment[s]?\b",
            r"\boperating (?:income|loss)\b",
            r"\bdisaggregat",
            r"\bdata center\b",
            r"\blaunch\b",
            r"\bgeographic\b",
            r"\brevenue[s]?\s+(?:was|were|increased|decreased|by)\b",
        ],
        "require_context": False,
    },
    {
        "key": "customer_concentration",
        "title": "大客户集中度 (Customer / Concentration)",
        "note_patterns": [r"\bsegment", r"\brevenue\b", r"\bconcentration", r"\bsignificant accounting"],
        "keywords": [
            r"\bconcentration\b",
            r"\b10%",
            r"\bten percent\b",
            r"\bcustomer\s+[a-z]\b",
            r"\bsingle customer\b",
            r"\blargest customer\b",
            r"\bsignificant customer\b",
            r"\bdirect.*customer",
            r"\bindirect.*customer",
            r"\btop\s+(?:three|five|ten|\d+)\b.*customer",
            r"\brepresented\b.*\b(?:revenue|accounts receivable)\b",
            r"\baccounted for\b.*\b(?:revenue|accounts receivable)\b",
            r"\baccounts receivable\b",
        ],
        "must_match": r"(?:customer|concentration).*(?:%|percent|concentration|represented|accounted for|exceeded|single|largest|significant|top\s+(?:three|five|ten|\d+)|customer\s+[a-z])|(?:%|percent|concentration|represented|accounted for|top\s+(?:three|five|ten|\d+)).*(?:customer|concentration)",
        "require_context": True,
    },
    {
        "key": "goodwill_acquisition",
        "title": "商誉与并购 (Goodwill / Acquisition)",
        "note_patterns": [r"\bgoodwill", r"\bintangible", r"\bacquisition", r"\bbusiness combination", r"\bpending"],
        "keywords": [
            r"\bgoodwill\b",
            r"\bpurchase consideration\b",
            r"\bpurchase price\b",
            r"\bclosing date\b",
            r"\bacquisition\b",
            r"\bbusiness combination\b",
            r"\bmerger agreement\b",
            r"\bacquired\b",
            r"\bimpairment\b",
        ],
        "must_match": r"(?:goodwill|purchase consideration|purchase price|business combination|merger agreement|acquisition|acquired)",
        "require_context": False,
    },
    {
        "key": "stock_based_compensation",
        "title": "股权激励与稀释 (Stock-based Compensation)",
        "note_patterns": [r"share-based", r"stock-based", r"\bcompensation\b", r"\bacquisition"],
        "keywords": [
            r"stock-based compensation",
            r"share-based compensation",
            r"unrecognized compensation",
            r"post-acquisition",
            r"restricted stock",
            r"\brsu[s]?\b",
            r"equity award",
            r"compensation expense",
        ],
        "must_match": r"(?:stock-based|share-based|unrecognized compensation|compensation expense)",
        "require_context": False,
    },
    {
        "key": "debt_lease_offering",
        "title": "债务、融资租赁与增发/回购 (Debt / Lease / ATM / Offering)",
        "note_patterns": [r"\bdebt\b", r"\blease", r"\bequity\b", r"\bcredit\b", r"\bborrowing"],
        "keywords": [
            r"\bfinance lease",
            r"\boperating lease",
            r"\bcredit facilit",
            r"\bsenior note",
            r"\bterm loan\b",
            r"\bcommercial paper\b",
            r"\binterest rate\b",
            r"\bmaturit",
            r"\bat-the-market\b",
            r"\bpublic offering\b",
            r"\binitial public offering\b",
            r"\bshare repurchase\b",
            r"\bprincipal amount\b",
            r"\bconvertible\b",
        ],
        "must_match": r"(?:debt|lease|credit facilit|senior note|term loan|offering|repurchase|principal amount|borrow)",
        "require_context": False,
    },
    {
        "key": "litigation_regulatory",
        "title": "诉讼、监管与重大承诺 (Litigation / Investigation / Contingencies)",
        "note_patterns": [r"\bcommitment", r"\bcontingenc", r"\blegal\b", r"\blitigation"],
        "keywords": [
            r"\blitigation\b",
            r"\blawsuit",
            r"\binvestigation",
            r"\bsubpoena",
            r"\bregulatory\b",
            r"\bantitrust\b",
            r"\bexport control",
            r"\blegal proceeding",
            r"\bsettlement\b",
            r"\bpurchase commitment",
            r"\bunconditional purchase",
            r"\bcontingenc",
        ],
        "must_match": r"(?:litigation|lawsuit|investigation|subpoena|regulatory|antitrust|export control|legal proceeding|settlement|purchase commitment)",
        "require_context": False,
    },
]


def load_ticker_keyword_overrides(ticker: str) -> dict[str, dict[str, Any]]:
    """读取 per-ticker 关键词覆盖配置（assets/ticker_keywords.json）。

    返回 {theme_key: {"keywords": [...], "note_patterns": [...]}}；文件缺失或
    ticker 无配置时返回空 dict。特定公司/产品名（如 starlink、cursor）应放
    在此配置文件而非 TENQ_THEMES 默认主题中，保持默认主题对任意标的通用。
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "ticker_keywords.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    entry = data.get(ticker.strip().upper())
    return entry if isinstance(entry, dict) else {}


def themes_for_ticker(ticker: str) -> list[dict[str, Any]]:
    """合并默认主题与 per-ticker 关键词覆盖，返回该标的实际使用的主题配置。"""
    overrides = load_ticker_keyword_overrides(ticker)
    merged: list[dict[str, Any]] = []
    for cfg in TENQ_THEMES:
        cfg = dict(cfg)
        ov = overrides.get(cfg["key"]) or {}
        if ov.get("keywords"):
            cfg["keywords"] = list(cfg["keywords"]) + [str(k) for k in ov["keywords"]]
        if ov.get("note_patterns"):
            cfg["note_patterns"] = list(cfg["note_patterns"]) + [str(p) for p in ov["note_patterns"]]
        merged.append(cfg)
    return merged

BOILERPLATE_RE = re.compile(
    r"(?:^table of contents$|"
    r"tested for impairment annually|"
    r"adopted ASU|"
    r"recently issued accounting|"
    r"accounting standards update|"
    r"see note \d+.*for additional information$|"
    r"forward-looking statements|"
    r"private securities litigation reform act)",
    re.I,
)


class SecClient:
    """带合规 User-Agent、限速与退避重试的 SEC EDGAR HTTP 客户端。"""

    def __init__(self, user_agent: str = DEFAULT_SEC_UA, min_interval: float = 0.18) -> None:
        self.user_agent = user_agent
        self.min_interval = min_interval
        self._last_ts = 0.0
        self._curl = shutil.which("curl")
        self.request_count = 0

    def _sleep_if_needed(self) -> None:
        elapsed = time.monotonic() - self._last_ts
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_ts = time.monotonic()

    def get_bytes(self, url: str, timeout: int = 30, retries: int = 2) -> tuple[bool, int | None, bytes, str]:
        last_err = "unknown error"
        last_status: int | None = None

        for attempt in range(retries + 1):
            self._sleep_if_needed()
            self.request_count += 1

            if self._curl:
                cmd = [
                    self._curl,
                    "-sS",
                    "-L",
                    "--compressed",
                    "--max-time",
                    str(timeout),
                    "-H",
                    f"User-Agent: {self.user_agent}",
                    "-H",
                    "Accept: application/json, application/xml, text/html, */*",
                    "-w",
                    "\n__HTTP_CODE__%{http_code}",
                    url,
                ]
                try:
                    proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 8)
                    if proc.returncode != 0:
                        last_err = proc.stderr.decode("utf-8", errors="replace").strip() or f"curl exit {proc.returncode}"
                        last_status = None
                    else:
                        marker = b"\n__HTTP_CODE__"
                        idx = proc.stdout.rfind(marker)
                        if idx == -1:
                            last_err = "unexpected curl output"
                            last_status = None
                        else:
                            body_bytes = proc.stdout[:idx]
                            code_str = proc.stdout[idx + len(marker):].decode("ascii", errors="ignore").strip()
                            last_status = int(code_str) if code_str.isdigit() else None
                            if last_status and 200 <= last_status < 300:
                                return True, last_status, body_bytes, ""
                            last_err = f"HTTP {last_status}"
                except Exception as exc:
                    last_err = str(exc)
                    last_status = None
            else:
                req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": self.user_agent,
                        "Accept": "application/json, application/xml, text/html, */*",
                    },
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        status = getattr(resp, "status", 200)
                        return True, status, resp.read(), ""
                except urllib.error.HTTPError as exc:
                    last_status = exc.code
                    last_err = f"HTTP {exc.code}"
                except Exception as exc:
                    last_status = None
                    last_err = str(exc)

            if last_status in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            break

        return False, last_status, b"", last_err

    def get_text(self, url: str, timeout: int = 30) -> tuple[bool, int | None, str, str]:
        ok, status, data, err = self.get_bytes(url, timeout=timeout)
        if not ok:
            return False, status, "", err
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        return True, status, text, ""

    def get_json(self, url: str, timeout: int = 25) -> tuple[bool, int | None, Any, str]:
        ok, status, text, err = self.get_text(url, timeout=timeout)
        if not ok:
            return False, status, None, err
        try:
            return True, status, json.loads(text), ""
        except Exception as exc:
            return False, status, None, f"JSON decode error: {exc}"


def normalize_text(s: str) -> str:
    repl = {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
        "\u200b": "",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    return re.sub(r"[ \t]+", " ", s).strip()


def to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def fmt_shares(val: float | int | None) -> str:
    if val is None:
        return "N/A"
    if abs(val) >= 1e6:
        return f"{val / 1e6:.2f}M"
    return f"{int(round(val)):,}"


def fmt_usd(val: float | None) -> str:
    if val is None:
        return "N/A"
    abs_v = abs(val)
    sign = "-" if val < 0 else ""
    if abs_v >= 1e9:
        return f"{sign}${abs_v / 1e9:.2f}B"
    if abs_v >= 1e6:
        return f"{sign}${abs_v / 1e6:.2f}M"
    if abs_v >= 1e3:
        return f"{sign}${abs_v / 1e3:.1f}K"
    return f"{sign}${abs_v:,.2f}"


def resolve_cik(client: SecClient, ticker: str, explicit_cik: str | None = None) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    if explicit_cik:
        digits = re.sub(r"\D", "", explicit_cik)
        if digits:
            return {
                "ok": True,
                "cik10": digits.zfill(10),
                "cik_int": str(int(digits)),
                "title": "",
                "source": "CLI --cik",
            }

    # 1) SEC official company_tickers.json (with 24h local temp cache)
    cache_path = os.path.join(tempfile.gettempdir(), "sec_company_tickers_cache.json")
    tickers_data: dict[str, Any] | None = None
    source_label = "SEC company_tickers.json"
    try:
        if os.path.exists(cache_path):
            age = time.time() - os.path.getmtime(cache_path)
            if age < 86400:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                    if isinstance(cached, dict) and len(cached) >= 1000:
                        tickers_data = cached
                        source_label = "SEC company_tickers.json (24h cache)"
    except Exception:
        tickers_data = None

    if tickers_data is None:
        ok, _, data, _ = client.get_json("https://www.sec.gov/files/company_tickers.json", timeout=25)
        if ok and isinstance(data, dict):
            tickers_data = data
            if len(data) >= 1000:
                try:
                    tmp_path = f"{cache_path}.{os.getpid()}.tmp"
                    with open(tmp_path, "w", encoding="utf-8") as fh:
                        json.dump(data, fh)
                    os.replace(tmp_path, cache_path)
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
                    "cik_int": str(cik_num),
                    "title": item.get("title") or "",
                    "source": source_label,
                }

    # 2) Fallback: Backpack /wapi/v1/stocks/{TICKER}/profile
    try:
        bp_url = f"https://api.backpack.exchange/wapi/v1/stocks/{urllib.parse.quote(sym)}/profile"
        req = urllib.request.Request(bp_url, headers={"User-Agent": BACKPACK_UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            prof = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(prof, list) and prof:
                prof = prof[0]
            if isinstance(prof, dict) and prof.get("cik"):
                digits = re.sub(r"\D", "", str(prof["cik"]))
                if digits:
                    return {
                        "ok": True,
                        "cik10": digits.zfill(10),
                        "cik_int": str(int(digits)),
                        "title": prof.get("companyName") or "",
                        "source": "Backpack /profile fallback",
                    }
    except Exception:
        pass

    return {"ok": False, "error": f"Unable to resolve CIK for ticker {sym}"}


def build_edgar_url(cik_int: str, accession: str, document: str) -> str:
    acc_nodash = accession.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{document}"


def strip_xslt_prefix(primary_doc: str) -> str:
    # e.g. xslF345X06/tm2632362-2_4seq1.xml -> tm2632362-2_4seq1.xml
    if "/" in primary_doc:
        parts = primary_doc.split("/")
        if parts[0].lower().startswith("xsl"):
            return "/".join(parts[1:])
    return primary_doc


def parse_form4_xml(
    xml_text: str,
    filing_date: str,
    accession: str,
    web_url: str,
    raw_xml_url: str,
) -> dict[str, Any]:
    # 深度防御：拒绝含 DOCTYPE/ENTITY 的远程 XML，防实体膨胀（billion
    # laughs）攻击面。维持纯标准库约束，不引入 defusedxml 依赖。
    if "<!DOCTYPE" in xml_text.upper() or "<!ENTITY" in xml_text.upper():
        return {
            "ok": False,
            "filing_date": filing_date,
            "accession": accession,
            "web_url": web_url,
            "raw_xml_url": raw_xml_url,
            "error": "XML rejected: DOCTYPE/ENTITY declarations not allowed",
        }
    root = ET.fromstring(xml_text)

    def ft(elem: ET.Element | None, path: str) -> str:
        if elem is None:
            return ""
        node = elem.find(path)
        return normalize_text(node.text or "") if node is not None else ""

    owners: list[dict[str, Any]] = []
    for ro in root.findall(".//reportingOwner"):
        name = ft(ro, "./reportingOwnerId/rptOwnerName")
        title = ft(ro, "./reportingOwnerRelationship/officerTitle")
        is_dir = ft(ro, "./reportingOwnerRelationship/isDirector").lower() in ("1", "true")
        is_off = ft(ro, "./reportingOwnerRelationship/isOfficer").lower() in ("1", "true")
        is_10 = ft(ro, "./reportingOwnerRelationship/isTenPercentOwner").lower() in ("1", "true")
        roles = []
        if title:
            roles.append(title)
        elif is_off:
            roles.append("Officer")
        if is_dir and "director" not in title.lower():
            roles.append("Director")
        if is_10:
            roles.append("10% Owner")
        owners.append(
            {
                "name": name or "Unknown",
                "title": title,
                "roles": ", ".join(roles) if roles else "Insider",
            }
        )

    aff_raw = ft(root, ".//aff10b5One").lower()
    if aff_raw in ("1", "true"):
        aff_10b5_1: bool | None = True
    elif aff_raw in ("0", "false"):
        aff_10b5_1 = False
    else:
        aff_10b5_1 = None

    footnotes: dict[str, str] = {}
    for fn in root.findall(".//footnotes/footnote"):
        fid = fn.attrib.get("id") or ""
        text = normalize_text("".join(fn.itertext()))
        if fid and text:
            footnotes[fid] = text

    # Also inspect footnotes for 10b5-1 adoption date or charitable gift notes
    plan_10b5_note = None
    gift_note = None
    neg_10b5_re = re.compile(r"\b(?:not|non)[\s-]+(?:effected\s+)?(?:pursuant\s+to\s+(?:a\s+)?)?(?:rule\s+)?10b5-1\b", re.I)
    for fid, ftxt in footnotes.items():
        low = ftxt.lower()
        if "10b5-1" in low and plan_10b5_note is None:
            plan_10b5_note = ftxt
            if aff_10b5_1 is None and not neg_10b5_re.search(ftxt):
                aff_10b5_1 = True
        if ("charit" in low or "gift" in low or "donat" in low) and gift_note is None:
            gift_note = ftxt

    def parse_tx_node(node: ET.Element, is_derivative: bool) -> dict[str, Any]:
        sec_title = ft(node, "./securityTitle/value")
        tx_date = ft(node, "./transactionDate/value")
        code = ft(node, "./transactionCoding/transactionCode").upper()
        ad = ft(node, "./transactionAmounts/transactionAcquiredDisposedCode/value").upper()
        shares = to_float(ft(node, "./transactionAmounts/transactionShares/value"))
        price = to_float(ft(node, "./transactionAmounts/transactionPricePerShare/value"))
        if is_derivative and price is None:
            price = to_float(ft(node, "./conversionOrExercisePrice/value"))
        post_shares = to_float(ft(node, "./postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
        ownership = ft(node, "./ownershipNature/directOrIndirectOwnership/value").upper()
        fn_ids = [el.attrib.get("id", "") for el in node.findall(".//footnoteId") if el.attrib.get("id")]
        code_cn, code_en = FORM4_CODE_MAP.get(code, (f"代码 {code}", "Other"))
        val_est = (shares * price) if (shares is not None and price is not None and price > 0) else None
        # security_title 归一化：申报人书写不一（实测 Kress 用 "Common"、
        # Teter 用 "Common Stock"），按原文过滤会静默丢行，统一为完整名。
        title_norm = (sec_title or "").strip()
        if title_norm.lower() in ("common", "common stock", "common shares"):
            title_norm = "Common Stock"
        return {
            "is_derivative": is_derivative,
            "security_title": title_norm,
            "transaction_date": tx_date,
            "code": code,
            "code_cn": code_cn,
            "code_en": code_en,
            "acquired_disposed": ad,
            "shares": shares,
            "price": price,
            "value_usd": round(val_est, 2) if val_est is not None else None,
            "shares_after": post_shares,
            "ownership": ownership,
            "footnote_ids": fn_ids,
        }

    non_derivs = [parse_tx_node(n, False) for n in root.findall(".//nonDerivativeTransaction")]
    derivs = [parse_tx_node(n, True) for n in root.findall(".//derivativeTransaction")]

    # Summarize non-derivative transactions by code (preserving A/D direction breakdown)
    by_code: dict[str, dict[str, Any]] = {}
    for tx in non_derivs:
        c = tx["code"] or "?"
        bucket = by_code.setdefault(
            c,
            {
                "code": c,
                "code_cn": tx["code_cn"],
                "tx_count": 0,
                "total_shares": 0.0,
                "acquired_shares": 0.0,
                "disposed_shares": 0.0,
                "directions": set(),
                "total_value_usd": 0.0,
                "priced_shares": 0.0,
                "min_price": None,
                "max_price": None,
                "dates": set(),
            },
        )
        bucket["tx_count"] += 1
        ad = tx.get("acquired_disposed") or ""
        if ad:
            bucket["directions"].add(ad)
        if tx["shares"] is not None:
            bucket["total_shares"] += tx["shares"]
            if ad == "A":
                bucket["acquired_shares"] += tx["shares"]
            elif ad == "D":
                bucket["disposed_shares"] += tx["shares"]
        if tx["price"] is not None and tx["price"] > 0:
            if bucket["min_price"] is None or tx["price"] < bucket["min_price"]:
                bucket["min_price"] = tx["price"]
            if bucket["max_price"] is None or tx["price"] > bucket["max_price"]:
                bucket["max_price"] = tx["price"]
            if tx["shares"] is not None:
                bucket["total_value_usd"] += tx["shares"] * tx["price"]
                bucket["priced_shares"] += tx["shares"]
        if tx["transaction_date"]:
            bucket["dates"].add(tx["transaction_date"])

    code_summary: list[dict[str, Any]] = []
    for c, b in by_code.items():
        wavg = (b["total_value_usd"] / b["priced_shares"]) if b["priced_shares"] > 0 else None
        code_summary.append(
            {
                "code": c,
                "code_cn": b["code_cn"],
                "tx_count": b["tx_count"],
                "total_shares": round(b["total_shares"], 4),
                "acquired_shares": round(b["acquired_shares"], 4),
                "disposed_shares": round(b["disposed_shares"], 4),
                "directions": sorted(b["directions"]),
                "weighted_avg_price": round(wavg, 4) if wavg is not None else None,
                "min_price": b["min_price"],
                "max_price": b["max_price"],
                "total_value_usd": round(b["total_value_usd"], 2) if b["total_value_usd"] > 0 else None,
                "dates": sorted(b["dates"]),
            }
        )

    # Determine high-level signal tag
    codes_present = {x["code"] for x in code_summary}
    if not codes_present and derivs:
        codes_present = {x["code"] for x in derivs}
    tags: list[str] = []
    if "P" in codes_present:
        tags.append("🟢公开买入(P)")
    if "S" in codes_present:
        tags.append("🟡计划减持(S·10b5-1)" if aff_10b5_1 else "🔴公开卖出(S)")
    if "G" in codes_present:
        tags.append("⚪慈善捐赠(G·非抛售)")
    if "F" in codes_present:
        tags.append("⚪缴税预扣(F)")
    if "M" in codes_present or "C" in codes_present:
        mc = "/".join(sorted(c for c in ("M", "C") if c in codes_present))
        tags.append(f"⚪行权转换({mc})")
    if "A" in codes_present:
        tags.append("⚪股权授予(A)")
    if not tags:
        other = "/".join(sorted(codes_present)) or "无交易明细"
        tags.append(f"⚪其他({other})")

    # Pick most informative footnotes (max 2)
    key_footnotes = []
    if gift_note:
        key_footnotes.append(gift_note[:240])
    if plan_10b5_note and plan_10b5_note != gift_note:
        key_footnotes.append(plan_10b5_note[:240])
    if not key_footnotes and footnotes:
        for fid in sorted(footnotes.keys())[:2]:
            key_footnotes.append(footnotes[fid][:220])

    primary_owner = owners[0] if owners else {"name": "Unknown", "title": "", "roles": "Insider"}
    tx_dates = sorted({tx["transaction_date"] for tx in non_derivs + derivs if tx["transaction_date"]})

    return {
        "ok": True,
        "filing_date": filing_date,
        "transaction_dates": tx_dates,
        "accession": accession,
        "owner_name": primary_owner["name"],
        "owner_roles": primary_owner["roles"],
        "owners": owners,
        "aff_10b5_1": aff_10b5_1,
        "signal_tag": " + ".join(tags),
        "code_summary": code_summary,
        "non_derivative_transactions": non_derivs,
        "derivative_transactions": derivs,
        "key_footnotes": key_footnotes,
        "web_url": web_url,
        "raw_xml_url": raw_xml_url,
    }


def clean_sec_html_to_lines(raw_html: str) -> list[str]:
    """清理 SEC HTML / iXBRL 隐藏块，还原可读行列表。"""
    s = re.sub(
        r"<(script|style|ix:header|ix:hidden|head)\b[^>]*>.*?</\1>",
        " ",
        raw_html,
        flags=re.S | re.I,
    )
    # 表格单元格之间插入分隔符避免数字粘连
    s = re.sub(r"</t[dh]\s*>", " | ", s, flags=re.I)
    s = re.sub(r"</?(?:p|div|tr|li|h[1-6]|br|table|section|article|hr)\b[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmllib.unescape(s)
    lines: list[str] = []
    for raw_ln in s.splitlines():
        ln = normalize_text(raw_ln)
        # 修复 iXBRL 内联标签导致的 "$ 80.0" / "27.7 %" / " , " 多余空格
        ln = re.sub(r"\$\s+(\d)", r"$\1", ln)
        ln = re.sub(r"(\d)\s+%", r"\1%", ln)
        ln = re.sub(r"\s+([,.;:])", r"\1", ln)
        # 清理多余的表格竖线
        ln = re.sub(r"(?:\s*\|\s*)+", " | ", ln).strip(" |")
        if ln:
            lines.append(ln)
    return lines


def extract_8k_summary(raw_html: str) -> str:
    lines = clean_sec_html_to_lines(raw_html)
    if not lines:
        return "（正文为空）"

    # 找到第一个正文 Item X.XX 行
    start_idx = None
    for i, ln in enumerate(lines):
        if re.match(r"^Item\s+\d+\.\d+\b", ln, re.I):
            start_idx = i
            break
    if start_idx is None:
        return " ".join(lines[:4])[:400]

    body_lines: list[str] = []
    item_header_only_re = re.compile(
        r"^Item\s+\d+\.\d+\.?\s+[A-Z][A-Za-z0-9,;\-\s()'/]{2,150}\.?$"
    )
    for ln in lines[start_idx:]:
        low = ln.lower()
        if re.match(r"^signatures?$", low) or low.startswith("forward-looking statements"):
            break
        if re.match(r"^item\s+9\.01\b", low) and body_lines:
            break
        # 跳过纯页码或极短噪音
        if re.match(r"^\d{1,3}$", ln):
            continue
        # 跳过仅含标准 SEC Item 标题的冗长标题行（标题已在 Markdown 小节头展示）
        if item_header_only_re.match(ln) and len(ln) < 165:
            continue
        body_lines.append(ln)
        if sum(len(x) for x in body_lines) >= 920:
            break

    if not body_lines:
        body_lines = lines[start_idx : start_idx + 3]

    summary = " ".join(body_lines)
    if len(summary) > 860:
        # 优先在 720..880 之间按句末或词边界截断，避免拦腰截断金额数字
        period_pos = summary.find(". ", 700, min(len(summary), 890))
        if period_pos != -1:
            summary = summary[: period_pos + 1]
        else:
            cut = summary.rfind(" ", 0, 857)
            summary = (summary[:cut] if cut > 600 else summary[:857]).rstrip() + "..."
    return summary


def segment_10q_notes(lines: list[str]) -> list[dict[str, Any]]:
    """识别 10-Q / 10-K 中的财务报表附注（Note N - Title）起止行区间。"""
    note_re = re.compile(r"^Note\s+(\d{1,2})\s*[-.:—–]\s*(.+)$", re.I)
    candidates: list[tuple[int, int, str]] = []
    for i, ln in enumerate(lines):
        if len(ln) > 160:
            continue
        m = note_re.match(ln)
        if m:
            num = int(m.group(1))
            title = m.group(2).strip(" -.:|")
            # 跳过纯目录页码行（末尾带页码且非常短或紧邻目录）
            candidates.append((i, num, f"Note {num} - {title}"))

    if not candidates:
        return []

    # 找最后一个 Note 1 作为实际附注正文起点（排除前面的目录 TOC）
    note1_indices = [idx for idx, (_, num, _) in enumerate(candidates) if num == 1]
    start_cand = note1_indices[-1] if note1_indices else 0
    real_notes = candidates[start_cand:]

    # 去重同一 Note 编号（取首次在正文出现的标题）
    seen_nums: set[int] = set()
    ordered: list[tuple[int, int, str]] = []
    for line_idx, num, title in real_notes:
        if num in seen_nums:
            continue
        seen_nums.add(num)
        ordered.append((line_idx, num, title))

    sections: list[dict[str, Any]] = []
    for pos, (line_idx, num, title) in enumerate(ordered):
        end_idx = ordered[pos + 1][0] if pos + 1 < len(ordered) else min(len(lines), line_idx + 220)
        # 如果最后一个 Note 后紧跟 Item 2 MD&A，截断到 Item 2
        if pos + 1 == len(ordered):
            for j in range(line_idx + 1, end_idx):
                if re.match(r"^Item\s+2\.\s+Management", lines[j], re.I) or re.match(
                    r"^Item\s+7\.\s+Management", lines[j], re.I
                ):
                    end_idx = j
                    break
        sections.append(
            {
                "note_number": num,
                "title": title,
                "start_line": line_idx,
                "end_line": end_idx,
            }
        )
    return sections


def is_substantive_paragraph(ln: str) -> bool:
    if len(ln) < 55:
        return False
    if BOILERPLATE_RE.search(ln):
        return False
    # 过滤纯表格数字行（过多竖线且缺少英文动词/词组）
    pipe_cnt = ln.count("|")
    alpha_words = re.findall(r"[A-Za-z]{3,}", ln)
    if pipe_cnt >= 4 and len(alpha_words) < 10:
        return False
    if len(alpha_words) < 7:
        return False
    return True


def score_paragraph(ln: str, kw_res: list[re.Pattern[str]], in_preferred_note: bool) -> float:
    hits = sum(1 for rx in kw_res if rx.search(ln))
    if hits == 0:
        return 0.0
    score = hits * 3.0
    if in_preferred_note:
        score += 6.5
    # 含金额（$）、百分比（%）、十亿/百万（billion/million）高加权
    if "$" in ln:
        score += 3.5
    if "%" in ln or "percent" in ln.lower():
        score += 2.5
    if re.search(r"\b(?:million|billion|thousand)\b", ln, re.I):
        score += 2.0
    # 含具体年份/月份加权
    if re.search(r"\b202[4-9]\b", ln):
        score += 1.5
    # 过短或像纯粹会计政策定义略降权
    if len(ln) > 120:
        score += 1.0
    if re.search(r"\b(?:ASC\s+\d+|GAAP|policy|estimates)\b", ln, re.I) and "$" not in ln and "%" not in ln:
        score -= 2.5
    return score


def extract_focused_excerpt(
    ln: str,
    must_re: re.Pattern[str] | None,
    kw_res: list[re.Pattern[str]],
    max_len: int = 440,
) -> str:
    """当长段落关键词出现在后半段时，自动以命中关键词为中心截取上下文窗口。"""
    if len(ln) <= max_len:
        return ln

    hit_pos: int | None = None
    if must_re:
        m = must_re.search(ln)
        if m:
            hit_pos = m.start()
    if hit_pos is None:
        positions = [m.start() for rx in kw_res if (m := rx.search(ln)) is not None]
        if positions:
            hit_pos = min(positions)

    if hit_pos is None or hit_pos < int(max_len * 0.65):
        return ln[: max_len - 3].rstrip() + "..."

    start = max(0, hit_pos - 120)
    # 对齐到词边界
    if start > 0:
        sp = ln.find(" ", start)
        if sp != -1 and sp < hit_pos:
            start = sp + 1
    end = min(len(ln), start + max_len - 6)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(ln) else ""
    return f"{prefix}{ln[start:end].rstrip()}{suffix}"


def extract_10q_insights(raw_html: str, ticker: str = "") -> dict[str, Any]:
    lines = clean_sec_html_to_lines(raw_html)
    notes = segment_10q_notes(lines)

    # 识别 Legal Proceedings（Part II Item 1）区间
    legal_range: tuple[int, int] | None = None
    for i, ln in enumerate(lines):
        if re.match(r"^Item\s+1\.\s+Legal\s+Proceedings", ln, re.I):
            end_j = min(len(lines), i + 80)
            for j in range(i + 1, end_j):
                if re.match(r"^Item\s+1A\.", lines[j], re.I):
                    end_j = j
                    break
            legal_range = (i, end_j)

    themes_out: list[dict[str, Any]] = []
    for cfg in themes_for_ticker(ticker):
        note_pats = [re.compile(p, re.I) for p in cfg["note_patterns"]]
        kw_res = [re.compile(k, re.I) for k in cfg["keywords"]]
        must_re = re.compile(cfg["must_match"], re.I) if cfg.get("must_match") else None

        matched_notes = [
            n for n in notes if any(p.search(n["title"]) for p in note_pats)
        ]
        pref_ranges = [(n["start_line"], n["end_line"], n["title"]) for n in matched_notes]
        if cfg["key"] == "litigation_regulatory" and legal_range:
            pref_ranges.append((legal_range[0], legal_range[1], "Part II Item 1 - Legal Proceedings"))

        def find_section_label(idx: int) -> tuple[bool, str]:
            for s, e, title in pref_ranges:
                if s <= idx < e:
                    return True, title
            for n in notes:
                if n["start_line"] <= idx < n["end_line"]:
                    return False, n["title"]
            return False, "MD&A / 正文"

        scored: list[tuple[float, int, str, str]] = []
        for idx, ln in enumerate(lines):
            if not is_substantive_paragraph(ln):
                continue
            if must_re and not must_re.search(ln):
                continue
            in_pref, sec_label = find_section_label(idx)
            sc = score_paragraph(ln, kw_res, in_pref)
            if sc >= 5.0:
                scored.append((sc, idx, sec_label, ln))

        scored.sort(key=lambda x: (-x[0], x[1]))

        snippets: list[dict[str, Any]] = []
        seen_norm: set[str] = set()
        for sc, idx, sec_label, ln in scored:
            norm_key = re.sub(r"\W+", "", ln[:110].lower())
            if norm_key in seen_norm:
                continue
            seen_norm.add(norm_key)
            clipped = extract_focused_excerpt(ln, must_re, kw_res, max_len=440)
            snippets.append(
                {
                    "section": sec_label,
                    "line": idx + 1,
                    "score": round(sc, 1),
                    "excerpt": clipped,
                }
            )
            if len(snippets) >= 3:
                break

        themes_out.append(
            {
                "key": cfg["key"],
                "title": cfg["title"],
                "matched_notes": [n["title"] for n in matched_notes],
                "snippet_count": len(snippets),
                "snippets": snippets,
            }
        )

    return {
        "total_clean_lines": len(lines),
        "notes_index": [n["title"] for n in notes],
        "themes": themes_out,
    }


def collect_sec_filings(
    ticker: str,
    explicit_cik: str | None = None,
    form4_limit: int = 8,
    eightk_limit: int = 8,
    filing_type: str = "auto",
    user_agent: str = DEFAULT_SEC_UA,
) -> dict[str, Any]:
    sym = ticker.strip().upper().replace(".US", "")
    fetched_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # UTC ISO，与其他脚本 sampled_at_utc 口径一致
    client = SecClient(user_agent=user_agent)

    cik_info = resolve_cik(client, sym, explicit_cik=explicit_cik)
    if not cik_info.get("ok"):
        return {
            "ticker": sym,
            "fetched_at": fetched_at,
            "ok": False,
            "error": cik_info.get("error"),
        }

    cik10 = cik_info["cik10"]
    cik_int = cik_info["cik_int"]
    sub_url = f"https://data.sec.gov/submissions/CIK{cik10}.json"
    ok_sub, status_sub, sub_data, err_sub = client.get_json(sub_url, timeout=25)
    if not ok_sub or not isinstance(sub_data, dict):
        return {
            "ticker": sym,
            "cik": cik10,
            "fetched_at": fetched_at,
            "ok": False,
            "error": f"Failed to fetch SEC submissions ({sub_url}): {err_sub}",
        }

    recent = (sub_data.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accessions = recent.get("accessionNumber") or []
    primary_docs = recent.get("primaryDocument") or []
    items_list = recent.get("items") or []

    n_rows = min(len(forms), len(filing_dates), len(accessions), len(primary_docs))

    # 1) 抓取并解析近期 Form 4 XML
    form4_records: list[dict[str, Any]] = []
    f4_indices = [i for i in range(n_rows) if forms[i] in ("4", "4/A")][:form4_limit]
    for i in f4_indices:
        acc = accessions[i]
        pdoc = primary_docs[i]
        raw_doc = strip_xslt_prefix(pdoc)
        web_url = build_edgar_url(cik_int, acc, pdoc)
        raw_xml_url = build_edgar_url(cik_int, acc, raw_doc)
        ok_x, st_x, xml_txt, err_x = client.get_text(raw_xml_url, timeout=20)
        if not ok_x:
            form4_records.append(
                {
                    "ok": False,
                    "filing_date": filing_dates[i],
                    "accession": acc,
                    "web_url": web_url,
                    "raw_xml_url": raw_xml_url,
                    "error": err_x,
                }
            )
            continue
        try:
            parsed_f4 = parse_form4_xml(
                xml_txt,
                filing_date=filing_dates[i],
                accession=acc,
                web_url=web_url,
                raw_xml_url=raw_xml_url,
            )
            form4_records.append(parsed_f4)
        except Exception as exc:
            form4_records.append(
                {
                    "ok": False,
                    "filing_date": filing_dates[i],
                    "accession": acc,
                    "web_url": web_url,
                    "raw_xml_url": raw_xml_url,
                    "error": f"XML parse error: {exc}",
                }
            )

    # 2) 抓取并摘要近期 8-K
    eightk_records: list[dict[str, Any]] = []
    k8_indices = [i for i in range(n_rows) if forms[i] in ("8-K", "8-K/A")][:eightk_limit]
    for i in k8_indices:
        acc = accessions[i]
        pdoc = primary_docs[i]
        web_url = build_edgar_url(cik_int, acc, pdoc)
        raw_items = items_list[i] if i < len(items_list) else []
        if isinstance(raw_items, str):
            item_codes = [x.strip() for x in raw_items.split(",") if x.strip()]
        elif isinstance(raw_items, list):
            item_codes = [str(x).strip() for x in raw_items if str(x).strip()]
        else:
            item_codes = []
        item_labels = [
            f"{code} ({ITEM_8K_MAP.get(code, '其他条款')})" for code in item_codes
        ]
        ok_8k, _, html_8k, err_8k = client.get_text(web_url, timeout=20)
        summary_8k = extract_8k_summary(html_8k) if ok_8k else f"拉取失败: {err_8k}"
        eightk_records.append(
            {
                "ok": ok_8k,
                "form": forms[i],
                "filing_date": filing_dates[i],
                "report_date": report_dates[i] if i < len(report_dates) else "",
                "accession": acc,
                "items": item_codes,
                "item_labels": item_labels,
                "summary": summary_8k,
                "url": web_url,
            }
        )

    # 3) 定位并解析最新 10-Q / 10-K
    target_forms = ("10-Q", "10-K") if filing_type == "auto" else (filing_type.upper(),)
    periodic_idx = next((i for i in range(n_rows) if forms[i] in target_forms), None)
    periodic_report: dict[str, Any] = {"ok": False, "error": f"No {'/'.join(target_forms)} found"}
    if periodic_idx is not None:
        acc = accessions[periodic_idx]
        pdoc = primary_docs[periodic_idx]
        p_url = build_edgar_url(cik_int, acc, pdoc)
        ok_p, _, html_p, err_p = client.get_text(p_url, timeout=45)
        if not ok_p:
            periodic_report = {
                "ok": False,
                "form": forms[periodic_idx],
                "filing_date": filing_dates[periodic_idx],
                "report_date": report_dates[periodic_idx] if periodic_idx < len(report_dates) else "",
                "accession": acc,
                "url": p_url,
                "error": err_p,
            }
        else:
            insights = extract_10q_insights(html_p, ticker=sym)
            periodic_report = {
                "ok": True,
                "form": forms[periodic_idx],
                "filing_date": filing_dates[periodic_idx],
                "report_date": report_dates[periodic_idx] if periodic_idx < len(report_dates) else "",
                "accession": acc,
                "url": p_url,
                "raw_size_bytes": len(html_p.encode("utf-8", errors="ignore")),
                **insights,
            }

    return {
        "ok": True,
        "ticker": sym,
        "company_name": sub_data.get("name") or cik_info.get("title") or sym,
        "cik": cik10,
        "cik_source": cik_info.get("source"),
        "sic": sub_data.get("sic"),
        "sic_description": sub_data.get("sicDescription"),
        "fetched_at": fetched_at,
        "sec_requests": client.request_count,
        "submissions_url": sub_url,
        "form4": form4_records,
        "eight_k": eightk_records,
        "periodic_filing": periodic_report,
        "limitations": [
            "SEC EDGAR 原始 10-Q/10-K 附注摘要采用规则定位与关键词加权提取，适合快速锁定关键附注号与风险线索；重仓决策前请点击直达链接核对原文完整表格与口径。",
            "Form 4 申报时限为交易后 2 个工作日（T+2），且部分私募/大宗或 10b5-1 交易细节藏于注脚（Footnotes），脚本已自动解析 transactionCode 与 aff10b5One 勾选框。",
            "8-K 仅抽取主文件正文摘要；若业绩新闻稿或协议全文挂在 Exhibit 99.1 / 10.1 附件中，可点击原文链接进一步查看附件。",
        ],
    }


def render_markdown(bundle: dict[str, Any]) -> str:
    if not bundle.get("ok"):
        return f"# {bundle.get('ticker', 'UNKNOWN')} SEC EDGAR 采集失败\n- 错误：`{bundle.get('error')}`"

    sym = bundle["ticker"]
    lines: list[str] = [
        f"# {sym} ({bundle['company_name']}) SEC EDGAR 官方公告与附注摘要",
        f"> 采样时间：`{bundle['fetched_at']}` ｜ CIK：`{bundle['cik']}`（来源：{bundle.get('cik_source')}）｜ "
        f"行业：`{bundle.get('sic_description') or 'N/A'}` ｜ 本次 SEC 合规请求数：`{bundle.get('sec_requests')}`",
        "",
    ]

    # 1. Form 4 XML 精准解析
    lines.append("## 1. 近期 Form 4 内部人交易 XML 精准解析（区分 P/S/G/M/C/F/A 与 10b5-1）")
    f4_list = bundle.get("form4") or []
    if not f4_list:
        lines.append("- 近期无 Form 4 申报记录。")
    else:
        lines.append("| 申报日 | 交易日 | 报告人 / 职务 | 10b5-1 | 定性标签 | 代码分类汇总（股数 / 价格 / 金额） | 原文 |")
        lines.append("| :---: | :---: | :--- | :---: | :--- | :--- | :---: |")
        for rec in f4_list:
            if not rec.get("ok"):
                lines.append(
                    f"| `{rec.get('filing_date')}` | N/A | 解析失败: {rec.get('error')} | N/A | N/A | N/A | [XML]({rec.get('raw_xml_url')}) |"
                )
                continue
            tx_dates = ", ".join(rec.get("transaction_dates") or []) or "N/A"
            aff = rec.get("aff_10b5_1")
            aff_str = "✅ 是" if aff is True else ("❌ 否" if aff is False else "未标注")
            parts = []
            for cs in rec.get("code_summary") or []:
                p_info = ""
                if cs.get("min_price") is not None and cs.get("max_price") is not None:
                    if abs(cs["max_price"] - cs["min_price"]) < 0.005:
                        p_info = f" @ `${cs['min_price']:.2f}`"
                    else:
                        p_info = f" @ `${cs['min_price']:.2f}–${cs['max_price']:.2f}`"
                elif cs.get("code") == "G":
                    p_info = " @ `$0`"
                val_info = f"（{fmt_usd(cs['total_value_usd'])}）" if cs.get("total_value_usd") else ""
                dirs = cs.get("directions") or []
                dir_suffix = ""
                if len(dirs) == 2:
                    dir_suffix = f"[增{fmt_shares(cs.get('acquired_shares'))}/减{fmt_shares(cs.get('disposed_shares'))}]"
                elif cs.get("code") in ("G", "J") and dirs == ["A"]:
                    dir_suffix = "[受赠/增]"
                elif cs.get("code") == "J" and dirs == ["D"]:
                    dir_suffix = "[转出/减]"
                parts.append(
                    f"**`{cs['code']}`({cs['code_cn']})**{dir_suffix} `{fmt_shares(cs['total_shares'])}`股{p_info}{val_info}"
                )
            if not parts and rec.get("derivative_transactions"):
                d_codes = defaultdict(float)
                for d in rec["derivative_transactions"]:
                    d_codes[d["code"]] += d["shares"] or 0.0
                for dc, dsh in d_codes.items():
                    parts.append(f"衍生品 `{dc}` `{fmt_shares(dsh)}`股")
            detail_str = "<br>".join(parts) if parts else "无非衍生品变动"
            owner_col = f"**{rec['owner_name']}**<br>_{rec['owner_roles']}_"
            lines.append(
                f"| `{rec['filing_date']}` | `{tx_dates}` | {owner_col} | {aff_str} | "
                f"{rec['signal_tag']} | {detail_str} | [SEC]({rec['web_url']}) / [XML]({rec['raw_xml_url']}) |"
            )

        # 补充关键注脚（只展示含慈善捐赠 / 10b5-1 计划等高价值注脚）
        fn_highlights = []
        for rec in f4_list:
            if rec.get("ok") and rec.get("key_footnotes"):
                for fn in rec["key_footnotes"][:2]:
                    fn_highlights.append(f"- **`{rec['filing_date']}` {rec['owner_name']}**：{fn}")
        if fn_highlights:
            lines.append("")
            lines.append("**关键注脚摘录（Footnotes）**：")
            lines.extend(fn_highlights[:8])
    lines.append("")

    # 2. 近期 8-K 重大公告摘要
    lines.append("## 2. 近期 Form 8-K 重大事件公告摘要")
    k8_list = bundle.get("eight_k") or []
    if not k8_list:
        lines.append("- 近期无 Form 8-K 申报记录。")
    else:
        for rec in k8_list:
            items_str = "；".join(rec.get("item_labels") or []) or "未标注 Item"
            lines.append(
                f"### `{rec['filing_date']}` {rec['form']} ｜ Item：{items_str} ｜ [SEC 原文]({rec['url']})"
            )
            lines.append(f"> {rec['summary']}")
            lines.append("")

    # 3. 最新 10-Q / 10-K 关键投研附注线索
    pf = bundle.get("periodic_filing") or {}
    lines.append("## 3. 最新定期财报（10-Q / 10-K）关键投研附注摘要")
    if not pf.get("ok"):
        lines.append(f"- ⚠️ 定期财报抓取失败或缺失：`{pf.get('error')}`")
    else:
        size_mb = (pf.get("raw_size_bytes") or 0) / (1024 * 1024)
        lines.append(
            f"- **报告类型**：`{pf['form']}` ｜ **申报日期**：`{pf['filing_date']}` ｜ "
            f"**报告期末**：`{pf.get('report_date') or 'N/A'}` ｜ "
            f"**正文规模**：`{size_mb:.2f} MB`（清理后 `{pf.get('total_clean_lines')}` 行）｜ "
            f"[SEC 原文直达]({pf['url']})"
        )
        notes_idx = pf.get("notes_index") or []
        if notes_idx:
            lines.append(f"- **已识别财务附注目次（共 {len(notes_idx)} 项）**：" + " / ".join(notes_idx))
        lines.append("")

        for th in pf.get("themes") or []:
            matched_str = "、".join(th["matched_notes"]) if th["matched_notes"] else "全文扫描"
            lines.append(f"### 3.{pf['themes'].index(th) + 1} {th['title']}")
            lines.append(f"- **定位附注**：{matched_str}")
            if not th["snippets"]:
                lines.append("- 未检索到高置信度实质性段落（建议点击上方 SEC 原文人工核对）。")
            else:
                for sn in th["snippets"]:
                    lines.append(f"- **[{sn['section']} · L{sn['line']}]** {sn['excerpt']}")
            lines.append("")

    # 4. 口径与局限性
    lines.append("## 4. 数据口径与局限性提示")
    for note in bundle.get("limitations") or []:
        lines.append(f"- {note}")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="SEC EDGAR 官方 Form 4 XML、8-K 重大公告与最新 10-Q/10-K 关键附注自动提取（只读、免 API Key）"
    )
    parser.add_argument("ticker", help="美股股票代码，例如 SPCX、NVDA")
    parser.add_argument("--cik", default=None, help="可选：手动指定 SEC CIK（跳过自动解析）")
    parser.add_argument("--form4-limit", type=int, default=8, help="拉取最近 N 份 Form 4 XML（默认 8）")
    parser.add_argument("--8k-limit", dest="eightk_limit", type=int, default=6, help="拉取最近 N 份 8-K（默认 6）")
    parser.add_argument(
        "--filing",
        choices=["auto", "10-Q", "10-K"],
        default="auto",
        help="定期报告类型：auto（最新 10-Q 或 10-K）、10-Q 或 10-K（默认 auto）",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_SEC_UA,
        help="合规 SEC User-Agent（默认读取 SEC_USER_AGENT 环境变量）",
    )
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出")
    args = parser.parse_args()

    bundle = collect_sec_filings(
        ticker=args.ticker,
        explicit_cik=args.cik,
        form4_limit=max(0, args.form4_limit),
        eightk_limit=max(0, args.eightk_limit),
        filing_type=args.filing,
        user_agent=args.user_agent,
    )
    if args.json:
        print(json.dumps(bundle, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(bundle))
    return 0 if bundle.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
