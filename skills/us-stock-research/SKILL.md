---
name: us-stock-research
description: Conduct institutional-grade US equity fundamental research, SEC EDGAR primary-source auditing, positioning/options analysis, bilingual news and Reddit sentiment aggregation, and generate standalone flagship HTML research reports using zero-API-key public data scripts. Use when analyzing US stocks, earnings, valuations, Form 4/8-K/10-Q/10-K filings, 13F holdings, sell-side consensus, media/community sentiment, or phased entry/exit plans. Do not use for automated trade execution, crypto/DeFi liquidity pools, or non-US filings outside SEC EDGAR.
---

# US Stock Research (`us-stock-research`)

End-to-end US equity research workflow built on a **four-layer institutional framework**, **five zero-API-key Python stdlib data scripts**, and a **single-file flagship HTML report renderer**.

## Workflow Overview

Execute in four stages when asked to research a US stock (`$TICKER`):

### 1. Collect Public Primary Data (Parallel Read-Only Scripts)

Run the five bundled stdlib scripts (zero third-party packages, no API keys required):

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

# 5) Bilingual news (Google News EN / EN Bear-Risk / ZH, Yahoo Finance News) & Reddit/StockTwits retail buzz
python scripts/fetch_news_sentiment.py TICKER --company "CompanyName" --cn-name "中文简称" --days 30 --limit 8
```

For multi-ticker watchlist earnings/dividend event screening:
```bash
python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers NVDA,GOOGL,META,AMZN
```

### 1.5 Anchor Financials to SEC Official & Reconcile

Backpack `/wapi` is an unofficial frontend API (no SLA). For load-bearing financial figures, anchor to the SEC companyfacts official API and auto-reconcile against Backpack:

```bash
# SEC XBRL companyfacts (official, free, no key; compliant User-Agent required)
python scripts/fetch_sec_facts.py TICKER --out sec_facts.json

