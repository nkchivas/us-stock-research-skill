# bridge.py 字段映射表 / Bridge Field Mapping

> 本文档说明 `scripts/bridge.py` 如何把 5 个 `fetch_*.py` bundle 确定性映射为
> `render_report_html.py` 的渲染 payload。凡不在本表内的渲染字段均为**判断性字段**，
> 由 bridge 登记进 `partial.json`，由 Agent 补全后再过质量门，bridge 绝不编造。

## bundle 文件识别规则

| kind | 文件名特征（小写 stem 包含） | 来源脚本 |
| :--- | :--- | :--- |
| backpack | `backpack` | fetch_backpack_stock.py |
| consensus | `consensus` | fetch_consensus_holdings.py |
| sec | `sec` | fetch_sec_filings.py |
| news | `news` | fetch_news_sentiment.py |
| market | `sentiment` 或 `market` | fetch_market_sentiment.py |

匹配顺序：backpack → consensus → sec → news → market（先判 news 再判 market，
避免 `fetch_news_sentiment` 被误归为 market）。

## 数值清洗规则

- 千分位字符串（`"1,234,567"`）、货币符号（`$`）、百分号（`%`）、K/M/B/T 后缀、
  会计负数 `(1.2)` 均自动解析为 float；NaN/Infinity/布尔/非法串返回空（该字段不填）。
- 深度校验器（`validate_payload_deep`）在 payload 侧再拒收：数值字段出现字符串
  （含逗号串）、NaN、Infinity 直接报错并带字段路径。

## 字段映射表

### meta（封面刊头）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| `--ticker` 参数 | meta.ticker | 大写、去 `.US` |
| consensus.company_name → sec.company_name → backpack data.profile[0].companyName → overview.name | meta.company_name | 四级回退 |
| backpack data.profile[0].exchange | meta.exchange | 大写 |
| sec.cik | meta.cik | 10 位字符串 |
| market.sampled_at_utc → consensus.fetched_at → sec.fetched_at → backpack.sampled_at_utc（日期部分） | meta.report_date | 取第一个合法 YYYY-MM-DD |
| backpack data.stats.sector → profile.sector（大写） | meta.sector | |
| consensus.consensus.currency（USD→`$`） | meta.currency | |
| consensus.consensus.current_price → cboe_ticker_options.current_price → backpack 快照链（overnightPrice→fmv→lastTrade.price→day.close） | meta.current_price / meta.price_display | 三级回退；display 为确定性格式化 |
| stats.high52w / stats.low52w / cboe_ticker_options.iv30 / put_call_oi_ratio | meta.price_meta[] | 有则填，≤4 条 |
| 交易所+ticker / sector | meta.chips[] | navy/brass 固定样式 |
| —（判断） | meta.thesis | 进 partial.json |

### price_ladder（OI 墙 + 价格带）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| cboe_ticker_options.contracts_count / expiries_count / options_timestamp | price_ladder.section_meta | |
| meta.current_price 同源 | price_ladder.current_price | |
| backpack data.stats.high52w | price_ladder.high_52w / high_52w_label | |
| cboe_ticker_options.all_put_oi_walls ⨝ all_call_oi_walls（按 strike 外连接） | price_ladder.oi_walls[] | 缺失侧填 0；strike 升序；各侧 OI 前 3 名打 `#N` tag；band_index 留空由渲染器自动匹配 |
| —（固定三色图例） | price_ladder.legend / footer_hint | |
| —（判断） | price_ladder.bands / options_term_structure / volatility_callout | 进 partial.json |

### financials（营收/现金流图表）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| backpack data.income_quarter[]（date/fiscalYear+fiscalPeriod/revenue/totalRevenue/grossProfit(Ratio)/netIncome） | financials.quarterly_revenue_margin[] | 按 date 升序；单位按最大值自动选 $B/$M/$K；eps_label 取 netIncome 确定性格式化；is_estimate=false |
| backpack data.cash_flow[]（operatingCashFlow/capitalExpenditure/freeCashFlow） | financials.cashflow_quarters[] | fcf 缺失时 ocf+capex 推算；CapEx 符号原样保留（流出为负） |
| —（判断） | financials.segments / quality_kpis / peers | 进 partial.json |

### sec_audit（SEC 红黑榜）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| sec.cik | sec_audit.section_title | |
| periodic_filing.form/filing_date + form4/eight_k 成功条数 | sec_audit.section_meta | |
| —（判断） | sec_audit.cards（tone=风险定性） | 进 partial.json |

### consensus（卖方刻度 + 评级分布）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| consensus.current_price/target_low/target_median/target_mean/target_high | consensus.current_price / target_* | 数值原样 |
| consensus.analyst_count/target_mean/target_median | consensus.chart_title | 确定性文案 |
| recommendation_trend[0] 的 strong_buy/buy/hold/sell/strong_sell | consensus.ratings + summary_label | 买入占比自动计算 |
| recent_ratings[]（date/firm/to_grade/action_cn/price_target_action_cn/current_target） | consensus.broker_actions[] | upside 对现价自动计算；tone 由 upside 符号确定性给出 |
| —（判断） | consensus.highlight_target | 进 partial.json |

### institutional_13f

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| holdings.institutions_count | institutional_13f.title | |
| top_institutions[].report_date 最大值 | institutional_13f.badge | T+45 滞后说明 |
| holdings.institutions_percent_held | institutional_13f.footnote | |
| top_institutions[]（organization/position/value/pctHeld/pctChange+direction） | institutional_13f.top_holders[] | shares/value 缩写为 M/B/T 股/$；pct_out 为小数×100；change 为 `+x.x% 增持/减持`，tone 由 direction 确定性映射 |

### macro_sentiment（宏观雷达）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| fred[series].label/latest_value/unit/latest_date/change_5_obs/prev_5_date/frequency | macro_sentiment.cards[]（前 5 张） | 只取 ok=true 的序列；desc 为确定性变动文案 |
| cnn_fear_greed.score/rating/previous_close/1_week/1_month | macro_sentiment.cards[]（第 6 张，不满 5 张时） | |
| —（判断） | macro_sentiment.badge 综合定性 / cards[].card_tone / value_tone | badge 诚实标注"待 Agent 研判" |

### catalysts_and_redlines

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| sec.eight_k[].filing_date/report_date + item_labels + summary | catalysts_and_redlines.catalysts[] | summary 截断 220 字 |
| backpack data.earnings_forecast[0].date/epsEstimated/revenueEstimated | catalysts_and_redlines.catalysts[]（critical=true） | |
| —（判断） | catalysts_and_redlines.redlines | 进 partial.json |

### footer（页脚）

| fetch 字段 | payload 路径 | 备注 |
| :--- | :--- | :--- |
| 各 bundle 的 sampled_at_utc/fetched_at + news channels 条目计数 | footer.sources[] | 逐源核验清单 |
| —（固定合规模板） | footer.disclaimer | 非投资判断 |

### 不直接映射的 bundle

- news bundle：无任何渲染字段可确定性生成，仅计入 footer.sources 条目数；
  其头条/bear 专项/社区温度供 Agent 撰写 thesis、catalysts、redlines 时引用。
- verdict / kpis / entry_strategy：纯判断板块，bridge 不生成，整体进 partial.json。

## 使用方式

```bash
python3 bridge.py --dir fetch_bundles/ --ticker SPCX \
    --out payload.json --partial partial.json
# Agent 依据 partial.json 清单 + 5 个 bundle 原文补全判断字段，
# 合并后再过质量门与 render_report_html.py --validate
```
