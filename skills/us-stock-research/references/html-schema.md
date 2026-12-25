# `render_report_html.py` 完整 JSON Schema 与填表规范

`scripts/render_report_html.py` 将结构化 JSON 渲染为**单文件、零外部 CDN、桌面/手机双端适配、含 4 张动态原生 SVG 图表**的大画幅金融期刊 HTML 研报。

```bash
python scripts/render_report_html.py path/to/data.json -o path/to/report.html --validate
```

---

## 一、轻量富文本语法（安全自动转义）

所有描述性文案字段（如 `thesis`、`note`、`detail`、`bullets`、`desc`、`body`、`redlines`、`disclaimer`）均自动执行 HTML 转义（安全处理 `<`、`>`、`&`），并支持以下轻量标记：

| 语法 | 渲染效果 | 示例 |
| :--- | :--- | :--- |
| `**文本**` | 加粗 `<strong>` | `**核心投资论点：**...` |
| `{up:文本}` | 森林绿加粗（利好/上涨） | `{up:+63.8%}` |
| `{down:文本}` | 深绯红加粗（风险/下跌） | `{down:0.90 : 1}` |
| `{warn:文本}` | 琥珀金加粗（提示/偏贵） | `{warn:±8.4%}` |
| `{num:文本}` | 等宽表格数字加粗 | `{num:$22.64B}` |

---

## 二、顶层 JSON 结构总览

```json
{
  "meta": { ... },                  // 必填：标的元信息、价格、核心论点
  "verdict": { ... },               // 必填：四档评级、盈亏比、3 条要点
  "kpis": [ ... ],                  // 推荐 4-5 项：封面底部横向 KPI 条
  "price_ladder": { ... },          // 第 01 节：5 档价格带 + CBOE 期权 OI 墙 SVG + 期限表
  "entry_strategy": { ... },        // 第 01 节下部：现货分批建仓卡 + R:R 对比 + 止损止盈网格
  "financials": { ... },            // 第 02 节：营收/毛利 SVG + 现金流 SVG + 分部 + 3x2 质量卡 + 同业表
  "sec_audit": { ... },             // 第 03 节：SEC 原文审计红黑榜卡片（2 列）
  "consensus": { ... },             // 第 04 节 A/B：卖方目标价刻度与评级分布 SVG + 大行动态表
  "institutional_13f": { ... },     // 第 04 节 C：13F 前十大机构持仓表（可缺省优雅降级）
  "macro_sentiment": { ... },       // 第 04 节 D：宏观利率、期货与情绪雷达卡片
  "catalysts_and_redlines": { ... },// 第 05 节：催化时间线 + 编号证伪红线
  "footer": { ... }                 // 页脚：数据源核验清单 + 免责声明
}
```

---

## 三、逐模块字段说明

### 1. `meta` & `verdict` & `kpis`（封面刊头）
- `meta`:
  - `ticker` *(string, 必填)*: 股票代码，如 `"NVDA"`、`"SPCX"`
  - `company_name` *(string, 必填)*: 公司简称，如 `"NVIDIA"`、`"SpaceX"`
  - `exchange` *(string)*: 交易所，如 `"NASDAQ"` / `"NYSE"`
  - `cik` *(string, 可选)*: 10 位 SEC CIK，如 `"0001045810"`
  - `report_date` *(string, 必填)*: 采样日期 `YYYY-MM-DD`
  - `sector` *(string)*: 刊头英文行业标签，如 `"SEMICONDUCTORS & AI INFRASTRUCTURE"`
  - `brand_monogram` *(string, 可选)*: 左上角 2 字符印章，默认取 `ticker[:2]`
  - `currency` *(string, 可选)*: 默认 `"$"`
  - `current_price` *(number, 必填)*: 当前股价数值（供图表定位）
  - `price_display` *(string, 可选)*: 封面展示价格，默认格式化 `current_price`
  - `subtitle` *(string)*: 刊头副标题
  - `chips` *(array of `{text, style}`)*: `style` 为 `"navy"` 或 `"brass"`
  - `price_meta` *(array of `{label, value, tone?}`)*: 现价右侧元信息条（`tone`: `"up"|"down"|"warn"|""`）
  - `thesis` *(string, 支持富文本)*: 核心投资论点引用块
