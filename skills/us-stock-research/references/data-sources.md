# 五件套免 Key 公开数据源手册（实测核验版）

本仓库内置 5 个**零第三方依赖（纯 Python 3.10+ 标准库）、免 API Key、纯只读 GET** 的美股公开数据采集脚本，覆盖基本面三表、SEC 原文、卖方共识与 13F、宏观与期权链，以及中英双语新闻与海外社区舆论。各子模块均内置独立容错降级机制，绝不编造缺失值。

---

## 一、快速起手命令

```bash
# 1. 个股行情、档案、K 线、估值、完整三表与财务质量指标、同业与 SEC 链接
python scripts/fetch_backpack_stock.py NVDA --klines 90
python scripts/fetch_backpack_stock.py NVDA --period annual --json

# 观察池批量财报与除息日历排雷（未来 N 天）
python scripts/fetch_backpack_stock.py --calendar-days 30 --tickers NVDA,GOOGL,META,AMZN,MSFT

# 2. 卖方一致目标价、近 4 月评级趋势、近期大行动态与 13F 前十大机构持仓
python scripts/fetch_consensus_holdings.py NVDA
python scripts/fetch_consensus_holdings.py NVDA --top-holders 10 --recent-ratings 10 --json

# 3. SEC EDGAR 官方 Form 4 XML + 近期 8-K 摘要 + 最新 10-Q/10-K 六大关键附注
# 推荐设置合规 User-Agent 环境变量（SEC EDGAR 规范要求包含应用名与联系邮箱）
export SEC_USER_AGENT="MyResearchApp/1.0 (research@example.com)"
python scripts/fetch_sec_filings.py NVDA --form4-limit 8 --8k-limit 6
python scripts/fetch_sec_filings.py NVDA --filing 10-K --json

# 4. 宏观利率/信用利差 (FRED) + CFTC 每周 COT + CNN 恐贪 + CBOE 期权链与 OI 墙
python scripts/fetch_market_sentiment.py NVDA
python scripts/fetch_market_sentiment.py NVDA --json

# 5. 中英双语新闻、英文反方/空头排雷 + Reddit/StockTwits 海外社区舆论聚合
python scripts/fetch_news_sentiment.py NVDA --company "Nvidia" --cn-name "英伟达" --days 30 --limit 8
python scripts/fetch_news_sentiment.py SPCX --company "SpaceX" --cn-name "SpaceX" --json
```

---

## 二、数据源全景对照表（更新频率、容错与局限性）

### 2.1 `fetch_backpack_stock.py` — 行情、完整三表、财务质量与日历排雷

| 模块 | 公开接口路径（`https://api.backpack.exchange`） | 更新频率 | 投研用途与注意事项 |
| :--- | :--- | :---: | :--- |
| **证券清单与指示性报价** | `GET /wapi/v1/stocks/snapshots`、`GET /api/v1/stockIndicativeQuote?symbol={TICKER}.US&side=Bid&quantity=1` | 准实时 | 盘前/盘中/盘后/夜盘报价与交易时段核验 |
| **外部美股历史 K 线** | `GET /api/v1/klines?symbol={TICKER}.US_USDC&interval=1d&startTime=...&source=External` | 日频 | 传 `source=External` 获取全美股外部市场 OHLCV（用于重算 MA10/20/50/100、HV、ATR，建议剔除零成交量休市日） |
| **公司档案、快照、估值与同业** | `GET /wapi/v1/stocks/snapshots`、`/{TICKER}/profile`、`/{TICKER}/stats`、`/{TICKER}/related` | 准实时 / 日频 | `/wapi/v1/stocks/*` 属官网前端公开接口，非正式 Exchange API 文档接口，脚本已做独立容错降级 |
| **完整财务三表与质量指标** | `incomeStatement`、`balanceSheetStatement`、`cashFlowStatement`、`keyMetricsTtm`、`ratiosTtm`、`earningsForecast` | 季频 / 年频 | **双口径净负债提示**：财报 `netDebt` 通常仅扣现金及等价物，不含短期投资；脚本并列输出 `cashAndShortTermInvestments` 与广义净负债 |
| **内部人统计、SEC 链接、新闻与日历** | `insider/statistics`、`secFilings`、`news`、`earningsCalendar`、`dividendsCalendar` | 事件驱动 / 日频 | 内部人详情须再用 `fetch_sec_filings.py` 核验 Form 4 原文 XML 交易代码 |

### 2.2 `fetch_consensus_holdings.py` — 卖方目标价、评级与 13F 机构持仓

