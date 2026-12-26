#!/usr/bin/env python3
"""bridge.py — fetch bundle → render payload 确定性桥接器。

把 5 个 fetch_*.py 输出的 bundle JSON 按确定性规则映射为
render_report_html.py 期望的渲染 payload：

  python3 bridge.py --dir <fetch_bundles目录> --ticker SPCX \
      [--out payload.json] [--partial partial.json]

设计原则：
1. 所有可以从 bundle 数值/字段确定性推导的内容（含 OI 墙外连接合并、
   千分位字符串清洗、单位缩放）自动完成，并逐字段在注释标注来源。
2. 判断性字段（thesis、verdict.rating、bands、entry_strategy、redlines 等）
   绝不编造：集中登记到 partial.json 清单，由 Agent 补全后再过质量门。
3. 自带 hand-rolled 深度校验器（不使用 jsonschema 第三方包），比
   render_report_html.validate_payload 的 6 项存在性检查更深：
   存在性 + 类型 + 枚举 + 数值有限性，数值字段拒绝逗号字符串/NaN/Infinity，
   报错信息携带完整字段路径。

纯 Python 标准库，Python 3.10+。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# bundle 文件名匹配（顺序敏感：先specific后general）
# fetch_market_sentiment / fetch_news_sentiment 都含 "sentiment"，必须先判 news。
# ---------------------------------------------------------------------------
BUNDLE_MATCHERS: list[tuple[str, tuple[str, ...]]] = [
    ("backpack", ("backpack",)),
    ("consensus", ("consensus",)),
    # 两个 SEC bundle 数据结构不同且都会被宽泛 "sec" 命中：
    # sec_filings=8-K/Form 4/periodic_filing（bridge 全部 SEC 板块的输入）；
    # sec_facts=XBRL 财务 facts（供 reconcile_financials 用，bridge 不消费）。
    # 按字母序 sec_facts 会先占住 "sec" 导致 sec_filings 被误丢（实测 NVDA：
    # catalysts/sec_audit/footer 全部落空），故拆成两个 kind。
    ("sec", ("sec_filings", "filings")),
    ("sec_facts", ("sec_facts",)),
    ("sec", ("sec",)),
    ("news", ("news",)),
    ("market", ("sentiment", "market")),
]
ALL_KINDS = list(dict.fromkeys(k for k, _ in BUNDLE_MATCHERS))
# bridge 不消费 XBRL facts（那是 reconcile_financials 的输入），缺失不算缺 bundle
OPTIONAL_KINDS = {"sec_facts"}

# ---------------------------------------------------------------------------
# 枚举定义（来源：references/html-schema.md）
# ---------------------------------------------------------------------------
RATING_ENUM = {"适合分批建仓", "观望等回调", "逢高减仓", "回避"}
BAND_TONES = {"red", "amber", "neutral", "green", "deep_green"}
POINT_TONES = {"green", "amber", "red", "navy"}
SEC_CARD_TONES = {"risk", "warn", "clear"}
CHIP_STYLES = {"navy", "brass"}
OI_HIGHLIGHTS = {"major", "call_major", "put_major", "iron"}
VALUE_TONES = {"up", "down", "warn", "navy", "green", "amber", "red", ""}

# ---------------------------------------------------------------------------
# 判断性字段清单：这些路径无法从 bundle 确定性推导，绝不编造，
# 统一登记到 partial.json，由 Agent 依据 bundle 原文补全。
# ---------------------------------------------------------------------------
JUDGMENT_FIELDS: dict[str, dict[str, str]] = {
    "meta.thesis": {
        "reason": "核心投资论点为综合判断，需 LLM 通读 5 个 bundle 后撰写（支持 **{up:}** 等富文本）。",
        "hint": "优先引用 sec.periodic_filing.themes 附注摘要 + news 频道头条。",
        "template": "**核心投资论点：**（多引擎逻辑 + 关键数字 + 安全边际）",
    },
    "verdict": {
        "reason": "四档评级/盈亏比/3 条决策要点是投资结论，禁止确定性生成。",
        "hint": "rating 必须四选一；rr_value 如 '0.90 : 1'；points  tone ∈ green/amber/red/navy。",
        "template": {"rating": "", "rr_label": "", "rr_value": "", "rr_note": "", "rr_tone": "", "points": []},
    },
    "kpis": {
        "reason": "封面 KPI 条为编辑性挑选（4-5 项），需结合论点选择。",
        "hint": "可从 stats.marketCap / forwardPe / grossMarginTtm / beta 等确定性数值中挑选。",
        "template": [],
    },
    "price_ladder.bands": {
        "reason": "5 档价格带的估值锚与策略定性是判断。",
        "hint": "建议以 consensus target_low/median/high + 52W 区间切分；tone ∈ red/amber/neutral/green/deep_green。",
        "template": [],
    },
    "price_ladder.options_term_structure": {
        "reason": "跨期 ATM IV / 跨式隐含波动需按到期日聚合，fetch 未输出。",
        "hint": "如需，可用 cboe_ticker_options 链原始数据手工聚合；缺失可留空（渲染器优雅降级）。",
        "template": None,
    },
    "price_ladder.volatility_callout": {
        "reason": "波动率错配提示为判断性结论。",
        "hint": "可对比 iv30 与 HV（需另算）。",
        "template": None,
    },
    "entry_strategy": {
        "reason": "分批建仓价位、R:R 对比与止损止盈网格是投资操作建议。",
        "hint": "tranches 1-3 档；rr_bars bar_pct ∈ 0-100；risk_cells 恰 4 格。",
        "template": {"title": "", "tranches": [], "rr_title": "", "rr_bars": [], "risk_cells": []},
    },
    "financials.segments": {
        "reason": "业务分部拆分需读 10-Q 附注，fetch 只给聚合三表。",
        "hint": "参考 sec.periodic_filing.themes 中分部/segment 相关片段。",
        "template": None,
    },
    "financials.quality_kpis": {
        "reason": "质量卡 3x2 指标挑选为编辑判断。",
        "hint": "可从 key_metrics_ttm / ratios_ttm 的 ROIC、流动比率、Backlog 等挑 6 项。",
        "template": None,
    },
    "financials.peers": {
        "reason": "同业对比需另取可比公司数据，fetch 未覆盖。",
        "hint": "缺失可留空（渲染器优雅降级）。",
        "template": None,
    },
    "sec_audit.cards": {
        "reason": "红黑榜 tone（risk/warn/clear）定性是审计判断。",
        "hint": "可逐条基于 periodic_filing.themes[*].snippets 与 form4 code_summary 撰写 bullets。",
        "template": [],
    },
    "consensus.highlight_target": {
        "reason": "高亮单一投行目标价为编辑选择。",
        "hint": "可从 recent_ratings 中挑最激进/最新一条。",
        "template": None,
    },
    "catalysts_and_redlines.redlines": {
        "reason": "证伪红线为投资纪律判断。",
        "hint": "建议绑定可追踪数字（营收/EPS 阈值）；news_en_bear 频道可提供空方素材。",
        "template": [],
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# 数值清洗与格式化
# ---------------------------------------------------------------------------

def to_num(val: Any) -> float | None:
    """千分位/货币/百分号字符串 → float；NaN/Infinity/布尔/非法串 → None。

    支持：int/float（拒绝 bool、非有限）、'1,234,567'、'$2.10B'、'37.63%'、
    '(1.2)' 会计负数、K/M/B/T 后缀。校验器侧再拒绝带逗号字符串进数值字段。
    """
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s or s.upper() in {"N/A", "NA", "NONE", "NULL", "-"}:
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]
    mult = 1.0
    m = re.search(r"([KMBTkmbt])$", s)
    if m:
        mult = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[m.group(1).upper()]
        s = s[: m.start()]
    s = s.replace(",", "").replace("$", "").replace("%", "").strip()
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    f *= -1 if neg else 1
    f *= mult
    return f if math.isfinite(f) else None


def _first_num(obj: Any, *keys: str) -> float | None:
    """从 dict 里按候选键顺序取第一个可解析数值。"""
    if not isinstance(obj, dict):
        return None
    for k in keys:
        if k in obj:
            n = to_num(obj.get(k))
            if n is not None:
                return n
    return None


def _first_dict(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        return obj[0]
    return {}


def _first_list(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    return []


def fmt_money(val: Any, digits: int = 2) -> str:
    """2100000000000 → '$2.10T'；86120000000 → '$86.12B'；负数带 '-'。"""
    n = to_num(val)
    if n is None:
        return "N/A"
    sign = "-" if n < 0 else ""
    a = abs(n)
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{sign}${a / div:.{digits}f}{suf}"
    return f"{sign}${a:.{digits}f}"


def fmt_money_signed(val: Any, digits: int = 2) -> str:
    n = to_num(val)
    if n is None:
        return "N/A"
    s = fmt_money(abs(n), digits)
    return f"+{s}" if n > 0 else (f"-{s}" if n < 0 else s)


def fmt_price(val: Any) -> str:
    """155.15 → '$155.15'（行权价/目标价展示，不缩写单位）。"""
    n = to_num(val)
    if n is None:
        return "N/A"
    return f"${n:,.2f}"


def fmt_shares(val: Any) -> str:
    """555040000 → '555.04M 股'。"""
    n = to_num(val)
    if n is None:
        return "N/A"
    a = abs(n)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            num = n / div
            return f"{num:.2f}{suf} 股"
    return f"{n:,.0f} 股"


def _unit_ladder(max_abs: float) -> tuple[str, float]:
    """按最大绝对值选 $B/$M/$K 单位，返回 (unit, divisor)。"""
    if max_abs >= 1e8:
        return "$B", 1e9
    if max_abs >= 1e5:
        return "$M", 1e6
    return "$K", 1e3


def _sample_date(bundle: dict[str, Any], *keys: str) -> str:
    for k in keys:
        raw = str(bundle.get(k) or "")
        if _DATE_RE.match(raw[:10]):
            return raw[:10]
    return ""


# ---------------------------------------------------------------------------
# bundle 加载
# ---------------------------------------------------------------------------

def match_bundle_files(bundle_dir: Path) -> tuple[dict[str, Path], list[str]]:
    """按文件名特征匹配 5 类 bundle；返回 (kind→path, 备注列表)。"""
    found: dict[str, Path] = {}
    notes: list[str] = []
    for p in sorted(bundle_dir.glob("*.json")):
        stem = p.stem.lower()
        for kind, keywords in BUNDLE_MATCHERS:
            if any(kw in stem for kw in keywords):
                if kind in found:
                    notes.append(f"忽略重复 bundle：{p.name}（已采用 {found[kind].name}）")
                else:
                    found[kind] = p
                break
        else:
            notes.append(f"无法识别的 JSON（跳过）：{p.name}")
    return found, notes


def load_bundles(bundle_dir: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    bundles: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    found, match_notes = match_bundle_files(bundle_dir)
    notes.extend(match_notes)
    for kind in ALL_KINDS:
        path = found.get(kind)
        if path is None:
            if kind not in OPTIONAL_KINDS:
                notes.append(f"缺少 bundle：*{kind}*（相关板块将缺失或降级）")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                notes.append(f"{path.name} 顶层不是 JSON object，按缺失处理")
                continue
            bundles[kind] = data
        except (OSError, json.JSONDecodeError) as exc:
            notes.append(f"读取 {path.name} 失败：{exc}（按缺失处理）")
    return bundles, notes


# ---------------------------------------------------------------------------
# OI 墙合并：put/call 两个 {strike, oi} 列表按 strike 外连接
# ---------------------------------------------------------------------------

def merge_oi_walls(
    put_walls: Any, call_walls: Any, tag_top: int = 3
) -> list[dict[str, Any]]:
    """fetch_market_sentiment.cboe_ticker_options.all_put_oi_walls /
    all_call_oi_walls（[{strike, oi}]）→ price_ladder.oi_walls
    （[{strike, put_oi, call_oi, put_tag?, call_tag?}]）。

    - 外连接：仅一侧存在的 strike，缺失侧填 0。
    - 按 strike 升序（渲染器自行映射色带，band_index 留空）。
    - put_tag/call_tag：按各自 OI 降序排名，前 tag_top 名打 '#N' 标。
    """
    put_map: dict[float, float] = {}
    call_map: dict[float, float] = {}
    for w in _first_list(put_walls):
        k, oi = to_num(w.get("strike")), to_num(w.get("oi"))
        if k is not None and oi:
            put_map[k] = put_map.get(k, 0.0) + oi
    for w in _first_list(call_walls):
        k, oi = to_num(w.get("strike")), to_num(w.get("oi"))
        if k is not None and oi:
            call_map[k] = call_map.get(k, 0.0) + oi

    put_rank = {s: i + 1 for i, s in enumerate(sorted(put_map, key=lambda s: -put_map[s]))}
    call_rank = {s: i + 1 for i, s in enumerate(sorted(call_map, key=lambda s: -call_map[s]))}

    out: list[dict[str, Any]] = []
    for strike in sorted(set(put_map) | set(call_map)):
        row: dict[str, Any] = {
            "strike": strike,
            "put_oi": round(put_map.get(strike, 0.0)),
            "call_oi": round(call_map.get(strike, 0.0)),
        }
        if put_map.get(strike) and put_rank.get(strike, 99) <= tag_top:
            row["put_tag"] = f"#{put_rank[strike]}"
        if call_map.get(strike) and call_rank.get(strike, 99) <= tag_top:
            row["call_tag"] = f"#{call_rank[strike]}"
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# 各板块构建（每个字段注释标注来源）
# ---------------------------------------------------------------------------

def _backpack_ref_price(snap: dict[str, Any]) -> float | None:
    """来源：fetch_backpack_stock.resolve_ref_price 的优先级链。"""
    for k in ("overnightPrice", "fmv"):
        n = to_num(snap.get(k))
        if n is not None:
            return n
    lt = snap.get("lastTrade")
    if isinstance(lt, dict):
        n = to_num(lt.get("price"))
        if n is not None:
            return n
    day = snap.get("day")
    if isinstance(day, dict):
        n = to_num(day.get("close"))
        if n is not None:
            return n
    return None


def build_meta(bundles: dict[str, dict[str, Any]], ticker: str) -> dict[str, Any]:
    cons = bundles.get("consensus") or {}
    secb = bundles.get("sec") or {}
    bp = bundles.get("backpack") or {}
    bpd = bp.get("data") if isinstance(bp.get("data"), dict) else {}
    prof = _first_dict(bpd.get("profile"))
    stats = bpd.get("stats") if isinstance(bpd.get("stats"), dict) else {}
    mkt = bundles.get("market") or {}
    opt = mkt.get("cboe_ticker_options") if isinstance(mkt.get("cboe_ticker_options"), dict) else {}

    # company_name ← consensus.company_name / sec.company_name / backpack profile.companyName|overview.name
    overview = _first_dict(bpd.get("overview"))
    company = (
        cons.get("company_name")
        or secb.get("company_name")
        or prof.get("companyName")
        or overview.get("name")
        or ticker
    )
    # exchange ← backpack profile.exchange
    exchange = str(prof.get("exchange") or "").strip().upper()
    # cik ← sec.cik（10 位字符串）
    cik = str(secb.get("cik") or "").strip() or None
    # report_date ← 各 bundle 采样时间的日期部分（market 优先）
    report_date = (
        _sample_date(mkt, "sampled_at_utc")
        or _sample_date(cons, "fetched_at")
        or _sample_date(secb, "fetched_at")
        or _sample_date(bp, "sampled_at_utc")
        or dt.date.today().isoformat()
    )
    # sector ← backpack stats.sector / profile.sector（刊头要求大写英文标签）
    sector = str(stats.get("sector") or prof.get("sector") or "").strip().upper()
    # current_price ← consensus.consensus.current_price / cboe_ticker_options.current_price / backpack 快照链
    price = (
        _first_num(cons.get("consensus"), "current_price")
        or _first_num(opt, "current_price")
        or _backpack_ref_price(_first_dict(bpd.get("snapshot")))
    )

    meta: dict[str, Any] = {
        # ← CLI --ticker（与各 bundle ticker 一致）
        "ticker": ticker,
        # ← 见上优先级链
        "company_name": str(company),
        "report_date": report_date,
    }
    if exchange:
        meta["exchange"] = exchange
    if cik:
        meta["cik"] = cik
    if sector:
        meta["sector"] = sector
    # currency ← consensus.consensus.currency（USD → $）
    currency = str((_first_dict(cons.get("consensus"))).get("currency") or "USD").upper()
    meta["currency"] = "$" if currency in {"USD", "US", "$"} else currency
    if price is not None:
        # current_price 数值 + price_display 展示串（确定性格式化，非判断）
        meta["current_price"] = price
        meta["price_display"] = fmt_price(price)

    # chips：确定性生成交易所+行业标签（非判断）
    chips: list[dict[str, str]] = []
    chips.append({"text": f"{exchange or 'US'}: {ticker}", "style": "navy"})
    if sector:
        chips.append({"text": sector, "style": "brass"})
    if chips:
        meta["chips"] = chips

    # price_meta ← backpack stats.52 周区间 + cboe IV30 + Put/Call OI 比（均为确定性数值）
    price_meta: list[dict[str, str]] = []
    hi52 = _first_num(stats, "high52w")
    lo52 = _first_num(stats, "low52w")
    if hi52 is not None:
        price_meta.append({"label": "52W 高", "value": fmt_price(hi52), "tone": ""})
    if lo52 is not None:
        price_meta.append({"label": "52W 低", "value": fmt_price(lo52), "tone": ""})
    iv30 = _first_num(opt, "iv30")
    if iv30 is not None:
        price_meta.append({"label": "IV30", "value": f"{iv30:.2f}%", "tone": ""})
    pcr_oi = _first_num(opt, "put_call_oi_ratio")
    if pcr_oi is not None:
        price_meta.append({"label": "P/C OI", "value": f"{pcr_oi:.2f}", "tone": ""})
    if price_meta:
        meta["price_meta"] = price_meta[:4]
    # meta.thesis → JUDGMENT（见 JUDGMENT_FIELDS）
    return meta


def build_price_ladder(
    bundles: dict[str, dict[str, Any]], meta: dict[str, Any]
) -> dict[str, Any]:
    bp = bundles.get("backpack") or {}
    bpd = bp.get("data") if isinstance(bp.get("data"), dict) else {}
    stats = bpd.get("stats") if isinstance(bpd.get("stats"), dict) else {}
    mkt = bundles.get("market") or {}
    opt = mkt.get("cboe_ticker_options") if isinstance(mkt.get("cboe_ticker_options"), dict) else {}

    ladder: dict[str, Any] = {
        # 章节标题为固定文案（确定性）
        "section_title": "5 档价格区位 × CBOE 期权 OI 铁墙全景图",
    }
    contracts = to_num(opt.get("contracts_count"))
    expiries = to_num(opt.get("expiries_count"))
    ts = str(opt.get("options_timestamp") or opt.get("quote_timestamp") or "").strip()
    if opt.get("ok") and contracts:
        # section_meta ← cboe_ticker_options.contracts_count / expiries_count / 快照时间
        ladder["section_meta"] = (
            f"CBOE 全量 {int(contracts):,} 份合约"
            + (f" / {int(expiries)} 个到期日" if expiries else "")
            + (f"（{ts}）" if ts else "")
        )
    if meta.get("current_price") is not None:
        # current_price ← meta.current_price 同源回退
        ladder["current_price"] = meta["current_price"]
    hi52 = _first_num(stats, "high52w")
    if hi52 is not None:
        # high_52w ← backpack stats.high52w（虚线标记，确定性）
        ladder["high_52w"] = hi52
        ladder["high_52w_label"] = f"${hi52:g} 52W高"
    if opt.get("ok"):
        # oi_walls ← cboe_ticker_options.all_put_oi_walls ⨝ all_call_oi_walls（strike 外连接）
        ladder["oi_walls"] = merge_oi_walls(
            opt.get("all_put_oi_walls"), opt.get("all_call_oi_walls")
        )
    else:
        ladder["oi_walls"] = []
    # legend：固定三色图例（确定性默认）
    ladder["legend"] = [
        {"color": "#14532D", "text": "Put OI 支撑墙"},
        {"color": "#B45309", "text": "Call OI 压力墙"},
        {"color": "#64748B", "text": "现价线"},
    ]
    ladder["footer_hint"] = "悬停任意柱体查看行权价详情"
    # bands / options_term_structure / volatility_callout → JUDGMENT
    return ladder


def _period_label(row: dict[str, Any]) -> str:
    """← income/cash_flow 行的 fiscalYear+fiscalPeriod（FMP 风格），否则按 date 日历季度近似。

    backpack 行用 `period`（如 "Q3"）而非 `fiscalPeriod`；实测直接用日历年份
    曾把 NVDA FY2027 Q3 错标为 FY2026 Q4，必须优先取申报自带 fiscalYear。
    """
    fy = row.get("fiscalYear")
    fp = str(row.get("fiscalPeriod") or row.get("period") or "").strip()
    if fy is not None and fp:
        return f"FY{int(to_num(fy) or fy)} {fp.upper()[:2]}"
    m = re.match(r"^(\d{4})-(\d{2})-", str(row.get("date") or ""))
    if m:
        q = (int(m.group(2)) - 1) // 3 + 1
        return f"FY{m.group(1)} Q{q}"
    return str(row.get("date") or "N/A")


def _sort_by_date(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: str(r.get("date") or ""))


def build_financials(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    bp = bundles.get("backpack") or {}
    bpd = bp.get("data") if isinstance(bp.get("data"), dict) else {}

    # ← backpack data.income_quarter（FMP 风格行：date/fiscalYear/fiscalPeriod/revenue/grossProfit/netIncome）
    income = _sort_by_date(_first_list(bpd.get("income_quarter")))[:8]
    # ← backpack data.cash_flow（operatingCashFlow/capitalExpenditure/freeCashFlow）
    cashflow = _sort_by_date(_first_list(bpd.get("cash_flow")))[:8]

    financials: dict[str, Any] = {
        "section_title": "季度营收、毛利率与现金流拆解",
        "section_meta": (
            f"来源：Backpack 财务报表接口（{str(bp.get('statement_period') or 'quarter')} 口径）"
        ),
    }

    # 营收单位按最大绝对值自动选 $B/$M/$K（确定性缩放）
    rev_vals = [
        _first_num(r, "revenue", "totalRevenue", "revenueTTM") for r in income
    ]
    max_rev = max((abs(v) for v in rev_vals if v is not None), default=0.0)
    rev_unit, rev_div = _unit_ladder(max_rev)
    financials["revenue_unit"] = rev_unit
    financials["revenue_chart_title"] = f"A. 季度营收（{rev_unit}）与毛利率曲线（%）"
    financials["revenue_chart_sub"] = f"近 {len(income)} 个财报期（Backpack incomeStatement）"

    qrm: list[dict[str, Any]] = []
    for row, rev in zip(income, rev_vals):
        if rev is None:
            continue
        # gross_margin_pct ← grossProfitRatio（小数）或 grossProfit/revenue×100
        gm = _first_num(row, "grossProfitRatio")
        if gm is None:
            gp = _first_num(row, "grossProfit")
            if gp is not None and rev:
                gm = gp / rev
        gm_pct = round(gm * 100, 2) if gm is not None else None
        period = _period_label(row)
        item: dict[str, Any] = {
            "period": period,
            "revenue": round(rev / rev_div, 4),
            "gross_margin_pct": gm_pct,
            # eps_label ← netIncome（展示为净利/净亏，确定性格式化）
            "eps_label": (
                f"净利 {fmt_money_signed(row.get('netIncome'))}"
                if row.get("netIncome") is not None
                else ""
            ),
            "is_estimate": False,
            "tooltip": (
                f"**{period}**\n营收 {fmt_money(rev)}"
                + (f" · 毛利率 {gm_pct}%" if gm_pct is not None else "")
            ),
        }
        qrm.append(item)
    if qrm:
        financials["quarterly_revenue_margin"] = qrm

    cf_vals = []
    for r in cashflow:
        ocf = _first_num(r, "operatingCashFlow", "netCashProvidedByOperatingActivities")
        capex = _first_num(r, "capitalExpenditure", "capitalExpenditures")
        fcf = _first_num(r, "freeCashFlow")
        if fcf is None and ocf is not None and capex is not None:
            fcf = ocf + capex
        cf_vals.append((r, ocf, capex, fcf))
    max_cf = max(
        (abs(v) for _, o, c, f in cf_vals for v in (o, c, f) if v is not None),
        default=0.0,
    )
    cf_unit, cf_div = _unit_ladder(max_cf)
    financials["cashflow_unit"] = cf_unit
    financials["cashflow_chart_title"] = (
        f"B. 经营现金流 vs 资本开支与自由现金流（{cf_unit}）"
    )
    financials["cashflow_chart_sub"] = f"近 {len(cf_vals)} 个财报期（Backpack cashFlowStatement）"

    cf_rows: list[dict[str, Any]] = []
    for row, ocf, capex, fcf in cf_vals:
        if ocf is None and capex is None and fcf is None:
            continue
        entry: dict[str, Any] = {"period": _period_label(row)}
        if ocf is not None:
            entry["ocf"] = round(ocf / cf_div, 4)
        if capex is not None:
            # CapEx 为资本流出时 fetch 已给负数，原样保留符号
            entry["capex"] = round(capex / cf_div, 4)
        if fcf is not None:
            entry["fcf"] = round(fcf / cf_div, 4)
        cf_rows.append(entry)
    if cf_rows:
        financials["cashflow_quarters"] = cf_rows
    # segments / quality_kpis / peers → JUDGMENT
    return financials


def build_sec_audit(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    secb = bundles.get("sec") or {}
    if not secb:
        return {}
    cik = str(secb.get("cik") or "").strip()
    pf = secb.get("periodic_filing") if isinstance(secb.get("periodic_filing"), dict) else {}
    f4 = _first_list(secb.get("form4"))
    k8 = _first_list(secb.get("eight_k"))

    audit: dict[str, Any] = {}
    # section_title ← sec.cik
    audit["section_title"] = (
        f"SEC 一手原文深度审计红黑榜（CIK {cik}）" if cik else "SEC 一手原文深度审计红黑榜"
    )
    parts: list[str] = []
    if pf.get("ok"):
        # ← periodic_filing.form / filing_date（10-Q/10-K）
        parts.append(f"直读 {pf.get('form')}（申报 {pf.get('filing_date')}）")
    n_f4 = sum(1 for r in f4 if r.get("ok"))
    n_8k = sum(1 for r in k8 if r.get("ok"))
    if n_f4:
        parts.append(f"Form 4 内部人交易 ×{n_f4}")
    if n_8k:
        parts.append(f"8-K 事件 ×{n_8k}")
    if parts:
        audit["section_meta"] = " · ".join(parts)
    # cards → JUDGMENT（tone 定性不可编造）
    return audit


def build_consensus(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cons = bundles.get("consensus") or {}
    c = cons.get("consensus") if isinstance(cons.get("consensus"), dict) else {}
    if not cons:
        return {}

    out: dict[str, Any] = {
        "section_title": "卖方一致预期与机构持仓",
        "section_meta": f"采样：{_sample_date(cons, 'fetched_at') or 'N/A'}（Yahoo Finance · StockAnalysis）",
    }
    cur = _first_num(c, "current_price")
    mean = _first_num(c, "target_mean")
    median = _first_num(c, "target_median")
    low = _first_num(c, "target_low")
    high = _first_num(c, "target_high")
    n_analyst = to_num(c.get("analyst_count"))
    # chart_title ← consensus.analyst_count/target_mean/target_median（确定性文案）
    # 口径标注：analyst_count 为目标价覆盖家数，与评级分布家数（recommendation_trend
    # total）可能不同（实测 NVDA 59 vs 65），必须在标题显式区分，否则读者无所适从。
    out["chart_title"] = (
        f"卖方目标价共识刻度（{int(n_analyst) if n_analyst else 'N/A'} 家目标价覆盖 · "
        f"均值 {fmt_price(mean)} · 中位 {fmt_price(median)}）"
    )
    out["chart_sub"] = f"目标价区间 {fmt_price(low)} – {fmt_price(high)}"
    if cur is not None:
        out["current_price"] = cur
    for src_key, dst in (
        ("target_low", "target_low"),
        ("target_median", "target_median"),
        ("target_mean", "target_mean"),
        ("target_high", "target_high"),
    ):
        v = _first_num(c, src_key)
        if v is not None:
            out[dst] = v

    # ratings ← recommendation_trend[0]（最近一期 strong_buy/buy/hold/sell/strong_sell）
    trend_rows = _first_list(cons.get("recommendation_trend"))
    row0 = trend_rows[0] if trend_rows else {}
    counts = {
        k: int(to_num(row0.get(k)) or 0)
        for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
    }
    total = sum(counts.values())
    ratings = dict(counts)
    if total:
        buy_pct = (counts["strong_buy"] + counts["buy"]) / total * 100
        ratings["summary_label"] = (
            f"{total} 家机构评级分布（评级口径，买入占比 {buy_pct:.1f}%）"
        )
        # score ← 评级分布加权均值（1=strong_buy … 5=strong_sell），
        # 质量门 consensus_score 的可复算锚；无分布时退回 recommendation_mean。
        weighted = (
            1 * counts["strong_buy"] + 2 * counts["buy"] + 3 * counts["hold"]
            + 4 * counts["sell"] + 5 * counts["strong_sell"]
        ) / total
        out["score"] = round(weighted, 2)
        rec_key = str(c.get("recommendation_key") or "").strip()
        if rec_key:
            out["recommendation_key"] = rec_key
        rec_mean = _first_num(c, "recommendation_mean")
        if rec_mean is not None:
            out["recommendation_mean"] = rec_mean
    out["ratings"] = ratings

    # broker_actions ← recent_ratings（date/firm/to_grade/action_cn/target/upside 计算）
    actions: list[dict[str, Any]] = []
    for ev in _first_list(cons.get("recent_ratings"))[:10]:
        tgt = _first_num(ev, "current_target")
        upside = None
        if tgt is not None and cur:
            upside = (tgt - cur) / cur * 100
        action = " · ".join(
            x for x in (ev.get("action_cn"), ev.get("price_target_action_cn")) if x
        ) or "-"
        entry: dict[str, Any] = {
            "date": str(ev.get("date") or "N/A"),
            "firm": str(ev.get("firm") or "未知"),
            "rating": str(ev.get("to_grade") or ev.get("from_grade") or "-"),
            "action": action,
            "target": fmt_price(tgt) if tgt is not None else "-",
            "upside": f"{upside:+.1f}%" if upside is not None else "-",
        }
        if upside is not None:
            entry["target_tone"] = "up" if upside >= 0 else "down"
            entry["upside_tone"] = "up" if upside >= 0 else "down"
        actions.append(entry)
    if actions:
        out["broker_title"] = "近期大行评级与目标价动态"
        out["broker_subtitle"] = f"覆盖 {len(actions)} 条公开评级记录"
        out["broker_actions"] = actions
    # highlight_target → JUDGMENT
    return out


def build_institutional_13f(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cons = bundles.get("consensus") or {}
    h = cons.get("holdings") if isinstance(cons.get("holdings"), dict) else {}
    if not cons:
        return {}
    holders = _first_list(h.get("top_institutions"))

    out: dict[str, Any] = {}
    inst_pct = _first_num(h, "institutions_percent_held")
    inst_cnt = to_num(h.get("institutions_count"))
    title_bits = "13F 机构持仓明细"
    if inst_cnt:
        title_bits = f"13F 前 {len(holders) or int(inst_cnt)} 大机构持仓（共 {int(inst_cnt):,} 家）"
    out["title"] = title_bits
    # badge ← 报告期：13F 各行 report_date 可能跨期（实测 NVDA 前 9 行 2026-09-30、
    # 第 10 行 NORGES BANK 滞后一季 2026-06-30），不得宣称单一报告期。
    report_dates = sorted({str(x.get("report_date") or "") for x in holders if x.get("report_date")})
    if not report_dates:
        out["badge"] = "季度 T+45 滞后"
    elif len(report_dates) == 1:
        out["badge"] = f"季度 T+45 滞后 · 报告期 {report_dates[0]}"
    else:
        out["badge"] = (
            f"季度 T+45 滞后 · 混合报告期 {report_dates[0]} 至 {report_dates[-1]}"
            "（逐行见日期标注）"
        )
    out["badge_tone"] = "amber"
    if inst_pct is not None:
        out["footnote"] = f"机构合计持股 {inst_pct * 100:.2f}%（Yahoo 13F，仅多头口径）"

    rows: list[dict[str, Any]] = []
    for it in holders[:10]:
        pct = _first_num(it, "pct_held")
        chg = _first_num(it, "pct_change")
        direction = str(it.get("direction") or "未知")
        row: dict[str, Any] = {
            "rank": int(to_num(it.get("rank")) or len(rows) + 1),
            # 展示字段全部为确定性格式化字符串
            "name": str(it.get("organization") or "N/A"),
            "shares": fmt_shares(it.get("shares")),
            "value": fmt_money(it.get("value_usd")),
            "pct_out": f"{pct * 100:.2f}%" if pct is not None else "N/A",
        }
        if chg is not None:
            # 近零归一化：-0.0005 显示为 "-0.1%"、-0.0001 显示为 "-0.0%"
            # 会被误读为数据故障（实测 NVDA Vanguard/Blackrock 行），|chg|≤0.05pp 记 0.0%。
            chg_disp = 0.0 if abs(chg) <= 0.0005 else chg
            row["change"] = f"{chg_disp * 100:+.1f}% {direction}"
            if direction == "增持":
                row["change_tone"] = "up"
            elif direction == "减持":
                row["change_tone"] = "down"
        else:
            row["change"] = f"0.0% {direction}"
        rd = str(it.get("report_date") or "").strip()
        if rd:
            row["report_date"] = rd  # 逐行标注，配合混合报告期 badge
        rows.append(row)
    # top_holders 为空时渲染器优雅降级，仍输出空数组占位
    out["top_holders"] = rows
    out["empty_note"] = "13F 为 SEC 季度披露，仅含美股多头仓位，不含空头及季中调仓。"
    return out


def build_macro_sentiment(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    mkt = bundles.get("market") or {}
    if not mkt:
        return {}
    out: dict[str, Any] = {
        "title": "宏观利率约束、期货仓位与市场情绪雷达",
        # 综合定性是判断 → 诚实标注待研判（tone 由 Agent 定）
        "badge": "综合定性：待 Agent 研判",
        "badge_tone": "amber",
    }
    cards: list[dict[str, str]] = []
    # 卡 1-5 ← fred[series_id]（label/latest_value/change_5_obs，确定性文案）
    fred = mkt.get("fred") if isinstance(mkt.get("fred"), dict) else {}
    for item in fred.values():
        if not isinstance(item, dict) or not item.get("ok"):
            continue
        lv = _first_num(item, "latest_value")
        if lv is None:
            continue
        unit = str(item.get("unit") or "")
        digits = 3 if str(item.get("series_id")) == "NFCI" else 2
        val = f"{lv:.{digits}f}{unit}"
        c5 = _first_num(item, "change_5_obs")
        desc = f"最新 {item.get('latest_date')}：{val}"
        if c5 is not None:
            desc += f"；近 5 期 {c5:+.{digits}f}{unit}（vs {item.get('prev_5_date')}）"
        desc += f"；{item.get('frequency') or ''}"
        cards.append(
            {
                "label": f"{item.get('label') or item.get('series_id')}（{item.get('series_id')}）",
                "value": val,
                "desc": desc,
            }
        )
        if len(cards) >= 5:
            break
    # 卡 6 ← cnn_fear_greed（score/rating/历史对比，确定性）
    cnn = mkt.get("cnn_fear_greed") if isinstance(mkt.get("cnn_fear_greed"), dict) else {}
    if cnn.get("ok") and cnn.get("score") is not None and len(cards) < 5:
        cards.append(
            {
                "label": "CNN Fear & Greed 情绪指数",
                "value": f"{cnn.get('score')}（{cnn.get('rating') or 'N/A'}）",
                "desc": (
                    f"前收 {cnn.get('previous_close')} · 1 周前 {cnn.get('previous_1_week')} · "
                    f"1 月前 {cnn.get('previous_1_month')}"
                ),
            }
        )
    out["cards"] = cards
    # card_tone/value_tone 为判断 → 留空由 Agent 补
    return out


def build_catalysts(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    secb = bundles.get("sec") or {}
    bp = bundles.get("backpack") or {}
    bpd = bp.get("data") if isinstance(bp.get("data"), dict) else {}

    catalysts: list[dict[str, Any]] = []
    # ← sec.eight_k[*]（filing_date + item_labels + summary 截断）
    for rec in _first_list(secb.get("eight_k")):
        if not rec.get("ok"):
            continue
        labels = rec.get("item_labels") or rec.get("items") or []
        label_s = ", ".join(str(x) for x in labels[:3]) or "未标注条款"
        summary = str(rec.get("summary") or "").strip()
        catalysts.append(
            {
                "date": str(rec.get("report_date") or rec.get("filing_date") or ""),
                "body": f"**8-K（{label_s}）**：{summary[:220]}",
                "critical": False,
            }
        )
    # ← backpack data.earnings_forecast[0]（下一财报日 + 一致预期，critical=True）
    ef = _first_list(bpd.get("earnings_forecast"))
    if ef:
        nxt = ef[0]
        catalysts.append(
            {
                "date": str(nxt.get("date") or ""),
                "body": (
                    "**财报事件：**一致预期 EPS "
                    f"{fmt_money(nxt.get('epsEstimated'))} / 营收 {fmt_money(nxt.get('revenueEstimated'))}"
                ),
                "critical": True,
            }
        )

    out: dict[str, Any] = {
        "section_title": "关键催化与时间窗口",
        "section_meta": "来自 SEC 8-K 申报与财报日历（确定性事件）",
        "catalysts_title": "近期催化",
    }
    if catalysts:
        out["catalysts"] = catalysts
    out["redlines_title"] = "证伪红线（待 Agent 补全）"
    # redlines → JUDGMENT
    return out


def build_footer(bundles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    sources: list[str] = []
    bp = bundles.get("backpack") or {}
    cons = bundles.get("consensus") or {}
    mkt = bundles.get("market") or {}
    secb = bundles.get("sec") or {}
    newsb = bundles.get("news") or {}
    if bp:
        sources.append(
            f"**• 行情与财务三表：**Backpack API（采样 {_sample_date(bp, 'sampled_at_utc') or 'N/A'}）。"
        )
    if cons:
        sources.append(
            f"**• 卖方一致预期与 13F：**Yahoo Finance + StockAnalysis 双源（采样 {_sample_date(cons, 'fetched_at') or 'N/A'}）。"
        )
    if mkt:
        sources.append(
            f"**• 宏观利率/情绪/期权链：**FRED · CFTC · CNN · CBOE（采样 {_sample_date(mkt, 'sampled_at_utc') or 'N/A'}）。"
        )
    if secb:
        sources.append(
            f"**• SEC 一手披露：**EDGAR 原文（CIK {secb.get('cik') or 'N/A'}，采样 {_sample_date(secb, 'fetched_at') or 'N/A'}）。"
        )
    if newsb:
        n_items = sum(
            len(_first_list((ch or {}).get("items")))
            for ch in (newsb.get("channels") or {}).values()
            if isinstance(ch, dict)
        )
        sources.append(
            f"**• 新闻与社区舆论（LLM 素材索引，未直接渲染）：**Google News / Yahoo / Reddit / StockTwits"
            f"（采样 {_sample_date(newsb, 'sampled_at_utc') or 'N/A'}，共 {n_items} 条索引，供论点/空方排雷引用）。"
        )
    return {
        "title": "数据源核验清单与专业免责声明",
        "sources": sources,
        # 免责声明为固定合规模板（非投资判断）
        "disclaimer": (
            "**免责声明：**本报告数据均采自公开市场及监管披露原文，仅供独立投资研究参考，"
            "不构成任何证券买卖要约、收益承诺或投资建议；投资有风险，决策需自担。"
        ),
    }


def build_payload(
    bundles: dict[str, dict[str, Any]], ticker: str
) -> dict[str, Any]:
    meta = build_meta(bundles, ticker)
    payload: dict[str, Any] = {"meta": meta}

    ladder = build_price_ladder(bundles, meta)
    if ladder:
        payload["price_ladder"] = ladder
    fin = build_financials(bundles)
    if fin:
        payload["financials"] = fin
    audit = build_sec_audit(bundles)
    if audit:
        payload["sec_audit"] = audit
    cons = build_consensus(bundles)
    if cons:
        payload["consensus"] = cons
        inst = build_institutional_13f(bundles)
        if inst:
            payload["institutional_13f"] = inst
    macro = build_macro_sentiment(bundles)
    if macro:
        payload["macro_sentiment"] = macro
    cats = build_catalysts(bundles)
    if cats:
        payload["catalysts_and_redlines"] = cats
    payload["footer"] = build_footer(bundles)
    # verdict / kpis / entry_strategy 为纯判断板块 → 不生成，进 partial 清单
    return payload


def build_partial(
    bundles: dict[str, dict[str, Any]], ticker: str, notes: list[str]
) -> dict[str, Any]:
    missing = [k for k in ALL_KINDS if k not in bundles and k not in OPTIONAL_KINDS]
    pending = [
        {"path": path, **spec} for path, spec in JUDGMENT_FIELDS.items()
    ]
    return {
        "ticker": ticker,
        "tool": "bridge.py",
        "usage": "由 Agent 依据 5 个 fetch bundle 补全以下字段后，与 payload 合并再过质量门。",
        "missing_bundles": missing,
        "load_notes": notes,
        "pending": pending,
    }


# ---------------------------------------------------------------------------
# hand-rolled 深度校验器（禁止第三方 jsonschema）
# ---------------------------------------------------------------------------

def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_num(
    problems: list[tuple[str, str, str]],
    value: Any,
    path: str,
    *,
    required: bool = False,
    minimum: float | None = None,
    maximum: float | None = None,
) -> None:
    """数值字段校验：拒绝带逗号字符串/NaN/Infinity，报错带字段路径。"""
    if value is None:
        if required:
            problems.append(("error", path, "missing required number"))
        return
    if isinstance(value, str):
        hint = " (comma-formatted string not allowed)" if "," in value else ""
        problems.append(("error", path, f"expected number, got str {value!r}{hint}"))
        return
    if not _is_num(value):
        problems.append(("error", path, f"expected number, got {type(value).__name__}"))
        return
    f = float(value)
    if math.isnan(f):
        problems.append(("error", path, "NaN is not allowed"))
        return
    if math.isinf(f):
        problems.append(("error", path, "Infinity is not allowed"))
        return
    if minimum is not None and f < minimum:
        problems.append(("error", path, f"{f} below minimum {minimum}"))
    if maximum is not None and f > maximum:
        problems.append(("error", path, f"{f} above maximum {maximum}"))


def _check_str(
    problems: list[tuple[str, str, str]],
    value: Any,
    path: str,
    *,
    required: bool = False,
    enum: set[str] | None = None,
    pattern: str | None = None,
) -> None:
    if value is None or value == "":
        if required:
            problems.append(("error", path, "missing required string"))
        return
    if not isinstance(value, str):
        problems.append(("error", path, f"expected string, got {type(value).__name__}"))
        return
    if enum is not None and value not in enum:
        problems.append(("error", path, f"invalid value {value!r}, expected one of {sorted(enum)}"))
    if pattern is not None and not re.match(pattern, value):
        problems.append(("error", path, f"string {value!r} does not match {pattern}"))


def _check_list(
    problems: list[tuple[str, str, str]],
    value: Any,
    path: str,
    *,
    min_len: int = 0,
    max_len: int | None = None,
    item_type: type | None = None,
) -> list[Any]:
    if value is None:
        if min_len > 0:
            problems.append(("error", path, "missing required list"))
        return []
    if not isinstance(value, list):
        problems.append(("error", path, f"expected list, got {type(value).__name__}"))
        return []
    if len(value) < min_len:
        problems.append(("error", path, f"list too short ({len(value)} < {min_len})"))
    if max_len is not None and len(value) > max_len:
        problems.append(("error", path, f"list too long ({len(value)} > {max_len})"))
    if item_type is not None:
        for i, it in enumerate(value):
            if not isinstance(it, item_type):
                problems.append(("error", f"{path}[{i}]", f"expected {item_type.__name__}"))
    return value if isinstance(value, list) else []


def _check_bool(problems, value, path, *, required=False):
    if value is None:
        if required:
            problems.append(("error", path, "missing required bool"))
        return
    if not isinstance(value, bool):
        problems.append(("error", path, f"expected bool, got {type(value).__name__}"))


def validate_payload_deep(data: Any) -> list[tuple[str, str, str]]:
    """深度结构校验，返回 [(severity, 字段路径, 信息), ...]。

    比 render_report_html.validate_payload（6 项存在性）更深：
    逐字段存在性 + 类型 + 枚举 + 数值有限性/范围，数值字段拒绝
    带逗号字符串/NaN/Infinity。依据 references/html-schema.md 声明。
    """
    problems: list[tuple[str, str, str]] = []
    if not isinstance(data, dict):
        return [("error", "$", "payload 顶层必须是 JSON object")]

    # ---- meta（必填）----
    meta = data.get("meta")
    if not isinstance(meta, dict):
        problems.append(("error", "meta", "missing required object"))
    else:
        _check_str(problems, meta.get("ticker"), "meta.ticker", required=True)
        _check_str(problems, meta.get("company_name"), "meta.company_name", required=True)
        _check_str(
            problems, meta.get("report_date"), "meta.report_date",
            required=True, pattern=r"^\d{4}-\d{2}-\d{2}$",
        )
        _check_num(problems, meta.get("current_price"), "meta.current_price", required=True)
        _check_str(problems, meta.get("exchange"), "meta.exchange")
        _check_str(problems, meta.get("cik"), "meta.cik")
        _check_str(problems, meta.get("sector"), "meta.sector")
        _check_str(problems, meta.get("thesis"), "meta.thesis")
        for i, ch in enumerate(_check_list(problems, meta.get("chips"), "meta.chips")):
            if isinstance(ch, dict):
                _check_str(problems, ch.get("text"), f"meta.chips[{i}].text")
                _check_str(
                    problems, ch.get("style"), f"meta.chips[{i}].style", enum=CHIP_STYLES
                )
        for i, pm in enumerate(_check_list(problems, meta.get("price_meta"), "meta.price_meta")):
            if isinstance(pm, dict):
                _check_str(problems, pm.get("label"), f"meta.price_meta[{i}].label")
                _check_str(problems, pm.get("value"), f"meta.price_meta[{i}].value")

    # ---- verdict（必填，判断性）----
    verdict = data.get("verdict")
    if not isinstance(verdict, dict):
        problems.append(("error", "verdict", "missing required object"))
    else:
        _check_str(
            problems, verdict.get("rating"), "verdict.rating",
            required=True, enum=RATING_ENUM,
        )
        _check_str(problems, verdict.get("rr_value"), "verdict.rr_value")
        pts = _check_list(problems, verdict.get("points"), "verdict.points")
        for i, pt in enumerate(pts):
            if isinstance(pt, dict):
                _check_str(
                    problems, pt.get("tone"), f"verdict.points[{i}].tone", enum=POINT_TONES
                )
                _check_str(problems, pt.get("text"), f"verdict.points[{i}].text")

    # ---- kpis（推荐）----
    for i, kpi in enumerate(
        _check_list(problems, data.get("kpis"), "kpis", min_len=1, max_len=6)
    ):
        if isinstance(kpi, dict):
            _check_str(problems, kpi.get("label"), f"kpis[{i}].label")
            if kpi.get("value") in (None, ""):
                problems.append(("error", f"kpis[{i}].value", "missing value"))

    # ---- price_ladder ----
    ladder = data.get("price_ladder")
    if ladder is None:
        problems.append(("warning", "price_ladder", "section absent (renderer degrades)"))
    elif not isinstance(ladder, dict):
        problems.append(("error", "price_ladder", "expected object"))
    else:
        _check_num(problems, ladder.get("current_price"), "price_ladder.current_price")
        _check_num(problems, ladder.get("high_52w"), "price_ladder.high_52w")
        bands = _check_list(
            problems, ladder.get("bands"), "price_ladder.bands", min_len=1, max_len=5
        )
        for i, b in enumerate(bands):
            if not isinstance(b, dict):
                continue
            p = f"price_ladder.bands[{i}]"
            _check_str(problems, b.get("name"), f"{p}.name")
            _check_str(problems, b.get("price_range"), f"{p}.price_range")
            _check_num(problems, b.get("min_price"), f"{p}.min_price")
            _check_num(problems, b.get("max_price"), f"{p}.max_price")
            _check_str(problems, b.get("strategy"), f"{p}.strategy")
            _check_str(
                problems, b.get("tone"), f"{p}.tone", enum=BAND_TONES
            )
        walls = _check_list(
            problems, ladder.get("oi_walls"), "price_ladder.oi_walls", max_len=100
        )
        for i, w in enumerate(walls):
            if not isinstance(w, dict):
                continue
            p = f"price_ladder.oi_walls[{i}]"
            _check_num(problems, w.get("strike"), f"{p}.strike", required=True, minimum=0)
            _check_num(problems, w.get("put_oi"), f"{p}.put_oi", minimum=0)
            _check_num(problems, w.get("call_oi"), f"{p}.call_oi", minimum=0)
            if w.get("band_index") is not None:
                _check_num(problems, w.get("band_index"), f"{p}.band_index", minimum=0, maximum=4)
            _check_str(
                problems, w.get("highlight"), f"{p}.highlight", enum=OI_HIGHLIGHTS
            )
        ots = ladder.get("options_term_structure")
        if ots is not None:
            if not isinstance(ots, dict):
                problems.append(("error", "price_ladder.options_term_structure", "expected object"))
            else:
                for i, r in enumerate(
                    _check_list(
                        problems, ots.get("rows"),
                        "price_ladder.options_term_structure.rows",
                    )
                ):
                    if isinstance(r, dict):
                        _check_str(
                            problems, r.get("expiry"),
                            f"price_ladder.options_term_structure.rows[{i}].expiry",
                        )
                        _check_str(
                            problems, r.get("atm_iv"),
                            f"price_ladder.options_term_structure.rows[{i}].atm_iv",
                        )

    # ---- entry_strategy ----
    es = data.get("entry_strategy")
    if es is None:
        problems.append(("warning", "entry_strategy", "section absent (renderer degrades)"))
    elif not isinstance(es, dict):
        problems.append(("error", "entry_strategy", "expected object"))
    else:
        tr = _check_list(
            problems, es.get("tranches"), "entry_strategy.tranches", min_len=1, max_len=3
        )
        for i, t in enumerate(tr):
            if isinstance(t, dict):
                p = f"entry_strategy.tranches[{i}]"
                _check_str(problems, t.get("label"), f"{p}.label")
                _check_str(problems, t.get("price_range"), f"{p}.price_range")
                _check_str(problems, t.get("note"), f"{p}.note")
        rb = _check_list(problems, es.get("rr_bars"), "entry_strategy.rr_bars")
        for i, b in enumerate(rb):
            if isinstance(b, dict):
                p = f"entry_strategy.rr_bars[{i}]"
                _check_str(problems, b.get("label"), f"{p}.label")
                _check_num(problems, b.get("bar_pct"), f"{p}.bar_pct", minimum=0, maximum=100)
        rc = _check_list(
            problems, es.get("risk_cells"), "entry_strategy.risk_cells", min_len=4, max_len=4
        )
        for i, c in enumerate(rc):
            if isinstance(c, dict):
                p = f"entry_strategy.risk_cells[{i}]"
                _check_str(problems, c.get("label"), f"{p}.label")
                _check_str(problems, c.get("value"), f"{p}.value")

    # ---- financials ----
    fin = data.get("financials")
    if fin is None:
        problems.append(("warning", "financials", "section absent (renderer degrades)"))
    elif not isinstance(fin, dict):
        problems.append(("error", "financials", "expected object"))
    else:
        qrm = _check_list(
            problems, fin.get("quarterly_revenue_margin"),
            "financials.quarterly_revenue_margin", min_len=1, max_len=8,
        )
        for i, q in enumerate(qrm):
            if not isinstance(q, dict):
                continue
            p = f"financials.quarterly_revenue_margin[{i}]"
            _check_str(problems, q.get("period"), f"{p}.period")
            _check_num(problems, q.get("revenue"), f"{p}.revenue", required=True)
            gm = q.get("gross_margin_pct")
            if gm is not None:
                _check_num(problems, gm, f"{p}.gross_margin_pct")
            _check_bool(problems, q.get("is_estimate"), f"{p}.is_estimate")
        cfq = _check_list(
            problems, fin.get("cashflow_quarters"), "financials.cashflow_quarters",
            min_len=1, max_len=8,
        )
        for i, q in enumerate(cfq):
            if not isinstance(q, dict):
                continue
            p = f"financials.cashflow_quarters[{i}]"
            _check_str(problems, q.get("period"), f"{p}.period")
            for k in ("ocf", "capex", "fcf"):
                _check_num(problems, q.get(k), f"{p}.{k}")
        seg = fin.get("segments")
        if seg is not None:
            items = seg.get("items") if isinstance(seg, dict) else None
            for i, it in enumerate(
                _check_list(problems, items, "financials.segments.items", min_len=1, max_len=5)
            ):
                if isinstance(it, dict):
                    p = f"financials.segments.items[{i}]"
                    _check_str(problems, it.get("name"), f"{p}.name")
                    _check_num(problems, it.get("share_pct"), f"{p}.share_pct")
        qk = fin.get("quality_kpis")
        if qk is not None and isinstance(qk, dict):
            for i, it in enumerate(
                _check_list(problems, qk.get("items"), "financials.quality_kpis.items", min_len=1)
            ):
                if isinstance(it, dict):
                    _check_str(problems, it.get("label"), f"financials.quality_kpis.items[{i}].label")
                    _check_str(problems, it.get("value"), f"financials.quality_kpis.items[{i}].value")
        peers = fin.get("peers")
        if peers is not None and isinstance(peers, dict):
            for i, r in enumerate(
                _check_list(problems, peers.get("rows"), "financials.peers.rows", min_len=1)
            ):
                if isinstance(r, dict):
                    p = f"financials.peers.rows[{i}]"
                    _check_str(problems, r.get("name"), f"{p}.name")
                    _check_str(problems, r.get("market_cap"), f"{p}.market_cap")

    # ---- sec_audit ----
    audit = data.get("sec_audit")
    if audit is None:
        problems.append(("warning", "sec_audit", "section absent (renderer degrades)"))
    elif not isinstance(audit, dict):
        problems.append(("error", "sec_audit", "expected object"))
    else:
        for i, c in enumerate(
            _check_list(problems, audit.get("cards"), "sec_audit.cards", min_len=1)
        ):
            if not isinstance(c, dict):
                continue
            p = f"sec_audit.cards[{i}]"
            _check_str(problems, c.get("title"), f"{p}.title")
            _check_str(problems, c.get("tone"), f"{p}.tone", enum=SEC_CARD_TONES)
            _check_str(problems, c.get("source_badge"), f"{p}.source_badge")
            _check_list(
                problems, c.get("bullets"), f"{p}.bullets", min_len=1, item_type=str
            )
            _check_list(problems, c.get("chips"), f"{p}.chips", item_type=str)

    # ---- consensus ----
    cons = data.get("consensus")
    if cons is None:
        problems.append(("warning", "consensus", "section absent (renderer degrades)"))
    elif not isinstance(cons, dict):
        problems.append(("error", "consensus", "expected object"))
    else:
        for k in ("current_price", "target_low", "target_median", "target_mean", "target_high"):
            _check_num(problems, cons.get(k), f"consensus.{k}")
        ratings = cons.get("ratings")
        if ratings is not None:
            if not isinstance(ratings, dict):
                problems.append(("error", "consensus.ratings", "expected object"))
            else:
                for k in ("strong_buy", "buy", "hold", "sell", "strong_sell"):
                    _check_num(problems, ratings.get(k), f"consensus.ratings.{k}", minimum=0)
        for i, a in enumerate(
            _check_list(problems, cons.get("broker_actions"), "consensus.broker_actions")
        ):
            if isinstance(a, dict):
                p = f"consensus.broker_actions[{i}]"
                _check_str(problems, a.get("date"), f"{p}.date")
                _check_str(problems, a.get("firm"), f"{p}.firm")
                _check_str(problems, a.get("rating"), f"{p}.rating")
                _check_str(problems, a.get("target"), f"{p}.target")
                _check_str(problems, a.get("upside"), f"{p}.upside")

    # ---- institutional_13f ----
    inst = data.get("institutional_13f")
    if inst is None:
        problems.append(("warning", "institutional_13f", "section absent (renderer degrades)"))
    elif not isinstance(inst, dict):
        problems.append(("error", "institutional_13f", "expected object"))
    else:
        for i, h in enumerate(
            _check_list(problems, inst.get("top_holders"), "institutional_13f.top_holders")
        ):
            if isinstance(h, dict):
                p = f"institutional_13f.top_holders[{i}]"
                _check_str(problems, h.get("name"), f"{p}.name")
                _check_str(problems, h.get("shares"), f"{p}.shares")
                _check_str(problems, h.get("value"), f"{p}.value")

    # ---- macro_sentiment ----
    macro = data.get("macro_sentiment")
    if macro is None:
        problems.append(("warning", "macro_sentiment", "section absent (renderer degrades)"))
    elif not isinstance(macro, dict):
        problems.append(("error", "macro_sentiment", "expected object"))
    else:
        for i, c in enumerate(
            _check_list(problems, macro.get("cards"), "macro_sentiment.cards")
        ):
            if isinstance(c, dict):
                p = f"macro_sentiment.cards[{i}]"
                _check_str(problems, c.get("label"), f"{p}.label")
                _check_str(problems, c.get("value"), f"{p}.value")
                _check_str(problems, c.get("desc"), f"{p}.desc")
                if c.get("card_tone") is not None:
                    _check_str(
                        problems, c.get("card_tone"), f"{p}.card_tone",
                        enum={"red", "amber", "green", "navy"},
                    )

    # ---- catalysts_and_redlines ----
    cats = data.get("catalysts_and_redlines")
    if cats is None:
        problems.append(("warning", "catalysts_and_redlines", "section absent (renderer degrades)"))
    elif not isinstance(cats, dict):
        problems.append(("error", "catalysts_and_redlines", "expected object"))
    else:
        for i, c in enumerate(
            _check_list(problems, cats.get("catalysts"), "catalysts_and_redlines.catalysts")
        ):
            if isinstance(c, dict):
                _check_str(
                    problems, c.get("date"), f"catalysts_and_redlines.catalysts[{i}].date"
                )
                _check_str(
                    problems, c.get("body"), f"catalysts_and_redlines.catalysts[{i}].body"
                )
        _check_list(
            problems, cats.get("redlines"), "catalysts_and_redlines.redlines",
            min_len=1, item_type=str,
        )

    # ---- footer ----
    footer = data.get("footer")
    if footer is None:
        problems.append(("warning", "footer", "section absent"))
    elif not isinstance(footer, dict):
        problems.append(("error", "footer", "expected object"))
    else:
        _check_str(problems, footer.get("title"), "footer.title")
        _check_list(
            problems, footer.get("sources"), "footer.sources", min_len=1, item_type=str
        )
        _check_str(problems, footer.get("disclaimer"), "footer.disclaimer")

    return problems


def _is_expected_missing(path: str) -> bool:
    """错误路径是否属于 JUDGMENT_FIELDS 待补判断字段（预期缺失）。"""
    for prefix in JUDGMENT_FIELDS:
        if path == prefix or path.startswith(prefix + ".") or path.startswith(prefix + "["):
            return True
    return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="fetch bundle → render payload 确定性桥接器（judgment-free）"
    )
    parser.add_argument("--dir", required=True, help="fetch bundle JSON 所在目录")
    parser.add_argument("--ticker", required=True, help="美股代码，如 SPCX")
    parser.add_argument("--out", help="输出 payload JSON 路径（默认 stdout）")
    parser.add_argument("--partial", help="输出待补判断字段清单 JSON 路径")
    args = parser.parse_args()

    bundle_dir = Path(args.dir)
    if not bundle_dir.is_dir():
        print(f"Error: --dir 不存在或不是目录: {bundle_dir}", file=sys.stderr)
        return 2

    ticker = args.ticker.strip().upper().replace(".US", "")
    bundles, notes = load_bundles(bundle_dir)
    payload = build_payload(bundles, ticker)
    problems = validate_payload_deep(payload)
    errors = [p for p in problems if p[0] == "error"]
    warnings = [p for p in problems if p[0] == "warning"]
    unexpected = [p for p in errors if not _is_expected_missing(p[1])]

    partial_doc = build_partial(bundles, ticker, notes)
    partial_text = json.dumps(partial_doc, ensure_ascii=False, indent=2)
    if args.partial:
        Path(args.partial).write_text(partial_text + "\n", encoding="utf-8")

    payload_text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload_text + "\n", encoding="utf-8")

    # ---- 报告 ----
    print(f"== bridge.py 映射报告（ticker={ticker}）==")
    for n in notes:
        print(f"[note] {n}")
    auto_sections = [k for k in payload if isinstance(payload.get(k), (dict, list))]
    print(f"[自动填充板块] {', '.join(auto_sections)}")
    print(f"[判断性板块/字段] 共 {len(JUDGMENT_FIELDS)} 项已登记入 partial.json，不自动生成：")
    for path in JUDGMENT_FIELDS:
        print(f"  - {path}")
    print(f"[深度校验] {len(errors)} error / {len(warnings)} warning"
          f"（其中 {len(errors) - len(unexpected)} 项为判断字段预期缺失）")
    for sev, path, msg in problems:
        tag = "预期缺失" if (sev == "error" and _is_expected_missing(path)) else sev
        print(f"  [{tag}] {path}: {msg}")
    if unexpected:
        print("[警告] 存在非预期结构错误，请检查 bundle 数据形态！", file=sys.stderr)
    if args.out:
        print(f"[输出] payload → {args.out}")
    if args.partial:
        print(f"[输出] partial → {args.partial}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