- `verdict`:
  - `rating` *(enum, 必填)*: 必须为四选一：`"适合分批建仓"` | `"观望等回调"` | `"逢高减仓"` | `"回避"`（自动匹配绿/琥珀/红主题与四档标尺高亮）
  - `rating_en` *(string, 可选)*: 印章英文副标，默认按 `rating` 自动填充
  - `rr_label` / `rr_value` / `rr_note` / `rr_tone`: 右上角盈亏比块
  - `points` *(array of `{tone, text}`)*: 3 条决策要点（`tone`: `"green"|"amber"|"red"|"navy"`）
- `kpis` *(array of 4–5 objects)*: `{label, badge?, badge_tone?, value, value_tone?, footnote}`

### 2. `price_ladder`（Chart 1 动态 SVG + 期权期限表）
- `section_title` / `section_meta`: 章节标题与元数据
- `current_price` *(number, 可选)*: 默认回退 `meta.current_price`
- `current_price_label` / `current_price_badge` / `current_price_band_index` *(可选，未填按价格自动匹配所属价格带)*
- `high_52w` *(number, 可选)* & `high_52w_label` *(可选)*: 顶部 52 周高点虚线标记
- `bands` *(array of 1–5 objects, 从高价到低价排列)*:
  - `name` *(string)*: 如 `"⑤ 极热泡沫带"`
  - `price_range` *(string)*: 如 `"$195 – $226+"`
  - `min_price` / `max_price` *(number)*: 用于自动将 `oi_walls` 与 `current_price` 映射到对应色带
  - `val_anchor` *(string)*: 估值锚说明
  - `bullets` *(array of string, 可选, 最多 2 条)*: 补充关键锚点
  - `strategy` *(string)*: 该价位带策略定性
  - `tone` *(enum)*: `"red"` | `"amber"` | `"neutral"` | `"green"` | `"deep_green"`
- `oi_walls` *(array, 可为空以优雅降级)*:
  - `strike` *(number)*: 行权价
  - `label` *(string, 可选)*: 中轴文字（如 `"$160 铁顶"`）
  - `put_oi` / `call_oi` *(number, 原始合约张数如 `260400`)*: 自动归一化条宽并动态截断防文字碰撞
  - `put_tag` / `call_tag` *(string, 可选)*: 如 `"#1"`、`"#2铁底"`
  - `band_index` *(int 0–4, 可选)*: 显式指定所在色带，未填则按 `strike` 自动匹配
  - `highlight` *(string, 可选)*: `"major"` | `"call_major"` | `"put_major"` | `"iron"`
  - `tip` *(string, 可选)*: 悬停 Tooltip 内容
- `legend` *(array of `{color, text}`)* & `footer_hint`
- `options_term_structure` *(object, 可选)*: `{title, subtitle, straddle_col_header, rows: [{expiry, expiry_tag?, atm_iv, straddle_move, straddle_tone?, walls, meaning, highlight?}], empty_note?}`
- `volatility_callout` *(string, 可选)* & `volatility_callout_tone` (`"amber"|"red"|"navy"|"green"`)

### 3. `entry_strategy`（现货分批建仓与盈亏比面板）
- `title` / `badge` / `badge_tone`
- `tranches` *(array of 1–3 objects)*: `{label, price_range, note, style?: "green"|"brass"}`
- `rr_title` & `rr_bars` *(array)*: `{label, ratio, bar_pct (0–100), tone, color?}`
- `risk_cells` *(array of 4 objects)*: `{label, value, tone}`