| 角色 | 数据源与接口 | 更新频率 / 滞后 | 局限性与避坑说明 |
| :---: | :--- | :--- | :--- |
| **主源** | **Yahoo Finance `quoteSummary` v10**（`fc.yahoo.com` Cookie + `getcrumb`，`query2`/`query1` 双节点容灾） | 卖方日频；13F **季频（T+45 滞后）**；公募/ETF 月/季频 | 13F 仅披露美股多头仓位与期权，**不含空头仓位与季中调仓**；双层股权公司的持股占比分母口径须结合 10-Q 股本附注核验 |
| **备源 / 交叉校验** | **StockAnalysis Forecast** (`stockanalysis.com/stocks/{ticker}/forecast/`) | 日频（自带 `updated` 日期） | 正常时与 Yahoo 交叉校验目标价均值/中位数/高低；Yahoo 限流时自动接管 |
| **备源 / 补充** | **Finviz 个股页** (`finviz.com/quote.ashx?t={TICKER}`) | 日频/周频 | 补充 `Inst Own`、`Inst Trans`、`Insider Own`、`Short Float` |
| **现价兜底** | Backpack 公开快照 (`/wapi/v1/stocks/snapshots`) | 准实时 | 仅在 Yahoo 与 Finviz 均缺现价时触发 |

*已知阻塞源说明*：`api.nasdaq.com` 的分析师目标价与机构持仓接口存在严格反爬拦截（HTTP 403 / 超时），故脚本默认绕过，采用上述主备分层架构。

### 2.3 `fetch_sec_filings.py` — SEC EDGAR 一手监管原文解析

| 模块 | SEC 官方接口与机制 | 更新频率 | 合规与局限性说明 |
| :--- | :--- | :---: | :--- |
| **CIK 解析** | 主源 `www.sec.gov/files/company_tickers.json`（本地临时目录 24h 缓存）；备源 Backpack `/profile`；支持 `--cik` 直传 | 日频 | 强制携带合规 `User-Agent`（优先读 `SEC_USER_AGENT` 环境变量），全局限速 `<= 5.5 req/s`（低于 SEC 10 req/s 上限）并对 `429/500/502/503/504` 做线性退避重试（1.2s/2.4s，最多 2 次重试） |
| **Form 4 XML 精准解析** | 自动剥离 `xsl*/` 前缀直读原始 XML | T+2 工作日内 | 精准提取 `transactionCode`（`P` 买 / `S` 卖 / `G` 捐赠 / `M` 行权 / `C` 转换 / `F` 缴税预扣 / `A` 授予）与 `aff10b5One`（10b5-1 预设交易计划）及关键注脚 |
| **Form 8-K 摘要** | 拉取近期 8-K 主 HTML，清理 iXBRL 后提取 `Item X.XX` 映射与正文摘要 | 重大事件 4 个工作日内 | 若完整新闻稿或协议位于 `Exhibit 99.1 / 10.1`，需点击输出中的 SEC 原文链接查看附件 |
| **10-Q / 10-K 六大附注** | 清理 HTML/XBRL 隐藏块，识别全量 `Note N` 结构并按 6 大投研主题加权提取高信噪比段落 | 季频 / 年频 | 覆盖分部、大客户集中度、商誉并购、SBC、债租/增发、诉讼监管；重仓决策前须点击原文核验完整附注表格 |

### 2.4 `fetch_market_sentiment.py` — 宏观利率、期货仓位与期权链

| 数据源 | 覆盖指标与接口 | 更新频率 / 滞后 | 核心局限与避坑说明 |
| :--- | :--- | :--- | :--- |
| **FRED 官方 CSV** | `BAMLH0A0HYM2`（高收益债 OAS）、`DGS10`（10Y 美债）、`T10Y2Y`、`VIXCLS`、`NFCI` | 前 4 项日频 T+1；`NFCI` 周频 | 强制 IPv4 抓取以避开部分网络 IPv6 超时；使用默认 `curl` UA 防静默丢包 |
| **CFTC 每周 COT (TFF)** | `FinFutWk.txt` 中 `E-MINI S&P 500 (13874A)` 与 `NASDAQ MINI (209742)` 的 Asset Manager 与 Leveraged Funds 净头寸 | **周频（滞后 3 交易日）**，周五盘后公布截至周二持仓 | 仅覆盖指数期货，无法捕捉周三至周五盘中突发调仓 |
| **CNN Fear & Greed** | 综合恐贪分（0–100）及 7 项子指标（动量、宽度、Put/Call、VIX、垃圾债需求、避险需求等） | 准实时 / 日内滚动 | 极值区间（`<25` 或 `>75`）参考价值更高，需携带 `Referer` |
| **CBOE 全市场 Put/Call** | Total / Index / Equity / ETP / VIX Daily Put-Call Ratio | 日频盘后 T+1（自动向前追溯最多 6 天） | 仅汇总全市场成交比，不区分主买与主卖 |
| **CBOE 个股延迟期权链** | `quotes/{TICKER}.json` + `options/{TICKER}.json` | 标称 15 分钟延迟 / OI 日频 | **CDN 缓存滞后告警**：部分中等流动性标的的 `options/*.json` 在 CDN 可能滞后，脚本会自动比对报价时间戳并触发 `⚠️ 时效警告` |

