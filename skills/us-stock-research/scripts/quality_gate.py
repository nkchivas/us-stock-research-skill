#!/usr/bin/env python3
"""渲染前质量门 (pre-render quality gate) for us-stock-research payloads.

Audit background: the renderer (render_report_html.py) crashes or silently
mis-renders when the research payload contains arithmetic contradictions
(e.g. a consensus score below the mathematically possible minimum for the
declared rating distribution, or share-count basis mismatches). This gate
recomputes every derived number before rendering.

Pure Python standard library. Python 3.10+. Importable as a module:
    from quality_gate import run_checks, load_payload
Also usable as CLI:
    python3 quality_gate.py payload.json [--warnings-as-errors] [--json]

Exit codes: 0 = all checks pass, 1 = at least one ERROR,
2 = file / JSON structure problem.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_STRUCT = 2

RATING_KEYS = ("strong_buy", "buy", "hold", "sell", "strong_sell")
DEFAULT_SCORE_MAPPING = {k: i + 1 for i, k in enumerate(RATING_KEYS)}

CONSENSUS_SCORE_TOLERANCE = 0.05
SHARE_BASIS_TOLERANCE = 0.05
RR_TOLERANCE = 0.05
QOQ_TOLERANCE_PP = 0.15
HOLDER_VALUE_TOLERANCE = 0.01
FRESHNESS_DAYS = 7

_TS_KEYS = {"sampled_at", "fetched_at", "timestamp", "as_of", "data_as_of"}
_DATE_RE = re.compile(r"(20\d\d)-(\d\d)-(\d\d)")
_NUM_RE = re.compile(r"^([+-]?[\d,]*\.?\d+)(.*)$")
_SUFFIX_MULT = {
    "k": 1e3, "m": 1e6, "b": 1e9, "t": 1e12, "万": 1e4, "亿": 1e8,
}
_SUFFIX_CHARS = set(_SUFFIX_MULT)


def _suffix_multiplier(tail):
    """First magnitude suffix char in the trailing junk (K/M/B/T/万/亿)."""
    for ch in tail:
        ch = ch.lower()
        if ch in _SUFFIX_CHARS:
            return _SUFFIX_MULT[ch]
    return 1.0


def parse_num(value):
    """Tolerant numeric parse. Returns float or None. Never raises.

    Handles thousands separators, % signs, currency symbols, N/A,
    and magnitude suffixes (K/M/B/T, 万/亿, 股). Percent sign is stripped
    (caller decides whether to treat the result as a fraction).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or s.lower() in ("n/a", "na", "none", "null", "--", "-"):
        return None
    s = s.replace(",", "").replace("$", "").replace("¥", "").strip()
    s = s.lstrip("+")
    # Trailing parenthetical like "(-8.8%)" or trailing annotation.
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    m = _NUM_RE.match(s)
    if not m:
        # Last resort: first number embedded in the string.
        m2 = re.search(r"([+-]?[\d,]*\.?\d+)", s)
        if not m2:
            return None
        return float(m2.group(1).replace(",", ""))
    num = float(m.group(1).replace(",", ""))
    return num * _suffix_multiplier(m.group(2))


def parse_pct_fraction(value):
    """Parse a percentage-ish value to a fraction (6.73% -> 0.0673)."""
    n = parse_num(value)
    if n is None:
        return None
    if isinstance(value, str) and "%" in value:
        return n / 100.0
    # Bare numbers for *_pct / pct_out style fields are already percentages
    # by convention when <= 100; fractions when < 1 are ambiguous. Treat a
    # bare number <= 1 as a fraction, otherwise as a percent value.
    if abs(n) <= 1.0:
        return n
    return n / 100.0