# Auto-reconciliation: SEC (baseline) vs Backpack, tolerance 2%/5%
python scripts/reconcile_financials.py --sec sec_facts.json --backpack backpack_bundle.json
```

Any `ERROR`-level reconciliation divergence (>5%) must be surfaced in the report's limitations section; `WARN` (2–5%) should be noted.

### 2. Synthesize Across the Four Research Layers

Load [references/research-framework.md](references/research-framework.md) for the full Markdown template, search query recipes, and rubric:

1. **Layer 1 — Hard Fundamentals & SEC Forensic Audit**: Revenue/margin trajectory, segment breakdown (from 10-Q/10-K Note), OCF/CapEx/FCF quality, dual-basis net debt (cash + short-term investments vs total debt), ROIC, SBC/buyback dilution, customer concentration, goodwill/M&A, peer valuation comparison, and the §1.5 valuation anchor (target-multiple derivation + bull/base/bear scenario expected value — required, technical price zones are NOT valuation support).
2. **Layer 2 — Revealed Positioning & Consensus**: Form 4 insider XML classification, sell-side target price spread & recent broker actions, 13F top-10 institutional ownership (noting T+45 lag), FRED rates/credit spreads, CFTC TFF futures positioning, and CBOE options IV30 / OI support & resistance walls.
3. **Layer 3 — Bilingual Sentiment & Divergence Filter (Three-Tier Search Path)**:
   - **Tier 1 (Zero-Config Script Baseline — always run)**: Use `fetch_news_sentiment.py` (Google News EN general + EN bear/risk critic audit + ZH-CN/ZH-TW media + Yahoo Finance News + Reddit direct/ApeWisdom buzz + StockTwits retail pulse) alongside Backpack news headlines from `fetch_backpack_stock.py`.
   - **Tier 2 (Host Agent WebSearch / Browser Expansion — recommended when available)**: Expand with the host agent's built-in `WebSearch` or browser using the standard English bull, English bear/short/lawsuit/downgrade, Chinese financial community, and `site:reddit.com` query templates in [references/research-framework.md](references/research-framework.md) (especially useful if Reddit direct JSON/RSS returns HTTP 403/429 on a cloud/proxy IP).
   - **Tier 3 (Optional Social Plugin)**: If the user's environment has an X/Twitter plugin or social search integration configured, optionally sample real-time FinTwit discussions with original post URLs; never require it.
   - **Divergence Diagnosis**: Explicitly classify into **Crowded FOMO / Overheated** (do not chase), **Golden Expectation Gap** (fundamentals improving while retail remains pessimistic or anchored to stale bears), or **Neutral / Aligned**, and highlight any SEC-footnote risks ignored by mainstream headlines.
4. **Layer 4 — Structured 4-Part Decision Card**: Core fundamental thesis, 1–3 month catalysts & thesis invalidation redlines, phased entry/exit price zones with R:R math, and an explicit verdict (`适合分批建仓` / `观望等回调` / `逢高减仓` / `回避`).

### 3. Generate Structured JSON & Flagship HTML Report

When the user wants a visual report or executive deliverable:
1. Read [references/html-schema.md](references/html-schema.md) (and optionally inspect [assets/sample_spcx_data.json](assets/sample_spcx_data.json) as a complete reference payload).
2. Populate a structured JSON file with verified figures from Stage 1–2. Prefer deterministic assembly over hand-mapping:
   ```bash
   # Deterministic fetch-bundle → render-payload skeleton (judgment fields left for the agent)
   python scripts/bridge.py --dir ./bundles --ticker TICKER --out payload.json --partial partial.json
   ```
3. Run the consistency gate and fix/annotate every failure:
   ```bash
   python scripts/quality_gate.py payload.json
   ```
4. Render a zero-CDN, single-file interactive HTML report:

```bash
python scripts/render_report_html.py path/to/ticker_data.json -o path/to/YYYY-MM-DD-TICKER-report.html --validate
```

5. Perform a basic visual/DOM sanity check when browser tooling is available (no horizontal overflow, legible SVG labels, zero broken/empty numbers).

## Non-Negotiable Guardrails

- **Zero Fabrication**: Every price, financial metric, target price, 13F figure, OI count, news item, and community buzz reading must come from live script output, primary filings, or verified web search results, tagged with sampling date and source. Mark unavailable or rate-limited channels explicitly (`N/A` / degraded); never estimate to fill gaps (e.g., NAAIM has been paywalled since 2026 — never invent a reading).
- **Form 4 Code Discipline**: Always verify Form 4 XML `transactionCode` before calling insider activity a "sell-off". Strictly separate `P` (open-market buy) and `S` (open-market sale, noting `10b5-1` preset plans) from `G` (charitable gift), `F` (tax withholding), and `M`/`C` (exercise/conversion).
- **Dual-Basis Net Debt & Staleness Checks**: Always verify `cashAndShortTermInvestments` alongside headline net debt for cash-rich companies, and honor any CBOE CDN staleness warning emitted by `fetch_market_sentiment.py`.
- **News vs Primary Fact Separation**: Treat media headlines, Reddit threads, and StockTwits streams strictly as Layer 3 narrative/temperature samples — never override audited SEC 10-Q/10-K numbers with unverified social commentary.
- **Research Assistance Only**: All outputs are for independent research and decision support, never investment advice or automated order execution.
- **Fictional-Scenario Marking**: Any hypothetical/demo payload (e.g., the SPCX sample) must carry `meta.fictional: true` and the rendered HTML must display a visible "示例数据 / Sample data" banner; never let a fictional report read as real market data.
- **Consistency Gate**: Before rendering, run `python scripts/quality_gate.py payload.json` — a failing gate (unreproducible consensus score, share-count basis mismatch >5%, unreproducible R:R, recomputed QoQ drift >0.15pp) must be fixed or explicitly annotated, never ignored.

## References

- [references/research-framework.md](references/research-framework.md) — Complete 4-layer research framework, Layer 3 search query recipes & Markdown template
- [references/data-sources.md](references/data-sources.md) — Five zero-key data scripts, public endpoints, update frequencies, failover paths, and known boundaries
- [references/html-schema.md](references/html-schema.md) — Full JSON schema and inline rich-text rules for `render_report_html.py`
- [assets/sample_spcx_data.json](assets/sample_spcx_data.json) — Complete **fictional demo** payload (hypothetical SPCX scenario; not real market data)