### 2.5 `fetch_news_sentiment.py` — 中英双语新闻、反方排雷与海外社区舆论

| 渠道 | 公开接口路径与参数 | 更新频率 | 反爬容错与口径局限 |
| :--- | :--- | :---: | :--- |
| **Google News RSS（英文综合）** | `https://news.google.com/rss/search?q=(TICKER OR "Company") stock when:{days}d&hl=en-US&gl=US&ceid=US:en` | 实时滚动 | 免 Key、高稳定；链接为 Google News 跳转 URL；自动清洗 `META_TITLE_QUOTE` 噪声标题并按标题去重 |
| **Google News RSS（英文反方/空头排雷）** | 同上接口，自动拼接 `(risk OR "bear case" OR downgrade OR lawsuit OR investigation OR valuation OR short)` | 实时滚动 | 专为第 3 层「强制找反方观点」设计，自动标注命中的风险词标签（如 `downgrade`、`lawsuit`、`valuation`） |
| **Google News RSS（中文财经）** | 主源 `hl=zh-CN&gl=CN&ceid=CN:zh-Hans`，条数不足时自动补充 `hl=zh-TW&gl=TW&ceid=TW:zh-Hant` | 实时滚动 | 建议显式传入 `--cn-name`（如 `英伟达`、`特斯拉`、`苹果`）以显著提升中文媒体召回率 |
| **Yahoo Finance News** | 主源 `query2/query1.finance.yahoo.com/v1/finance/search?q={TICKER}&newsCount=...`；备源 `feeds.finance.yahoo.com/rss/2.0/headline?s={TICKER}` | 实时滚动 | 双节点容灾 + RSS 自动补充；提供直达财经媒体原链接与精确 UTC 发布时间 |
| **Reddit 海外投资社区（双通道）** | **通道 A（直连）**：`www.reddit.com/r/stocks+investing+wallstreetbets+SecurityAnalysis/search.json`（依次降级 `old.reddit.com` 与 `r/stocks/search.rss`）<br>**通道 B（热度聚合）**：`https://apewisdom.io/api/v1.0/filter/all-stocks/page/{1..3}` | 直连实时；ApeWisdom 小时级滚动（24h 窗口） | Reddit 公开免登录接口在部分云主机/代理 IP 下常返回 `HTTP 403/429`，脚本不崩溃且如实标注降级原因；同时通过 **ApeWisdom** 稳定提供 Reddit 全站美股热度排名、24h 提及数、点赞数及 24h 变动；如需帖子原文可由宿主 Agent 用 `WebSearch` 补搜 `site:reddit.com` |
| **StockTwits 散户多空脉搏** | `https://api.stocktwits.com/api/2/streams/symbol/{TICKER}.json` | 实时滚动 | 返回 Watchlist 关注人数及最新 30 条帖子中显式标注 `Bullish` / `Bearish` 的散户多空比；部分冷门股或高频访问可能限流，已做独立降级 |

---

## 三、明确不可免费获取的数据边界（严禁编造）

1. **NAAIM Exposure Index**：自 2026 年起已转为付费订阅制，不编造数值，使用 CFTC 官方 TFF 金融期货持仓替代观察机构拥挤度。
2. **投行 CTA 实时触发点位、毫秒级期权扫单流（Sweeps）与暗池大单（Dark Pool Prints）**：属付费机构数据，仅可在有明确原始出处时引用。
3. **财报电话会完整逐字稿（Earnings Call Transcripts）与逐月 EPS 一致预期修正时间序列**：无免费官方公开 API，需结合 8-K 新闻稿与外部公开纪要交叉核验。
4. **社交媒体全量付费情绪流（X / Twitter 官方付费检索 API）**：不属于零 Key 脚本范围；用户若在宿主环境中安装了 X 插件或浏览器登录态，可作为第 3 档可选补充，未安装时完全不影响主流程运行。
