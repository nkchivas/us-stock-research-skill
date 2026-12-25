---
name: us-stock-research
description: Conduct institutional-grade US equity fundamental research, SEC EDGAR primary-source auditing, positioning/options analysis, and generate standalone flagship HTML research reports using zero-API-key public data scripts. Use when analyzing US stocks, earnings, valuations, Form 4/8-K/10-Q/10-K filings, 13F holdings, sell-side consensus, or phased entry/exit plans. Do not use for automated trade execution, crypto/DeFi liquidity pools, or non-US filings outside SEC EDGAR.
---

# US Stock Research (`us-stock-research`)

End-to-end US equity research workflow built on a **four-layer institutional framework**, **four zero-API-key Python stdlib data scripts**, and a **single-file flagship HTML report renderer**.

## Workflow Overview

Execute in four stages when asked to research a US stock (`$TICKER`):

### 1. Collect Public Primary Data (Parallel Read-Only Scripts)

Run the four bundled stdlib scripts (zero third-party packages, no API keys required):

```bash
# 1) Snapshot, profile, klines, full financials, quality metrics, peers & SEC links
python scripts/fetch_backpack_stock.py TICKER --klines 90

# 2) Sell-side consensus target prices, rating trends, broker actions & 13F top holders
python scripts/fetch_consensus_holdings.py TICKER

# 3) SEC EDGAR primary filings: Form 4 XML (P/S/G/M/C/F/A + 10b5-1), 8-K, 10-Q/10-K notes
# Optional: export SEC_USER_AGENT="YourApp/1.0 (you@example.com)"
python scripts/fetch_sec_filings.py TICKER

# 4) Macro rates/credit (FRED), CFTC weekly COT, CNN Fear & Greed, CBOE options OI walls & IV30
python scripts/fetch_market_sentiment.py TICKER
```

For multi-ticker watchlist earnings/dividend event screening:
```bash
python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers NVDA,GOOGL,META,AMZN
```

### 2. Synthesize Across the Four Research Layers

Load [references/research-framework.md](references/research-framework.md) for the full Markdown template and rubric:

1. **Layer 1 — Hard Fundamentals & SEC Forensic Audit**: Revenue/margin trajectory, segment breakdown (from 10-Q/10-K Note), OCF/CapEx/FCF quality, dual-basis net debt (cash + short-term investments vs total debt), ROIC, SBC/buyback dilution, customer concentration, goodwill/M&A, and peer valuation comparison.
2. **Layer 2 — Revealed Positioning & Consensus**: Form 4 insider XML classification, sell-side target price spread & recent broker actions, 13F top-10 institutional ownership (noting T+45 lag), FRED rates/credit spreads, CFTC TFF futures positioning, and CBOE options IV30 / OI support & resistance walls.
3. **Layer 3 — Sentiment Divergence & Narrative Audit**: Cross-check English and Chinese financial community narratives (if web/social search is available) to spot crowded FOMO vs overlooked accounting risks.
4. **Layer 4 — Structured 4-Part Decision Card**: Core fundamental thesis, 1–3 month catalysts & thesis invalidation redlines, phased entry/exit price zones with R:R math, and an explicit verdict (`适合分批建仓` / `观望等回调` / `逢高减仓` / `回避`).

### 3. Generate Structured JSON & Flagship HTML Report

When the user wants a visual report or executive deliverable:
1. Read [references/html-schema.md](references/html-schema.md) (and optionally inspect [assets/sample_spcx_data.json](assets/sample_spcx_data.json) as a complete reference payload).
2. Populate a structured JSON file with verified figures from Stage 1–2.
3. Render a zero-CDN, single-file interactive HTML report:

```bash
python scripts/render_report_html.py path/to/ticker_data.json -o path/to/YYYY-MM-DD-TICKER-report.html --validate
```

4. Perform a basic visual/DOM sanity check when browser tooling is available (no horizontal overflow, legible SVG labels, zero broken/empty numbers).

## Non-Negotiable Guardrails

- **Zero Fabrication**: Every price, financial metric, target price, 13F figure, OI count, and macro reading must come from live script output or primary filings, tagged with sampling date and source. Mark unavailable metrics explicitly (`N/A` / not disclosed); never estimate to fill gaps (e.g., NAAIM has been paywalled since 2026 — never invent a reading).
- **Form 4 Code Discipline**: Always verify Form 4 XML `transactionCode` before calling insider activity a "sell-off". Strictly separate `P` (open-market buy) and `S` (open-market sale, noting `10b5-1` preset plans) from `G` (charitable gift), `F` (tax withholding), and `M`/`C` (exercise/conversion).
- **Dual-Basis Net Debt & Staleness Checks**: Always verify `cashAndShortTermInvestments` alongside headline net debt for cash-rich companies, and honor any CBOE CDN staleness warning emitted by `fetch_market_sentiment.py`.
- **Research Assistance Only**: All outputs are for independent research and decision support, never investment advice or automated order execution.

## References

- [references/research-framework.md](references/research-framework.md) — Complete 4-layer research framework & Markdown report template
- [references/data-sources.md](references/data-sources.md) — Zero-key public data sources, update frequencies, failover paths, and known boundaries
- [references/html-schema.md](references/html-schema.md) — Full JSON schema and inline rich-text rules for `render_report_html.py`
- [assets/sample_spcx_data.json](assets/sample_spcx_data.json) — Complete sanitized SPCX JSON sample payload
