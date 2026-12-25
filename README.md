# US Stock Research Skill (`us-stock-research`)

> **Institutional-Grade US Equity Fundamental Research Methodology + Four Zero-API-Key Public Data Scripts + Standalone Flagship HTML Report Generator**  
> **美股机构级四层投研方法论 × 四件套免 API Key 公开数据脚本 × 单文件大画幅金融期刊 HTML 研报生成器**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-1F7A47.svg)](#zero-api-key-data-scripts)

---

## Highlights / 核心亮点

- **Zero API Keys, Zero Third-Party Packages（零 API Key、零第三方依赖）**：全部 4 个数据脚本与 HTML 研报渲染器仅依赖 Python 标准库，开箱即用、纯只读公开 GET 请求，各源独立容错降级。
- **Four-Layer Institutional Framework（四层投研闭环）**：
  1. **硬基本面与 SEC 原文审计**：完整三表、双口径净负债（含短期投资）、OCF/CapEx/FCF 质量、ROIC、SBC/回购稀释、同业估值对比，外加 SEC 10-Q/10-K 六大核心附注与 8-K 扫描；
  2. **真金白银仓位与一致预期**：Form 4 原文 XML 精准区分 `P/S/G/M/C/F/A` 与 `10b5-1`（避免把高管慈善捐赠误判为抛售）、卖方目标价与大行评级动态、13F 前十大机构持仓、FRED 利率/信用利差、CFTC 每周 COT 期货仓位、CBOE 个股期权链 OI 墙与 IV30；
  3. **海内外舆论温度与背离过滤**：强制寻找反方/批判性观点，识别 FOMO 拥挤区与被市场忽视的财报附注预期差；
  4. **结构化四件套决策卡**：基本面核心逻辑、1–3 个月催化与证伪红线、5 档价格带与分批建仓盈亏比测算、明确评级（`适合分批建仓 / 观望等回调 / 逢高减仓 / 回避`）。
- **Flagship Single-File HTML Report Renderer（大画幅金融期刊 HTML 生成器）**：
  - `1260px` 宽主容器、温润纸感底色 + 深墨蓝/黄铜金金融期刊视觉系统、零外部 CDN、顶部实时阅读进度条、ScrollSpy 目录、一键打印/另存 PDF、桌面（`1440px`）与手机（`390px`）双端适配；
  - **4 张全动态原生 SVG 图表**（由 JSON 动态计算坐标与防碰撞排布，支持任意美股标的与缺省板块优雅降级）：
    1. 5 档价格区位 × CBOE 期权 OI 铁墙图（含悬停 Tooltip）；
    2. 季度营收增长 + 毛利率双轴曲线图（预期柱自带斜线与纯白圆角衬底）；
    3. OCF / CapEx / FCF 现金流剪刀差图（同时兼容正 FCF 与负 FCF 标的）；
    4. 卖方目标价共识刻度（极端高目标自动断轴）+ 机构评级分布条。

---

## Repository Structure / 仓库结构

```text
us-stock-research-skill/
├── README.md
├── LICENSE
├── .gitignore
├── skills/
│   └── us-stock-research/
│       ├── SKILL.md                         # Standard Agent Skill entry point
│       ├── agents/
│       │   └── openai.yaml                  # Agent UI metadata
│       ├── scripts/
│       │   ├── fetch_backpack_stock.py      # Quotes, klines, 3 statements, quality metrics, peers & event calendar
│       │   ├── fetch_consensus_holdings.py  # Sell-side targets, ratings & 13F top holders (Yahoo/StockAnalysis/Finviz)
│       │   ├── fetch_sec_filings.py         # SEC EDGAR Form 4 XML, 8-K & 10-Q/10-K 6-theme note extraction
│       │   ├── fetch_market_sentiment.py    # FRED macro, CFTC COT, CNN Fear & Greed, CBOE options OI walls & IV30
│       │   └── render_report_html.py        # JSON -> standalone flagship financial journal HTML report
│       ├── references/
│       │   ├── research-framework.md        # Complete 4-layer research framework & Markdown template
│       │   ├── data-sources.md              # Public data sources manual, update cadences & boundaries
│       │   └── html-schema.md               # Full JSON schema for render_report_html.py
│       └── assets/
│           └── sample_spcx_data.json        # Sanitized pure-fundamental SPCX sample payload
└── examples/
    └── spcx-fundamental-report-sample.html  # Rendered directly from assets/sample_spcx_data.json
```

---

## Installation / 安装方式

Compatible with standard Agent Skill runtimes (Cindy, Codex, Claude Code, OpenClaw, etc.):

```bash
# Clone locally
git clone <your-repo-url>
cd us-stock-research-skill

# Option A: Copy or symlink into your Agent skills directory
cp -r skills/us-stock-research ~/.agents/skills/us-stock-research
# or for Claude Code:
cp -r skills/us-stock-research ~/.claude/skills/us-stock-research
```

### Optional SEC EDGAR User-Agent Setup / 配置 SEC 合规请求头（推荐）

SEC EDGAR requests a descriptive `User-Agent` containing an app name and contact email:

```bash
export SEC_USER_AGENT="MyResearchApp/1.0 (research@example.com)"
```

---

## Zero-API-Key Data Scripts / 四件套公开数据源与 CLI 示例

| Script | Free Public Data Sources | Key Outputs |
| :--- | :--- | :--- |
| `fetch_backpack_stock.py` | Backpack Exchange & Public Stock API | Snapshot, profile, external OHLCV klines, valuation, earnings forecast, full 3 financial statements, dual-basis net debt, ROIC/SBC/CCC, peers & watchlist earnings/dividend calendar |
| `fetch_consensus_holdings.py` | Yahoo Finance `quoteSummary` + StockAnalysis + Finviz | Analyst mean/median/high/low targets, 4-month rating trend, recent Wall Street broker actions, 13F top-10 institutional holders & top-5 funds |
| `fetch_sec_filings.py` | SEC EDGAR (`data.sec.gov` & `www.sec.gov`) | CIK lookup, Form 4 raw XML code breakdown (`P/S/G/M/C/F/A` + `10b5-1`), recent 8-K summaries, latest 10-Q/10-K 6-theme note extracts |
| `fetch_market_sentiment.py` | FRED CSV, CFTC TFF COT, CNN Fear & Greed, CBOE Delayed Quotes/Options | 10Y Treasury, HY OAS, VIX, NFCI, Asset Manager & Leveraged Funds futures positioning, total/equity Put-Call, stock IV30 & Call/Put OI walls |

### Quick CLI Usage / 命令行快速实测

```bash
cd skills/us-stock-research

# 1. Fundamentals, 90-day external klines, 3 statements & quality metrics
python scripts/fetch_backpack_stock.py NVDA --klines 90

# 2. Sell-side consensus target prices & 13F top 10 institutions
python scripts/fetch_consensus_holdings.py NVDA

# 3. SEC EDGAR Form 4 XML + 8-K + 10-Q/10-K 6-theme notes
python scripts/fetch_sec_filings.py NVDA --form4-limit 8 --8k-limit 6

# 4. Macro rates/credit + CFTC COT + CNN + CBOE options chain OI walls
python scripts/fetch_market_sentiment.py NVDA

# 5. Watchlist batch earnings & ex-dividend calendar screening
python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers NVDA,GOOGL,META,AMZN,MSFT

# 6. Render a flagship single-file HTML research report from structured JSON
python scripts/render_report_html.py assets/sample_spcx_data.json -o ../../examples/spcx-fundamental-report-sample.html --validate
```

All data scripts also support `--json` for structured machine consumption.

---

## Example Report Preview / 示例研报预览

Open [`examples/spcx-fundamental-report-sample.html`](examples/spcx-fundamental-report-sample.html) directly in any browser (zero build step, zero external assets).  
It is deterministically generated from [`skills/us-stock-research/assets/sample_spcx_data.json`](skills/us-stock-research/assets/sample_spcx_data.json) using `render_report_html.py`.

---

## Disclaimer / 免责声明

This repository and all generated reports are strictly for **independent investment research and educational methodology sharing**. Nothing herein constitutes investment advice, a solicitation to buy or sell any security, or automated trading instructions. All public market and regulatory data carry inherent reporting delays (e.g., 13F T+45 lag, CFTC weekly lag, CBOE 15-min delayed quotes); always verify material figures directly against official SEC filings before making financial decisions.

Licensed under the [MIT License](LICENSE).