def parse_date(value):
    """Parse YYYY-MM-DD (or a string containing it) to date. None on failure."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    m = _DATE_RE.search(value)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


class Finding:
    __slots__ = ("check", "status", "message")

    def __init__(self, check, status, message):
        self.check = check
        self.status = status  # "PASS" | "WARN" | "ERROR"
        self.message = message

    def as_dict(self):
        return {"check": self.check, "status": self.status, "message": self.message}


def _finding(check, errors, warns, ok_msg, warn_msgs=None):
    if errors:
        return [Finding(check, "ERROR", m) for m in errors]
    if warns:
        out = [Finding(check, "WARN", m) for m in warns]
        out.append(Finding(check, "PASS", ok_msg))
        return out
    return [Finding(check, "PASS", ok_msg)]


# ---------------------------------------------------------------- check 1


def check_consensus_score(payload):
    """Recompute the consensus weighted score from the rating distribution.

    Two independent guards:
    - declared-mapping recompute: weighted mean under the declared
      score_mapping (default 1..5) must match consensus.score within 0.05;
    - arithmetic bounds: the score must lie within [min, max] achievable by
      ANY permutation of ranks 1..5 over the distribution (catches scores
      that no monotone mapping could ever produce).
    """
    check = "consensus_score"
    cons = payload.get("consensus")
    if not isinstance(cons, dict):
        return [Finding(check, "PASS", "no consensus section; skipped")]

    ratings = cons.get("ratings")
    if not isinstance(ratings, dict):
        return [Finding(check, "PASS", "no consensus.ratings; skipped")]

    counts = {}
    total = 0.0
    for key in RATING_KEYS:
        n = parse_num(ratings.get(key))
        if n is None:
            n = 0.0
        counts[key] = n
        total += n
    if total <= 0:
        return [Finding(check, "PASS", "rating distribution empty; skipped")]

    mapping = dict(DEFAULT_SCORE_MAPPING)
    sm = cons.get("score_mapping")
    if isinstance(sm, dict):
        for key in RATING_KEYS:
            v = parse_num(sm.get(key))
            if v is not None:
                mapping[key] = v

    weighted = sum(counts[k] * mapping[k] for k in RATING_KEYS) / total

    # Arithmetic bounds over ALL assignments of ranks 1..5 to categories.
    desc = sorted(counts.values(), reverse=True)
    lo = sum(c * (i + 1) for i, c in enumerate(desc)) / total
    hi = sum(c * (5 - i) for i, c in enumerate(desc)) / total

    score = parse_num(cons.get("score"))
    if score is None:
        label = ratings.get("summary_label")
        if isinstance(label, str):
            m = re.search(r"(?:综合评分|score)[:：]?\s*([0-9]+(?:\.[0-9]+)?)",
                          label, re.IGNORECASE)
            if m:
                score = float(m.group(1))
    if score is None:
        return [Finding(check, "WARN",
                        f"score not found (weighted mean under declared mapping "
                        f"would be {weighted:.3f}); recomputation skipped")]

    errors = []
    if not (lo - 1e-9 <= score <= hi + 1e-9):
        errors.append(
            f"score {score:.3f} outside arithmetic bounds [{lo:.3f}, {hi:.3f}] "
            f"for distribution {dict(counts)} under any rank 1..5 assignment")
    dev = abs(score - weighted)
    if dev > CONSENSUS_SCORE_TOLERANCE:
        errors.append(
            f"score {score:.3f} deviates {dev:.3f} from weighted mean "
            f"{weighted:.3f} under declared mapping "
            f"(tolerance {CONSENSUS_SCORE_TOLERANCE})")
    ok = (f"score {score:.3f} consistent with distribution "
          f"(weighted {weighted:.3f}, bounds [{lo:.3f}, {hi:.3f}])")
    return _finding(check, errors, [], ok)


# ---------------------------------------------------------------- check 2


def _find_price(payload):
    """Fault-tolerant multi-path price lookup."""
    meta = payload.get("meta") or {}
    p = parse_num(meta.get("current_price"))
    if p is not None:
        return p
    for item in meta.get("price_meta") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        if re.search(r"收盘|现价|price", label, re.IGNORECASE):
            v = parse_num(item.get("value"))
            if v is not None:
                return v
    for item in meta.get("price_meta") or []:
        if isinstance(item, dict):
            v = parse_num(item.get("value"))
            if v is not None and v > 0:
                return v
    return None


def _find_market_cap(payload):
    for item in payload.get("kpis") or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label", ""))
        if re.search(r"市值|market\s*cap", label, re.IGNORECASE):
            v = parse_num(item.get("value"))
            if v is not None:
                return v
    return None


def check_share_basis(payload):
    """Cross-check implied share count: 13F shares/pct_out vs market_cap/price."""
    check = "share_basis"
    holders = (payload.get("institutional_13f") or {}).get("top_holders") or []
    implied = []
    for h in holders:
        if not isinstance(h, dict):
            continue
        shares = parse_num(h.get("shares"))
        pct = parse_pct_fraction(h.get("pct_out"))
        if shares and pct and pct > 0:
            implied.append(shares / pct)
    if not implied:
        return [Finding(check, "PASS", "no usable 13F shares/pct_out pairs; skipped")]

    price = _find_price(payload)
    mcap = _find_market_cap(payload)
    if not price or not mcap:
        return [Finding(check, "PASS",
                        "market cap or price not found in kpis/price_meta; skipped")]

    implied.sort()
    median_holders = implied[len(implied) // 2]
    implied_mcap = mcap / price
    if implied_mcap <= 0 or median_holders <= 0:
        return [Finding(check, "PASS", "non-positive implied share count; skipped")]

    dev = abs(median_holders - implied_mcap) / implied_mcap
    ok = (f"13F-implied shares {median_holders/1e9:.3f}B vs mkt-cap-implied "
          f"{implied_mcap/1e9:.3f}B (dev {dev*100:.2f}%)")
    if dev <= SHARE_BASIS_TOLERANCE:
        return [Finding(check, "PASS", ok)]

    msg = (f"share basis mismatch: 13F-implied {median_holders/1e9:.3f}B vs "
           f"market-cap-implied {implied_mcap/1e9:.3f}B (dev {dev*100:.2f}% > "
           f"{SHARE_BASIS_TOLERANCE*100:.0f}%)")
    if payload.get("share_basis_note"):
        return [Finding(check, "WARN", msg + "; share_basis_note present")]
    return [Finding(check, "ERROR", msg + "; missing share_basis_note")]


# ---------------------------------------------------------------- check 3


def _cost_candidates(payload):
    costs = []
    meta = payload.get("meta") or {}
    p = parse_num(meta.get("current_price"))
    if p:
        costs.append(("current_price", p))
    entry = payload.get("entry_strategy") or {}
    badge = str(entry.get("badge") or "")
    m = re.search(r"合成成本\s*\$?\s*([\d,]+(?:\.\d+)?)", badge)
    if m:
        costs.append(("composite_cost", float(m.group(1).replace(",", ""))))
    for t in entry.get("tranches") or []:
        if not isinstance(t, dict):
            continue
        nums = re.findall(r"[\d,]+(?:\.\d+)?", str(t.get("price_range") or ""))
        nums = [float(x.replace(",", "")) for x in nums]
        if len(nums) >= 2:
            costs.append((f"tranche:{t.get('label', '?')}", (nums[0] + nums[1]) / 2))
        elif len(nums) == 1:
            costs.append((f"tranche:{t.get('label', '?')}", nums[0]))
    return costs


def _stop_target_candidates(payload):
    stops, targets = [], []
    entry = payload.get("entry_strategy") or {}
    for cell in entry.get("risk_cells") or []:
        if not isinstance(cell, dict):
            continue
        label = str(cell.get("label") or "")
        v = parse_num(cell.get("value"))
        if v is None:
            continue
        if re.search(r"止损|stop", label, re.IGNORECASE):
            stops.append((label, v))
        elif re.search(r"止盈|target|t1|t2", label, re.IGNORECASE):
            targets.append((label, v))
    return stops, targets


def check_rr(payload):
    """Recompute verdict.rr_value from cost x stop x target combinations."""
    check = "rr_recompute"
    verdict = payload.get("verdict") or {}
    raw = verdict.get("rr_value")
    if not raw:
        return [Finding(check, "PASS", "no verdict.rr_value; skipped")]
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", str(raw))
    if not m:
        return [Finding(check, "WARN", f"rr_value {raw!r} not parseable; skipped")]
    declared = float(m.group(1))

    costs = _cost_candidates(payload)
    stops, targets = _stop_target_candidates(payload)
    if not costs or not stops or not targets:
        return [Finding(check, "PASS",
                        "insufficient entry_strategy data for R:R recomputation; skipped")]

    best = None
    best_combo = None
    for cname, cost in costs:
        for sname, stop in stops:
            for tname, target in targets:
                if cost <= stop or target <= cost:
                    continue
                rr = (target - cost) / (cost - stop)
                dev = abs(rr - declared)
                if best is None or dev < best:
                    best = dev
                    best_combo = (cname, sname, tname, rr)
    if best is None:
        return [Finding(check, "WARN",
                        "no valid cost/stop/target combination (check ordering); skipped")]
    cname, sname, tname, rr = best_combo
    ok = (f"rr {declared:.2f} reproducible: {cname} x {sname} x {tname} "
          f"-> {rr:.2f} (dev {best:.3f})")
    if best <= RR_TOLERANCE:
        return [Finding(check, "PASS", ok)]

    msg = (f"rr_value {declared:.2f} not reproducible from entry_strategy "
           f"(closest: {cname} x {sname} x {tname} -> {rr:.2f}, dev {best:.3f} "
           f"> {RR_TOLERANCE})")
    note = payload.get("rr_basis_note") or verdict.get("rr_basis_note")
    if note:
        return [Finding(check, "WARN", msg + "; rr_basis_note present")]
    return [Finding(check, "ERROR", msg + "; missing rr_basis_note")]


# ---------------------------------------------------------------- check 4


def _declared_qoq(elem):
    q = parse_num(elem.get("qoq"))
    if q is not None:
        return q
    tooltip = elem.get("tooltip")
    if isinstance(tooltip, str):
        m = re.search(r"QoQ\s*([+-]?\d+(?:\.\d+)?)\s*%", tooltip, re.IGNORECASE)
        if m:
            return float(m.group(1))
    return None


def check_qoq(payload):
    """Recompute QoQ growth of quarterly revenue vs declared tooltip/qoq values."""
    check = "qoq_recompute"
    qrm = (payload.get("financials") or {}).get("quarterly_revenue_margin") or []
    if len(qrm) < 2:
        return [Finding(check, "PASS", "fewer than 2 quarters; skipped")]

    errors = []
    checked = 0
    for i in range(1, len(qrm)):
        cur, prev = qrm[i], qrm[i - 1]
        if not isinstance(cur, dict) or not isinstance(prev, dict):
            continue
        rev_c, rev_p = parse_num(cur.get("revenue")), parse_num(prev.get("revenue"))
        if not rev_c or not rev_p or rev_p == 0:
            continue
        recomputed = (rev_c / rev_p - 1.0) * 100.0
        declared = _declared_qoq(cur)
        if declared is None:
            continue
        checked += 1
        dev = abs(declared - recomputed)
        if dev > QOQ_TOLERANCE_PP:
            errors.append(
                f"{cur.get('period', f'[{i}]')}: declared QoQ {declared:+.2f}% vs "
                f"recomputed {recomputed:+.2f}% from revenue "
                f"{rev_p}->{rev_c} (dev {dev:.2f}pp > {QOQ_TOLERANCE_PP}pp)")
    if errors:
        return _finding(check, errors, [], "")
    if checked == 0:
        return [Finding(check, "PASS", "no declared QoQ values found; skipped")]
    return [Finding(check, "PASS", f"{checked} QoQ value(s) verified within "
                                   f"{QOQ_TOLERANCE_PP}pp")]


# ---------------------------------------------------------------- check 5


def check_holder_value(payload):
    """13F holder value should approximate shares x current price (1% tol)."""
    check = "holder_value"
    price = _find_price(payload)
    if not price:
        return [Finding(check, "PASS", "price not found; skipped")]
    holders = (payload.get("institutional_13f") or {}).get("top_holders") or []
    warns = []
    checked = 0
    for h in holders:
        if not isinstance(h, dict):
            continue
        shares = parse_num(h.get("shares"))
        value = parse_num(h.get("value"))
        if not shares or not value:
            continue
        checked += 1
        expected = shares * price
        if expected <= 0:
            continue
        dev = abs(value - expected) / expected
        if dev > HOLDER_VALUE_TOLERANCE:
            warns.append(
                f"{h.get('name', '?')}: value {value/1e9:.2f}B vs shares x price "
                f"{expected/1e9:.2f}B (dev {dev*100:.2f}% > "
                f"{HOLDER_VALUE_TOLERANCE*100:.0f}%)")
    if warns:
        return _finding(check, [], warns,
                        f"{checked} holder value(s) verified")
    if checked == 0:
        return [Finding(check, "PASS", "no usable holder shares/value pairs; skipped")]
    return [Finding(check, "PASS", f"{checked} holder value(s) verified within 1%")]


# ---------------------------------------------------------------- check 6


def _collect_timestamps(obj, path="", out=None):
    if out is None:
        out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            _collect_timestamps(v, f"{path}.{k}" if path else k, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _collect_timestamps(v, f"{path}[{i}]", out)
    elif isinstance(obj, str):
        key = path.rsplit(".", 1)[-1].lower()
        if key in _TS_KEYS or "采样" in obj or "sampled" in obj.lower():
            d = parse_date(obj)
            if d:
                out.append((path, d))
    return out


def check_freshness(payload):
    """meta.report_date vs any sampled/fetched timestamp in the payload."""
    check = "date_freshness"
    report_date = parse_date((payload.get("meta") or {}).get("report_date"))
    if not report_date:
        return [Finding(check, "WARN", "meta.report_date missing or unparseable")]
    stamps = [(p, d) for p, d in _collect_timestamps(payload)
              if d != report_date]
    if not stamps:
        return [Finding(check, "PASS",
                        f"report_date {report_date} (no sampled/fetched timestamp found)")]
    warns = []
    for path, d in stamps:
        delta = abs((d - report_date).days)
        if delta > FRESHNESS_DAYS:
            warns.append(
                f"{path}: {d} vs report_date {report_date} "
                f"({delta}d > {FRESHNESS_DAYS}d)")
    if warns:
        return _finding(check, [], warns, "")
    return [Finding(check, "PASS",
                    f"report_date {report_date} consistent with "
                    f"{len(stamps)} sampled timestamp(s)")]


# ---------------------------------------------------------------- runner


def check_scenarios(payload):
    """§1.5 三情景期望值表（payload 顶层 scenarios，可选字段）。

    若存在则强制：概率之和 = 100±0.5%；隐含回报可由 target_price 与现价复算
    （容差 0.5pp）；熊情景目标 < 现价 < 牛情景目标（排序 sanity）。
    不存在则 PASS 并注明未提供（framework §1.5 要求必填，门只在校验提供时介入）。
    """
    check = "scenarios"
    scenes = payload.get("scenarios")
    if not scenes:
        return [Finding(check, "PASS",
                        "no top-level scenarios field (§1.5 table not provided; "
                        "gate skips)")]
    if not isinstance(scenes, list) or not scenes:
        return [Finding(check, "ERROR", "scenarios must be a non-empty list")]
    price = _find_price(payload)
    errors, warns = [], []
    total = 0.0
    parsed = []
    for i, sc in enumerate(scenes):
        name = str(sc.get("name") or f"#{i + 1}")
        prob = parse_pct_fraction(sc.get("probability_pct"))
        if prob is None:
            errors.append(f"{name}: probability_pct unparseable "
                          f"({sc.get('probability_pct')!r})")
            continue
        total += prob
        target = parse_num(sc.get("target_price"))
        implied = parse_pct_fraction(sc.get("implied_return_pct"))
        parsed.append((name, prob, target, implied))
        if target is not None and implied is not None and price:
            recomputed = (target / price - 1.0)
            if abs(recomputed - implied) > 0.005:
                errors.append(
                    f"{name}: implied_return {implied * 100:.1f}% not "
                    f"reproducible from target {target} vs price {price} "
                    f"(recomputed {recomputed * 100:.1f}%)")
    if abs(total - 1.0) > 0.005:
        errors.append(f"probabilities sum to {total * 100:.1f}% (must be 100%)")
    names = {n.lower(): tgt for n, _p, tgt, _im in parsed}
    bull_t = next((tgt for n, tgt in names.items() if "bull" in n or "牛" in n), None)
    bear_t = next((tgt for n, tgt in names.items() if "bear" in n or "熊" in n), None)
    if bull_t is not None and bear_t is not None and price:
        if not (bear_t < price < bull_t):
            errors.append(f"scenario ordering sanity: bear target {bear_t} vs "
                          f"price {price} vs bull target {bull_t} not ordered")
    if errors:
        return _finding(check, errors, warns, "")
    return [Finding(check, "PASS",
                    f"{len(parsed)} scenario(s), probabilities sum "
                    f"{total * 100:.1f}%")]


ALL_CHECKS = (
    check_consensus_score,
    check_share_basis,
    check_rr,
    check_qoq,
    check_holder_value,
    check_freshness,
    check_scenarios,
)


def run_checks(payload, warnings_as_errors=False):
    """Run all checks. Returns list of Finding (status adjusted for --warnings-as-errors)."""
    findings = []
    for fn in ALL_CHECKS:
        try:
            findings.extend(fn(payload))
        except Exception as exc:  # gate must never crash on bad data
            findings.append(Finding(fn.__name__, "ERROR",
                                    f"check crashed (treated as error): {exc!r}"))
    if warnings_as_errors:
        for f in findings:
            if f.status == "WARN":
                f.status = "ERROR"
    return findings


def summarize(findings):
    n_err = sum(1 for f in findings if f.status == "ERROR")
    n_warn = sum(1 for f in findings if f.status == "WARN")
    n_pass = sum(1 for f in findings if f.status == "PASS")
    return {"pass": n_pass, "warn": n_warn, "error": n_err}


def load_payload(path):
    """Load payload JSON. Raises ValueError with a user-facing message."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise ValueError(f"file not found: {path}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}")
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}")
    if not isinstance(data, dict):
        raise ValueError("payload root must be a JSON object")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Pre-render quality gate for us-stock-research payloads.")
    parser.add_argument("payload", help="path to payload JSON")
    parser.add_argument("--warnings-as-errors", action="store_true",
                        help="treat WARN findings as ERROR (affects exit code)")
    parser.add_argument("--json", action="store_true",
                        help="print the full report as JSON")
    args = parser.parse_args(argv)

    try:
        payload = load_payload(args.payload)
    except ValueError as exc:
        print(f"ERROR structure: {exc}", file=sys.stderr)
        return EXIT_STRUCT

    findings = run_checks(payload, warnings_as_errors=args.warnings_as_errors)
    summary = summarize(findings)

    if args.json:
        report = {
            "payload": args.payload,
            "summary": summary,
            "exit_code": EXIT_ERROR if summary["error"] else EXIT_OK,
            "findings": [f.as_dict() for f in findings],
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print(f"{f.status:5s} {f.check:16s} {f.message}")
        print(f"-- {summary['pass']} passed, {summary['warn']} warning(s), "
              f"{summary['error']} error(s) --")

    return EXIT_ERROR if summary["error"] else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