### 4. `financials`（Chart 2 & Chart 3 动态 SVG + 分部 + 质量卡 + 同业表）
- `section_title` / `section_meta`
- `revenue_unit` *(默认 `"$B"`)* / `revenue_chart_title` / `revenue_chart_sub`
- `quarterly_revenue_margin` *(array of 3–8 objects)*:
  - `period` *(string)*: 如 `"FY26 Q3"` / `"FY26 Q4E"`
  - `revenue` *(number)*: 数值（单位同 `revenue_unit`）
  - `revenue_label` *(string, 可选)*: 自定义柱顶文字
  - `gross_margin_pct` *(number | null)*: 百分数（如 `62.4`；预期季度可设为 `null`）
  - `eps_label` *(string, 可选)* & `eps_tone` (`"up"|"down"|"navy"|""`)
  - `is_estimate` *(bool)*: `true` 时自动绘制斜线虚线柱 + 纯白圆角衬底标签
  - `estimate_badge_top` / `estimate_badge_sub` *(string, 可选)*: 预期柱内部白底卡片文案
  - `tooltip` *(string, 可选)*
- `cashflow_unit` *(默认 `"$B"`)* / `cashflow_chart_title` / `cashflow_chart_sub` / `cashflow_chart_sub_tone`
- `cashflow_quarters` *(array of 2–8 objects)*:
  - `period` *(string)*
  - `ocf` / `capex` / `fcf` *(number, 正负皆可；CapEx 为资本流出时传负数如 `-19.59`，正 FCF 如 NVDA 传正数即可自动调整零轴)*
  - `highlight` *(bool, 可选)* / `tooltip` *(string, 可选)*
- `segments` *(object, 兼容 1–5 个分部)*:
  - `title` / `subtitle`
  - `items`: `[{name, short_name?, share_pct, revenue, badge?, badge_tone?, detail, color?, card_tone?: "navy"|"green"|"brass"}]`
- `quality_kpis`: `{title, subtitle, items: [{label, value, tone?, desc}]}`
- `peers`: `{title, subtitle, pe_header?, gm_header?, rows: [{name, market_cap, forward_pe, pe_tone?, gross_margin, gm_tone?, note, is_target?}]}`

### 5. `sec_audit`（SEC 审计红黑榜）
- `section_title` / `section_meta`
- `cards` *(array)*: `{title, tone: "risk"|"warn"|"clear", source_badge, bullets: [string], chips: [string]}`

### 6. `consensus` & `institutional_13f` & `macro_sentiment`（第 04 节）
- `consensus`（驱动 Chart 4 动态目标价刻度 + 评级条 + 大行表）:
  - `section_title` / `section_meta` / `chart_title` / `chart_sub`
  - `current_price` / `target_low` / `target_median` / `target_mean` / `target_high` *(number；若 `target_high` 极端偏高会自动触发双斜线断轴，否则线性绘制)*
  - `highlight_target` *(可选)*: `{price, label}`
  - `ratings`: `{strong_buy, buy, hold, sell, strong_sell, summary_label?}`
  - `broker_title` / `broker_subtitle` / `broker_actions`: `[{date, firm, rating, action, target, target_tone?, upside, upside_tone?}]`
- `institutional_13f`:
  - `title` / `badge` / `badge_tone` / `footnote` / `empty_note`
  - `top_holders`: `[{rank?, name, shares, value, pct_out, change, change_tone?, highlight?}]`（为空时自动优雅降级显示占位提示）
- `macro_sentiment`:
  - `title` / `badge` / `badge_tone`
  - `cards`: `[{label, value, value_tone?, card_tone?: "red"|"amber"|"green", desc}]`（5 张卡自动采用 `3 + 2` 舒朗布局，其余数量自动自适应网格）

### 7. `catalysts_and_redlines` & `footer`
- `catalysts_and_redlines`: `{section_title, section_meta, catalysts_title, catalysts: [{date, body, critical?}], redlines_title, redlines: [string]}`
- `footer`: `{title, sources: [string], disclaimer}`

---

## 四、空值与缺失板块降级策略

- **无 CBOE 期权链（`price_ladder.oi_walls: []`）**：仍完整绘制右侧 5 档价格战略带与现价线，左右期权栏优雅显示占位提示，绝不报错。
- **无 13F 机构持仓（`institutional_13f.top_holders: []`）**：自动渲染虚线占位卡片，说明可能原因（次新股 / 非美 ADR / 数据源暂缺）。
- **无大行明细或无期权期限表**：自动隐藏空表格，不留下空表头。
- **任意分部数（1–5 个）**：占比条按实际比例归一化，过窄色块自动隐藏行内文字防溢出，下方卡片列数自适应。
