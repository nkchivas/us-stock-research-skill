# US Stock Research Skill (`us-stock-research`)

> **Institutional-Grade US Equity Fundamental Research Methodology × 11 Free Public Data Sources (Zero API Keys) × Flagship Single-File HTML Report Generator**  
> **美股机构级四层投研方法论 × 13 个免费公开数据源（零 API Key，按法定源/行情源/社区情绪源分档） × 单文件大画幅金融期刊 HTML 研报生成器**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-1F7A47.svg)](#zero-api-key-data-scripts--命令行快速实测)
[![Powered by Backpack Data](https://img.shields.io/badge/Core%20Data-Backpack%20Exchange-0B2545.svg)](https://backpack.exchange/join/mpolaris)

---

## Special Thanks & Core Data Partner / 核心数据源致谢 · Backpack Exchange

> **本项目得以实现「零 API Key、零付费终端即可拉取完整美股财务三表与机构级指标」，最核心的基石来自 [Backpack Exchange](https://backpack.exchange/join/mpolaris) 免费开放的高质量美股数据接口。**
>
> ⚠️ **披露 / Disclosure**：以上致谢与注册链接为 Backpack **返佣推荐链接**（`/join/mpolaris`），作者可能获得返佣；下方数据源表中的官网链接均为裸域名，不受此影响。核心财务数据建议以 SEC 原文为最终锚（本 skill 已内置 `fetch_sec_facts.py` + `reconcile_financials.py` 自动对账）。
>
> 特别感谢 **Backpack** 为社区免费提供覆盖 6,000+ 只美股的实时参考价快照、外部历史 OHLCV K 线、华尔街财报一致预期与 Beat/Miss 历史、季/年完整三大财务报表（利润表 / 61 字段资产负债表 / 47 字段现金流量表）、60+ 深度比率与 ROIC/EV/SBC/CCC 机构级质量指标，以及全市场财报/除息日历——让个人投资者与开源 AI Agent 也能拥有媲美专业终端的数据底盘。
>
> 如果这套投研 Skill 对你有帮助，欢迎通过我的推荐链接注册体验 Backpack，支持开源维护：  
> 👉 **[注册体验 Backpack Exchange → `https://backpack.exchange/join/mpolaris`](https://backpack.exchange/join/mpolaris)**
>
> *Special thanks to **[Backpack Exchange](https://backpack.exchange/join/mpolaris)** for freely providing comprehensive US equity fundamentals, 3 financial statements, consensus earnings forecasts, quality metrics, and market calendars without requiring paid API keys. If you find this skill useful, consider signing up via my referral link above.*

---

## Live Report Showcase / 旗舰研报实机渲染预览

> **One command (`JSON -> HTML`), zero external CDNs, publication-grade desktop & mobile visual report** — below is a real rendered preview from [`examples/spcx-fundamental-report-sample.html`](examples/spcx-fundamental-report-sample.html) (see [all 3 full-section previews below](#example-report-preview--示例研报预览)):

![Flagship Report Cover & 5-Band CBOE Options OI Walls](docs/screenshots/01-hero-oi-walls.png)

*金融期刊刊头决策仪 × 5 档价格区位 × CBOE 全周期期权 OI 铁墙全景图 / Editorial Cover Verdict Panel & Dynamic 5-Band Price Zones × CBOE Options OI Walls*

---

## Why This Skill? / 为什么选择这套方案？（核心优势）

相比“直接让大模型凭训练记忆写分析”或“动辄数千美元/年的传统机构付费终端”，本方案具有 5 大结构性优势：

| 对比维度 | 传统纯提示词 AI 研报 | 传统机构付费终端 | **本方案 (`us-stock-research`)** |
| :--- | :--- | :--- | :--- |
| **数据真实性** | 易产生财报数字幻觉、数据陈旧 | 极高，但封闭难以直接喂给 Agent | **先实采、后分析**：5 脚本并发拉取 13 个免费公开源，每个数字标注采样日与出处 |
| **使用成本与门槛** | 低，但质量不稳定 | 昂贵（`$2,000–$24,000+/年`） | **完全免费、零 API Key、零第三方依赖**（纯 Python 3.10+ 标准库，clone 即跑） |
| **排雷穿透深度** | 只看新闻摘要与表层 PE | 需人工翻阅几十页 PDF | **直穿 SEC EDGAR 原文**：Form 4 XML 精准识别 `G` 捐赠/`F` 缴税/`S` 抛售，自动定位 10-Q 六大高危附注 |
| **多维决策闭环** | 观点空泛，缺少价位与止损 | 偏重数据陈列，缺少行动框架 | **基本面 × 期权 OI 铁墙 × 宏观水龙头 × 13F/共识 × 双语/Reddit 舆论**，合成 5 档价格带与盈亏比决策卡 |
| **交付与展示体验** | 冗长纯文本，手机端难以扫读 | 截图拼凑，格式不统一 | **一键生成大画幅金融期刊单文件 HTML**：4 张动态原生 SVG、零外部 CDN、桌面/手机双端适配、一键存 PDF |

### 四层机构级投研闭环（Four-Layer Framework）
1. **第一层 · 硬基本面与 SEC 原文审计**：完整三表、含短期投资双口径净负债、OCF/CapEx/FCF 剪刀差、ROIC/ROCE、SBC 稀释与回购/增发、同业估值对比，并用 SEC 10-Q/10-K 六大核心附注与 8-K 做穿透式排雷（分部、大客户集中度、商誉并购、隐藏 SBC、表外租债、诉讼监管）。
2. **第二层 · 真金白银仓位与市场定价**：Form 4 原文 XML 交易代码分类（防把慈善捐赠误判为抛售）、卖方一致目标价与大行近期评级、13F 前十大机构持仓、FRED 利率与高收益债信用利差、CFTC 每周期货持仓（资管 vs 杠杆对冲基金）、CBOE 个股期权链 OI 铁墙与 IV30。
3. **第三层 · 海内外舆论温度与背离过滤**：通过 `fetch_news_sentiment.py` 零配置拉取中英双语新闻、英文反方/空头排雷报道与 Reddit/StockTwits 海外散户热度，并配合通用三档搜索手册识别市场 FOMO 拥挤区与被主流忽视的财报附注预期差。
4. **第四层 · 可执行价格区位与风控决策**：将估值锚、技术位与 CBOE 期权 OI 墙合成为 **5 档价格区位地图**，给出明确评级（`适合分批建仓 / 观望等回调 / 逢高减仓 / 回避`）、分批建仓价位、止损线、盈亏比（R:R）以及财报与基本面证伪红线。

---

## Data Sources Architecture / 13 个免费公开数据源全景说明

本方案采用**“1 个核心基本面主源 + 12 个交叉印证与情绪源”**的分布式只读架构，全部数据源均免费、免 Key、独立容错降级。按权威性分档：**法定/官方源**（SEC、FRED、CFTC、CBOE）、**行情与结构化数据源**（Backpack、Yahoo、StockAnalysis、Finviz、Google News）、**社区情绪源**（Reddit、ApeWisdom、StockTwits、CNN Fear & Greed——反映情绪温度，非权威数据）：

| 数据源 | 官方网站 | 对应脚本 | 采集核心数据维度 | 更新频率 | 口径说明与局限性 |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **⭐ Backpack Exchange** *(核心主源·行情数据档)* | [backpack.exchange](https://backpack.exchange)<br>([API Docs](https://docs.backpack.exchange)) | `fetch_backpack_stock.py` | 覆盖 6,000+ 美股：实时/盘前盘后/夜盘参考价快照、外部 OHLCV 历史 K 线、公司档案、核心估值、华尔街财报一致预期与历史 Beat/Miss、**季/年完整三大财务报表**（利润表 / 61 字段资产负债表 / 47 字段现金流量表）、**60+ 比率与 43+ 机构级质量指标**（ROIC/ROCE/EV 倍数/盈利质量/SBC/CCC）、同业对比、SEC 公告索引、全市场财报与除息日历 | 行情准实时；财报与三表随季报更新 | `/wapi/v1/stocks/*` 属官网公开前端接口（非正式鉴权 API），无 SLA、可能随时变更，脚本已对全部子接口做独立降级；**关键财务数字由 `fetch_sec_facts.py`（SEC companyfacts 官方 API）+ `reconcile_financials.py` 自动对账锚定** |
| **SEC EDGAR** *(法定权威源)* | [sec.gov/edgar](https://www.sec.gov/edgar) | `fetch_sec_filings.py` | 官方 CIK 映射、**Form 4 原始 XML 精准解析**（严格区分 `P` 公开买入 / `S` 公开卖出 / `G` 慈善捐赠 / `M` 行权 / `C` 转换 / `F` 缴税预扣 / `A` 授予及 `10b5-1` 计划与注脚）、近期 **8-K** 重大事件 Item 摘要、最新 **10-Q/10-K** 全部附注目次与 6 大高危主题自动摘录 | 法定实时披露（T+0 ~ T+2） | SEC 要求合规 `User-Agent` 并限制并发（脚本内置 `<=5.5 req/s` 限速与 429 重试）；附注摘要用于快速定位，重仓前请点击附带原文链接核验完整表格 |
| **CBOE** *(期权定价源)* | [cboe.com](https://www.cboe.com) | `fetch_market_sentiment.py` | 全市场 / 股票 / 指数 / SPX / VIX 每日 Put-Call 比；**个股延迟期权链**、30 日隐含波动率 `IV30`、近月与全周期 Call / Put 未平仓量（OI）铁墙（用于定量定位强阻力与强支撑） | 15 分钟延迟 / 日频 | 免费公开接口非实时 L2 盘口；部分刚上市或极小盘冷门标的可能无期权链 |
| **FRED** *(美联储宏观源)* | [fred.stlouisfed.org](https://fred.stlouisfed.org) | `fetch_market_sentiment.py` | 圣路易斯联储官方宏观流动性序列：10Y 美债收益率（`DGS10`）、10Y-2Y 利差（`T10Y2Y`）、高收益债 OAS 信用利差（`BAMLH0A0HYM2`）、VIX 收盘（`VIXCLS`）、芝加哥联储金融条件指数（`NFCI`） | 日频（T+1）/ 周频 | 官方数据通常滞后 1 个交易日，用于判断宏观估值水龙头与信用风险 |
| **CFTC** *(机构期货源)* | [cftc.gov](https://www.cftc.gov) | `fetch_market_sentiment.py` | 官方金融期货交易商持仓报告（TFF COT）：E-Mini S&P 500 与 Nasdaq 100 资管机构（Asset Manager）及杠杆基金（Leveraged Funds）多空净持仓与周变动 | 周频（周五公布截至周二持仓） | 官方免费替代自 2026 年起转为付费的 NAAIM 暴露指数，存在 3 天报告滞后 |
| **CNN Fear & Greed** *(情绪温度计·社区情绪档)* | [edition.cnn.com/markets/fear-and-greed](https://edition.cnn.com/markets/fear-and-greed) | `fetch_market_sentiment.py` | 美股恐贪综合评分与 7 大细分因子（市场动量、股价强度、宽度、期权贪婪、避险需求、垃圾债需求、波动率）及 1D/1W/1M/1Y 历史对比 | 盘中准实时 | 反映市场整体情绪温度与极端拥挤信号，**社区情绪源，非权威数据**，不代表个股基本面 |
| **Yahoo Finance** *(共识、13F 与资讯)* | [finance.yahoo.com](https://finance.yahoo.com) | `fetch_consensus_holdings.py`<br>`fetch_news_sentiment.py` | 华尔街卖方分析师覆盖人数、目标价均值/中位数/最高/最低、近 4 月评级趋势、近期大行评级动态、**13F 前十大机构与前五大基金持仓明细**，以及英文财经直达资讯（Search JSON + Headline RSS） | 资讯/目标价日频；13F 季度（T+45 滞后） | 13F 不含空头及季中调仓；对双层股权公司（A/B 股），机构持股占比分母口径须结合 10-Q 总股本核验 |
| **StockAnalysis** *(交叉核验备源·行情数据档)* | [stockanalysis.com](https://stockanalysis.com) | `fetch_consensus_holdings.py` | 卖方目标价均值/中位数/区间交叉校验（自动对比 Yahoo 防止单源偏差）+ 机构持股占比辅助校验，并在主源受限时自动容灾降级 | 日频 | 公开网页结构化解析备源（正则提取，站点改版可能失效），用于增强稳健性（已主动规避存在 Akamai 拦截的 `api.nasdaq.com`） |
| **Finviz** *(交叉核验备源·行情数据档)* | [finviz.com](https://finviz.com) | `fetch_consensus_holdings.py` | 机构持股占比与卖空比例（Short Float）辅助校验、现价三级兜底 | 日频 | 公开网页正则解析备源，对页面布局变化零容错，仅作降级兜底 |
| **Google News RSS** *(中英双语 + 反方排雷)* | [news.google.com](https://news.google.com) | `fetch_news_sentiment.py` | 并发抓取三路财经新闻：① 英文主流媒体综合（`en-US`）；② **英文反方/空头/诉讼/降级/估值风险专项**（自动拼接风险词并打标签）；③ 中文财经舆论（`zh-CN` 主源 + `zh-TW` 自动补充） | 实时滚动 | 链接为 Google News 跳转页，用于快速扫读媒体共识与反方线索，具体财务数字须以 SEC 原文为准 |
| **Reddit** *(海外社区热度·社区情绪档)* | [reddit.com](https://www.reddit.com) | `fetch_news_sentiment.py` | 尝试直连 `r/stocks+investing+wallstreetbets+SecurityAnalysis` 检索热帖与赞评数 | 直连实时 | 社区情绪源，非权威数据；免登录接口在云主机/代理 IP 下可能返回 `403/429`，脚本不崩溃并自动降级，保留 RSS 路径 + 提示宿主 Agent 用 `WebSearch` 补抓原帖 |
| **ApeWisdom** *(海外社区量化热度·社区情绪档)* | [apewisdom.io](https://apewisdom.io) | `fetch_news_sentiment.py` | **ApeWisdom** 公开 API 量化抓取 Reddit 全站美股讨论排名、24h 提及数、点赞数及 24h 增幅 | 小时级滚动 | 社区情绪源，非权威数据；作为 Reddit 直连的量化补位 |
| **StockTwits** *(散户实时多空比·社区情绪档)* | [stocktwits.com](https://stocktwits.com) | `fetch_news_sentiment.py` | 个股公开讨论流：关注人数（Watchlist）与最新 30 条样本中显式标注 `Bullish` / `Bearish` 的实时散户多空比及精选短评 | 实时滚动 | 社区情绪源，非权威数据；反映美股短线散户情绪温度计，极值看多（如 `>80%`）可作为防追高反向参考 |

> **透明边界提示**：逐月 EPS 一致预期历史修正曲线、分业务/分地区结构化 CSV、以及财报电话会完整逐字稿目前暂无稳定免 Key 官方免费接口；本 Skill 明确禁止模型编造上述缺失数据，要求通过 SEC 10-Q/8-K 原文与公开财报纪要交叉补齐。

---

## How to Run Sentiment Search / 脱离特定环境如何指挥 AI 做舆论搜索

本 Skill **不依赖任何特定私有机型、付费社交 API 或专属插件**。任何人在安装本 Skill 后，都可以按以下 **「三档渐进式舆论检索路径」** 在 Claude Code、Codex、Cursor、Antigravity 或 Cindy 中直接指挥 AI 完成第 3 层海内外舆论分析：

1. **档位 1 · 零配置脚本基线（开箱即跑，无需联网插件）**：  
   直接运行 `python scripts/fetch_news_sentiment.py TICKER --company "Company" --cn-name "中文名" --days 30 --limit 8`，一次性拉齐 Google News 英文综合、英文反方/空头排雷、中文财经媒体、Yahoo Finance News、Reddit 热度/热帖与 StockTwits 散户多空比。
2. **档位 2 · 宿主 Agent 自带联网搜索扩展（推荐补强）**：  
   如果宿主 Agent 自带 `WebSearch` 或浏览器工具（如 Claude Code / Cursor / Codex / Cindy），让 AI 按 [references/research-framework.md](skills/us-stock-research/references/research-framework.md) 中的 4 组标准检索词（英文多头、英文空头/诉讼/降级、中文财经社区、`site:reddit.com` 原帖）做二次扩展，尤其适合在 Reddit 直连因 IP 限流降级时补读热帖原文。
3. **档位 3 · 可选 X (Twitter) 实时社交插件**：  
   如果你的 Agent 环境恰好安装了 X/Twitter 搜索插件，可额外采样实时 FinTwit 多空观点并保留原帖 URL；未安装时跳过即可，完全不影响报告完整度。

### 可直接复制发给 AI 的指挥模板（Copy-Paste Prompts）

**中文指令示例（发给 Claude Code / Codex / Cursor / Cindy）：**
```text
请使用 us-stock-research skill 对 NVIDIA ($NVDA) 做一次完整四层机构级投研，并输出旗舰 HTML 研报：
1. 并行运行 skills/us-stock-research/scripts/ 下的 5 个免 Key 脚本（其中舆论脚本传 --company "Nvidia" --cn-name "英伟达"）；
2. 第 3 层舆论分析除了汇总 fetch_news_sentiment.py 的中英双语新闻、反方排雷、Reddit 热度与 StockTwits 多空比外，请再用你自带的 WebSearch 补充检索英文空头/降级/估值风险观点、中文社区讨论以及 site:reddit.com/r/stocks 近期热帖；
3. 严禁编造任何未查到的数字，把新闻/社区舆论与 SEC 10-Q/8-K 附注交叉对照，指出市场忽视的预期差，最后调用 render_report_html.py 生成单文件 HTML 报告。
```

**English Prompt Example (for Claude Code / Codex / Cursor / OpenClaw):**
```text
Use the us-stock-research skill to run a full 4-layer fundamental, SEC forensic, positioning, and sentiment analysis on NVIDIA ($NVDA) and render a standalone HTML report:
1. Run all 5 zero-key Python scripts in skills/us-stock-research/scripts/ in parallel (pass --company "Nvidia" --cn-name "英伟达" to fetch_news_sentiment.py).
2. For Layer 3 sentiment, combine fetch_news_sentiment.py outputs (Google News EN/Bear/ZH, Yahoo Finance News, Reddit/ApeWisdom buzz, StockTwits) with your built-in WebSearch using English bull, English bear/downgrade/lawsuit, Chinese financial media, and site:reddit.com queries.
3. Never fabricate missing figures; cross-check retail narratives against SEC 10-Q/8-K footnotes, highlight overlooked risks, and render the final HTML via render_report_html.py.
```

---

## Flagship Single-File HTML Report / 大画幅金融期刊 HTML 报告特性

`scripts/render_report_html.py` 将结构化研究 JSON 渲染为**单文件完全自包含（零外部 CDN、断网双击即开）**的高级金融期刊研报 HTML：

- **视觉与阅读体验**：`1260px` 大画幅主容器、温润纸感底色 + 深墨蓝/黄铜金期刊刊头、`16px` 高清无衬线正文与 `tabular-nums` 等宽数字、顶部实时阅读进度条、随滚动高亮的 ScrollSpy 目录、一键打印 / 另存 PDF、桌面（`1440px`）与手机（`390px`）双视口零溢出适配；
- **4 张全动态原生 SVG 图表**（1:1 全宽绘制、自动坐标缩放与文字防碰撞、支持任意美股标的与缺省板块优雅降级）：
  1. **5 档价格区位 × CBOE 期权 OI 铁墙图**（含悬停 Tooltip）；
  2. **季度营收跃升 + 毛利率双轴曲线图**（预期柱配斜纹与纯白圆角衬底）；
  3. **OCF / CapEx / FCF 现金流剪刀差图**（同时兼容正 FCF 与负 FCF 公司）；
  4. **卖方目标价共识刻度**（极端目标自动断轴）+ **评级分布条**。

### Example Report Preview / 示例研报预览

下载后用任意浏览器打开 [`examples/spcx-fundamental-report-sample.html`](examples/spcx-fundamental-report-sample.html) 即可体验完整交互成品（零构建步骤、零外部 CDN、悬停 Tooltip、一键打印导出 PDF）。  
以下 3 张实机高清截图均由 `render_report_html.py` 基于**虚构演示样本**（hypothetical scenario：SPCX 为假想情景，非真实上市公司与真实数据）[`skills/us-stock-research/assets/sample_spcx_data.json`](skills/us-stock-research/assets/sample_spcx_data.json) 实时渲染后在 `1440px` 桌面视口截取：

#### 1. 封面决策仪 × 5 档价格区位 × CBOE 期权 OI 铁墙全景 / Executive Cover & 5-Band CBOE OI Walls
![Cover & 5-Band CBOE Options OI Walls](docs/screenshots/01-hero-oi-walls.png)

#### 2. 季度营收与毛利率曲线 × OCF/CapEx/FCF 剪刀差 × 业务分部与 3×2 财务质量 / Revenue, Cash-Flow Scissors, Segments & Quality Grid
![Quarterly Revenue, Gross Margin, Cash-Flow Scissors & Segment Breakdown](docs/screenshots/02-financials-cashflow.png)

#### 3. SEC 一手原文审计红黑榜 × 卖方目标价刻度与评级 × 13F 前十大机构持仓 / SEC Forensic Audit, Street Consensus & 13F Top 10
![SEC Forensic Audit, Wall Street Consensus Scale & Q3 13F Top 10 Holders](docs/screenshots/03-sec-consensus-13f.png)

---

## Repository Structure / 仓库结构

```text
us-stock-research-skill/
├── README.md
├── LICENSE
├── .gitignore
├── docs/
│   └── screenshots/
│       ├── 01-hero-oi-walls.png             # Preview 1: Cover hero & 5-band CBOE OI walls
│       ├── 02-financials-cashflow.png       # Preview 2: Revenue/GM, OCF/CapEx/FCF, segments & quality grid
│       └── 03-sec-consensus-13f.png         # Preview 3: SEC audit cards, consensus scale, brokers & 13F top 10
├── skills/
│   └── us-stock-research/
│       ├── SKILL.md                         # Standard Agent Skill entry point
│       ├── agents/
│       │   └── openai.yaml                  # Agent UI metadata
│       ├── scripts/
│       │   ├── fetch_backpack_stock.py      # Backpack: quotes, klines, 3 statements, quality metrics, peers & calendar
│       │   ├── fetch_consensus_holdings.py  # Yahoo/StockAnalysis/Finviz: sell-side targets, ratings & 13F top holders
│       │   ├── fetch_sec_filings.py         # SEC EDGAR: Form 4 XML, 8-K & 10-Q/10-K 6-theme note extraction
│       │   ├── fetch_market_sentiment.py    # FRED, CFTC COT, CNN Fear & Greed, CBOE options OI walls & IV30
│       │   ├── fetch_news_sentiment.py      # Google News (EN/Bear/ZH), Yahoo News, Reddit/ApeWisdom & StockTwits
│       │   └── render_report_html.py        # JSON -> standalone flagship financial journal HTML report
│       ├── references/
│       │   ├── research-framework.md        # Complete 4-layer research framework, Layer 3 search guide & template
│       │   ├── data-sources.md              # 5-script public data sources manual, update cadences & boundaries
│       │   └── html-schema.md               # Full JSON schema for render_report_html.py
│       └── assets/
│           └── sample_spcx_data.json        # Sanitized pure-fundamental SPCX sample payload
└── examples/
    └── spcx-fundamental-report-sample.html  # Rendered directly from assets/sample_spcx_data.json
```

---

## Installation / 安装方式

Compatible with standard Agent Skill runtimes (Cindy, Codex, Claude Code, Antigravity, Cursor, OpenClaw, etc.):

```bash
# Option A: One-command install via Skills CLI (Claude Code / Codex / Cursor / Antigravity)
npx skills add polarisaspire/us-stock-research-skill

# Option B: Clone locally & copy/symlink into your Agent skills directory
git clone https://github.com/polarisaspire/us-stock-research-skill.git
cd us-stock-research-skill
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

## Zero-API-Key Data Scripts / 命令行快速实测

```bash
cd skills/us-stock-research

# 1. Backpack: Fundamentals, 90-day external klines, 3 statements & quality metrics
python scripts/fetch_backpack_stock.py NVDA --klines 90

# 2. Yahoo / StockAnalysis / Finviz: Sell-side consensus target prices & 13F top 10 institutions
python scripts/fetch_consensus_holdings.py NVDA

# 3. SEC EDGAR: Form 4 XML + 8-K + 10-Q/10-K 6-theme notes
python scripts/fetch_sec_filings.py NVDA --form4-limit 8 --8k-limit 6

# 4. FRED / CFTC / CNN / CBOE: Macro rates/credit + COT + options chain OI walls
python scripts/fetch_market_sentiment.py NVDA

# 5. Google News (EN/Bear/ZH) + Yahoo News + Reddit/ApeWisdom + StockTwits sentiment
python scripts/fetch_news_sentiment.py NVDA --company "Nvidia" --cn-name "英伟达" --days 30 --limit 8

# 6. Watchlist batch earnings & ex-dividend calendar screening (powered by Backpack)
python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers NVDA,GOOGL,META,AMZN,MSFT

# 7. Render a flagship single-file HTML research report from structured JSON
python scripts/render_report_html.py assets/sample_spcx_data.json -o ../../examples/spcx-fundamental-report-sample.html --validate
```

All five data scripts support `--json` for structured machine consumption.

---

## Disclaimer / 免责声明

This repository and all generated reports are strictly for **independent investment research and educational methodology sharing**. Nothing herein constitutes investment advice, a solicitation to buy or sell any security, or automated trading instructions. All public market, community, and regulatory data carry inherent reporting delays (e.g., 13F T+45 lag, CFTC weekly lag, CBOE 15-min delayed quotes); always verify material figures directly against official SEC filings before making financial decisions.  
*Disclosure: The Backpack Exchange link included in the acknowledgments section (`https://backpack.exchange/join/mpolaris`) is a referral link.*

Licensed under the [MIT License](LICENSE).
