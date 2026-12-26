#!/usr/bin/env python3
"""
SEC companyfacts 与 Backpack bundle 财务数据对账脚本（纯标准库）

对比字段：营收 / 净利润 / 总资产 / 总负债 / 股东权益 / 经营现金流 (OCF) / 资本开支 (CapEx)。

对账规则：
- 期别对齐：以 SEC facts 条目为轴，按 end date（存量/流量均为期末日）匹配 Backpack 报表行
  （income_quarter / balance_sheet / cash_flow 中的同 date 行）；匹配不到记 SKIP，不算错误。
- 容差分档（以 SEC 为基准，|SEC - Backpack(折算)| / |SEC|）：
  <= 2% -> PASS；2% < diff <= 5% -> WARN；> 5% -> ERROR。
- 数量级自动缩放：SEC companyfacts 单位为美元；Backpack 报表字段常见百万美元口径。
  检测逻辑：先取两边绝对值的十进制数量级（floor(log10)），
  数量级差 < 2 视为同单位（倍率 1.0）；
  否则在候选倍率 {1e-6, 1e-3, 1.0, 1e3, 1e6} 中选取使相对偏差最小者作为折算倍率，
  比较时使用 Backpack 原始值 * 倍率，倍率随每行结果输出（scale_factor）便于审计。

输出：stdout 对比表 + 可选 JSON 报告（--json）。
退出码：0 = 无 ERROR；1 = 存在 ERROR（WARN/SKIP 不影响退出码）。

用法：
  python scripts/reconcile_financials.py --sec sec_facts.json --backpack backpack.json
  python scripts/reconcile_financials.py --sec sec_facts.json --backpack backpack.json --json report.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PASS_THRESHOLD = 2.0
WARN_THRESHOLD = 5.0
# 常见单位差：千 / 百万（亦兼容十亿级与原始美元混用）
MAGNITUDE_SCALES = (1e-6, 1e-3, 1.0, 1e3, 1e6)

# (对齐指标, SEC facts 键前缀, Backpack 数据键, Backpack 字段候选)
METRIC_SPECS: list[tuple[str, str, str, list[str]]] = [
    ("revenue", "revenue", "income_quarter", ["revenue", "totalRevenue", "revenues"]),
    ("net_income", "net_income", "income_quarter", ["netIncome", "netIncomeLoss"]),
    ("total_assets", "assets", "balance_sheet", ["totalAssets"]),
    ("total_liabilities", "liabilities", "balance_sheet", ["totalLiabilities", "totalLiab"]),
    (
        "stockholders_equity",
        "stockholders_equity",
        "balance_sheet",
        ["totalStockholdersEquity", "stockholdersEquity", "stockholderEquity", "totalEquity"],
    ),
    ("ocf", "ocf", "cash_flow", ["operatingCashFlow", "netCashProvidedByUsedInOperatingActivities"]),
    ("capex", "capex", "cash_flow", ["capitalExpenditure", "capex", "paymentsToAcquirePPandE"]),
]


def detect_scale(sec_val: float, bp_val: float) -> float:
    """数量级检测：返回 Backpack 值应乘以的倍率。

    检测逻辑：
    1. 任一边为 0 -> 无法判断数量级，返回 1.0。
    2. 两边绝对值数量级差（floor(log10) 之差的绝对值）< 2 -> 视为同单位，返回 1.0，
       避免 3% 这类正常偏差被误判为量级差。
    3. 否则在候选倍率 {1e-6, 1e-3, 1, 1e3, 1e6} 中选择使 |SEC - BP*scale| / |SEC|
       最小的一个（SEC 美元 vs Backpack 百万美元时命中 1e6）。
    """
    a, b = abs(sec_val), abs(bp_val)
    if a == 0.0 or b == 0.0:
        return 1.0
    mag_gap = abs(math.floor(math.log10(a)) - math.floor(math.log10(b)))
    if mag_gap < 2:
        return 1.0
    return min(MAGNITUDE_SCALES, key=lambda s: abs(a - b * s) / a)


def classify_diff(diff_pct: float) -> str:
    if diff_pct <= PASS_THRESHOLD:
        return "PASS"
    if diff_pct <= WARN_THRESHOLD:
        return "WARN"
    return "ERROR"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _bp_field_value(row: dict[str, Any], candidates: list[str]) -> float | None:
    for field in candidates:
        v = _to_float(row.get(field))
        if v is not None:
            return v
    return None


def _bp_rows_by_date(bundle: dict[str, Any], data_key: str) -> dict[str, dict[str, Any]]:
    data = bundle.get("data") if isinstance(bundle.get("data"), dict) else {}
    rows = data.get(data_key)
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict):
            d = str(row.get("date") or "")[:10]
            if d:
                out[d] = row
    return out


def compare_bundles(sec_bundle: dict[str, Any], bp_bundle: dict[str, Any]) -> dict[str, Any]:
    """执行对账，返回结构化报告（不含退出码）。"""
    period_annual = bp_bundle.get("statement_period") == "annual"
    suffix = "a" if period_annual else "q"
    sec_facts = sec_bundle.get("facts") if isinstance(sec_bundle.get("facts"), dict) else {}

    comparisons: list[dict[str, Any]] = []
    for metric, sec_key, bp_data_key, bp_fields in METRIC_SPECS:
        sec_series = sec_facts.get(f"{sec_key}_{suffix}")
        if not isinstance(sec_series, list) or not sec_series:
            comparisons.append(
                {
                    "metric": metric,
                    "end": None,
                    "status": "SKIP",
                    "reason": f"SEC facts 缺少 {sec_key}_{suffix} 序列",
                }
            )
            continue
        bp_index = _bp_rows_by_date(bp_bundle, bp_data_key)
        for entry in sec_series:
            end = str(entry.get("end") or "")[:10]
            sec_raw = entry.get("val")
            sec_val = _to_float(sec_raw)
            row: dict[str, Any] = {
                "metric": metric,
                "end": end,
                "sec_val": sec_val,
                "sec_filed": entry.get("filed"),
                "sec_form": entry.get("form"),
            }
            if sec_val is None:
                comparisons.append({**row, "status": "SKIP", "reason": "SEC 值为空"})
                continue
            bp_row = bp_index.get(end)
            if bp_row is None:
                comparisons.append({**row, "status": "SKIP", "reason": f"Backpack 无 {end} 期别行"})
                continue
            bp_val = _bp_field_value(bp_row, bp_fields)
            if bp_val is None:
                comparisons.append({**row, "status": "SKIP", "reason": "Backpack 行缺少可比字段"})
                continue
            scale = detect_scale(sec_val, bp_val)
            bp_scaled = bp_val * scale
            denom = abs(sec_val)
            if denom == 0.0:
                diff_pct = 0.0 if bp_scaled == 0.0 else float("inf")
            else:
                diff_pct = abs(sec_val - bp_scaled) / denom * 100.0
            status = "ERROR" if diff_pct == float("inf") else classify_diff(diff_pct)
            comparisons.append(
                {
                    **row,
                    "bp_val_raw": bp_val,
                    "scale_factor": scale,
                    "bp_val_scaled": bp_scaled,
                    "diff_pct": round(diff_pct, 4) if diff_pct != float("inf") else None,
                    "status": status,
                }
            )

    summary = {"PASS": 0, "WARN": 0, "ERROR": 0, "SKIP": 0}
    for c in comparisons:
        summary[c["status"]] = summary.get(c["status"], 0) + 1
    return {
        "ok": summary.get("ERROR", 0) == 0,
        "ticker": sec_bundle.get("ticker") or bp_bundle.get("ticker"),
        "period_kind": "annual" if period_annual else "quarter",
        "sec_sampled_at_utc": sec_bundle.get("sampled_at_utc"),
        "backpack_sampled_at_utc": bp_bundle.get("sampled_at_utc"),
        "summary": summary,
        "comparisons": comparisons,
    }


def _fmt_num(val: Any) -> str:
    if val is None:
        return "N/A"
    try:
        v = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(v) >= 1e9:
        return f"{v / 1e9:.2f}B"
    if abs(v) >= 1e6:
        return f"{v / 1e6:.2f}M"
    if abs(v) >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:,.2f}"


def render_table(report: dict[str, Any]) -> str:
    lines = [
        f"# {report.get('ticker') or 'UNKNOWN'} SEC vs Backpack 财务对账（{report['period_kind']}）",
        f"- SEC 采样 (UTC)：{report.get('sec_sampled_at_utc') or 'N/A'} ｜ "
        f"Backpack 采样 (UTC)：{report.get('backpack_sampled_at_utc') or 'N/A'}",
        f"- 汇总：PASS {report['summary'].get('PASS', 0)} ｜ WARN {report['summary'].get('WARN', 0)} ｜ "
        f"ERROR {report['summary'].get('ERROR', 0)} ｜ SKIP {report['summary'].get('SKIP', 0)}",
        "",
    ]
    header = f"{'指标':<20} {'期别(end)':<12} {'SEC':>14} {'Backpack(原始)':>16} {'倍率':>8} {'Backpack(折算)':>16} {'偏差%':>8}  结论 / 原因"
    lines.append(header)
    lines.append("-" * len(header))
    for c in report["comparisons"]:
        metric = c["metric"]
        end = c.get("end") or "-"
        if c["status"] == "SKIP":
            reason = c.get("reason", "")
            lines.append(f"{metric:<20} {end:<12} {'N/A':>14} {'N/A':>16} {'':>8} {'N/A':>16} {'':>8}  SKIP  {reason}")
            continue
        scale = c.get("scale_factor")
        scale_s = f"x{scale:g}" if scale != 1.0 else "=1"
        diff_s = "inf" if c.get("diff_pct") is None else f"{c['diff_pct']:.2f}"
        lines.append(
            f"{metric:<20} {end:<12} {_fmt_num(c.get('sec_val')):>14} {_fmt_num(c.get('bp_val_raw')):>16} "
            f"{scale_s:>8} {_fmt_num(c.get('bp_val_scaled')):>16} {diff_s:>8}  {c['status']}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="SEC companyfacts 与 Backpack bundle 财务数据对账（营收/净利/资产/负债/权益/OCF/CapEx）"
    )
    parser.add_argument("--sec", required=True, help="fetch_sec_facts.py 输出的 JSON bundle 路径")
    parser.add_argument("--backpack", required=True, help="fetch_backpack_stock.py 输出的 JSON bundle 路径")
    parser.add_argument("--json", default=None, help="可选：将 JSON 对账报告写入文件")
    args = parser.parse_args(argv)

    with open(args.sec, "r", encoding="utf-8") as fh:
        sec_bundle = json.load(fh)
    with open(args.backpack, "r", encoding="utf-8") as fh:
        bp_bundle = json.load(fh)

    report = compare_bundles(sec_bundle, bp_bundle)
    print(render_table(report))

    if args.json:
        out_dir = os.path.dirname(os.path.abspath(args.json))
        os.makedirs(out_dir, exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
