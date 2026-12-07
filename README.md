# SPX 日历研究 V1.5

一个公开代码仓库、一个运行入口、一个 GitHub Actions 工作流。独立统计原有假设及节前效应对照，不自动下单。

| 模型 | 时间（美东，正常收盘） | 研究结构 |
|---|---|---|
| 宏观事件 | 非农、CPI 08:30；FOMC 通常14:00及14:30（美东） | QQQ主观察、SPX辅助；非农/CPI开盘缺口反转研究 |
| 普通月末 | 最后10分钟（15:50） | SPXW 0DTE 上下虚值10点双买 |
| 季末 3/6/9/12月 | 最后30分钟（15:30） | SPXW 0DTE 上下虚值10点双买，不重复普通月末 |
| 节前效应对照 | 元旦、独立日、感恩节、圣诞节前两个实际交易日 | 标的价格上涨研究；不新增买入指令 |
| 特殊日期 | 前一交易日正常交易时段内观察低点，至目标交易日收盘 | 目标日到期 SPXW 做多候选，具体行权价待真实期权回测 |

特殊日期：9·11（只在9月11日本身开市才纳入）、感恩节前交易日、黑色星期五、圣诞节前最后交易日、圣诞节后首个交易日、独立日前最后交易日、新年首个交易日。节日前、后作为独立事件统计。目标日与月末重合时提醒列出两种研究事件，不自动重复下单。节假日和半日按 XNYS 交易日历处理，SPXW 交易与到期安排仍以 Cboe 为准。

## 公开研究参考：Pre Holiday Effect

参考 QuantConnect [Pre Holiday Effect](https://www.quantconnect.com/research/15301/pre-holiday-effect/) 的公开研究思想，不直接复制其代码。原页面展示的是未来两个自然日内判断节日的示例；本版独立实现为四个原有节假日前的两个实际交易日，从倒数第二个交易日开盘至最后一个交易日收盘统计标的表现（与原算法不是完全相同的回测）。9·11仍为独立日期研究，不视为休市节日。原有特殊日期低点观察、月末及季末规则不变。09:17 节日提醒在两日窗口内附带独立对照标签，不新增定时任务、不自动买入。

## V1.5：第三方历史统计（暂不接入行情）
 
- 静态资料库 `published_stats.py` 和 `published_benchmarks.csv` 保存18条外部公开统计，标注市场、时间、样本、指标、来源和限制。没有独立复算其历史行情，不把不同市场、窗口的样本合并。
- 原工作流、运行时间、A/B观点、虚10点候选和节日规则不变；相关日期的通知会自动附上相应历史统计，未验证的胜率继续标为未知。不会把SPY、ES方向胜率视为QQQ/SPXW期权胜率。
- 宏观数据：Exent跨事件表截至2026-10-20，SPY方向及全日绝对涨跌；Gu等2018的ES FOMC研究（表1A，含SEP 17/21上涨、均值+0.485%，无SEP 11/19上涨、均值-0.023%）；一般高开反转小样本的负面结果也保留。
- 节日：RIP Backtest 1993–2026 的节前最后一日回测，扣0.04%往返成本。与本项目节日前两个实际交易日开盘到收盘不同；新年节前效果为负。9·11旧统计周末顺延，与本项目只统计本日开市不同。
- 月末：历史四日月初/月末效应、收盘竞价成交额及0DTE双买研究只作背景；没有核实SPX最后10/30分钟虚10点双买的历史胜率，不填数字。
- 单独导出资料库（不需API、不需价格数据）：`python spx_calendar.py --mode published-stats --out results`。实际行情回测时同时输出独立的 `published_benchmarks.csv`，不混入项目自身样本统计。
- 如果V1.4已经安装，只更新根目录 `spx_calendar.py`、`README.md`，新增 `published_stats.py` 和 `published_benchmarks.csv`，工作流和密钥不必修改；手动选择 self-test 验证。
 
## 宏观事件双观点（QQQ主观察 / SPX辅助）

A：公开研究参考（独立实现，非保证高胜率）
- 非农/CPI：参考 Gao 等人 2018 年[日内动量研究](https://doi.org/10.1016/j.jfineco.2018.05.009)。用前收盘到10:00的变化方向，尾盘最后30分钟同方向的标的参考表现。原研究对象主要是SPY，不是近期QQQ期权。
- FOMC：参考[经济预测与记者会的上涨效应](https://www.sciencedirect.com/science/article/pii/S0927539818300604)，仅核实有SEP（经济预测摘要）的决议日，13:55至14:55做多标的作为对照。原论文使用E-mini标普500期货，原样本年化Sharpe约1.78，不是胜率。2027年新版日历未明确SEP，A不自行推定。
- 没有可核实的证据表明A在近期QQQ末日期权中高胜率。

B：自定义确认方案
- 非农/CPI：前收盘与09:30开盘形成缺口，先建立09:30–09:35开盘区间。高开仅研究随后5分钟K线收盘跌破区间低点；低开仅研究随后5分钟K线收盘突破区间高点。最晚10:30确认，下一分钟开盘作参考，11:00收盘前最后一根分钟K收盘价作结束参考。没有信号就不假设成交。
- FOMC：等14:30记者会，建立14:30–14:35区间，之后5分钟K线收盘突破上/下沿才观察相应方向，最晚15:15确认，下一分钟开盘参考，15:30结束参考。不根据第一波方向盲猜。
- 两种观点均使用完整窗口；任何缺失K线不假设交易。以标的方向是否命中和有符号涨跌、最大不利波动为指标，不计算期权收益、没有实际成交模拟。QQQ/SPX结果独立，配对表显示是否同方向，SPX不是强制交易过滤条件。

新增输出 `macro_views.csv`（每个事件、观点的样本）、`macro_views_summary.csv`（分组方向命中率）、`macro_views_paired.csv`（QQQ/SPX交叉观察）。同时保留V1.3原始宏观统计及其他SPX日历规则。

## 宏观事件日期及基础统计

非农和 CPI 的假设：当日09:30常规交易开盘价对上一实际交易日收盘价为正缺口时，统计开盘后回落；负缺口时统计回升。分别测量开盘后5、15、30、60、90分钟收盘相对开盘是否反向，以及是否触及前收盘价填补缺口，二者独立；零缺口不算反转，缺失数据跳过。此为用户观察提出的研究假设，不代表已验证胜率。FOMC 只研究决议后15、30、60分钟波动，不混用开盘缺口。可在回测中提供可选 `--gap-min-pct 0.1` 排除小缺口（单位百分比），默认0。

日期采用截至2026-12-07核对的官方2026及2027日历快照：[非农](https://www.bls.gov/schedule/news_release/empsit.htm)、[CPI](https://www.bls.gov/schedule/news_release/cpi.htm)、[FOMC](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm)。[美联储2027修订公告](https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm) 将10月26–27日列为策略讨论会议，本版不作为利率决议。预计时间以最新官方公告为准。2027年日期暂定，若延期须更新 `macro_events.py`，2027年底后不继续推算。仅提醒不下单。

非农/CPI 日期美东07:17提前检查，FOMC 13:17检查。仅事件日推送，市场休市仍可发布宏观数据，但不假设正常交易。GitHub可能延时或漏跑，不用于实时执行。

宏观回测（QQQ主，SPX可选对照）：

```bash
python spx_calendar.py --mode macro-backtest --qqq-bars qqq_1min.csv --bars spx_1min.csv --out macro_results
```

输出 `macro_events.csv`、`macro_summary.csv`、`macro_paired.csv`、`macro_skipped.csv`。同一日期及窗口的QQQ/SPX才配对；分别汇总NFP、CPI、FOMC，非农与CPI按高开、低开、平开区分。未接入实时行情，未进行真实数据回测。

## GitHub 中文界面安装

1. 创建公有仓库，例如 `spx-calendar`。
2. 解压后将 `spx_calendar.py`、`published_stats.py`、`published_benchmarks.csv`、`macro_events.py`、`month_end.py`、`requirements.txt`、`README.md` 上传到仓库根目录。
3. 如果隐藏目录未上传，在仓库根目录「添加文件 → 创建新文件」，文件名输入 `.github/workflows/spx_calendar.yml`，粘贴本包该文件完整内容并提交。
4. 如需 Discord：设置 → 机密和变量 → Actions → 新的存储库密钥，名称 `DISCORD_WEBHOOK`，值为你自己的 webhook。不要把密钥放在源代码、公开文件或聊天截图。
5. 行动 → SPX calendar research → 运行工作流，先选择 self-test（模拟测试），再选择 test-notification（只发送测试消息）。

同一工作流每天美东09:17检查特殊日期，11:17检查月末和季末，仅相关日期发送提醒。特殊日期前一交易日不再等尾盘，正常交易时段（通常09:30–16:00，半日按日历）全天由人工观察低点；不开启自动下单。该提醒用于提前准备，而不是15:50/15:30实时下单信号；GitHub Actions 有延迟、漏跑可能。长期无活动的公共仓库也可能停用定时任务，需检查 Actions。未配置 webhook 时仅显示日志。

## 回测

在本地安装 Python 3.12，执行：

```bash
pip install -r requirements.txt
python spx_calendar.py --mode self-test
python spx_calendar.py --mode calendar --date 2026-12-31
python spx_calendar.py --mode backtest --bars spx_1min.csv --out results
```

真实行情 CSV 格式：timestamp,open,high,low,close，时间戳默认代表分钟开始并带时区。结束标注使用 --bar-end；无时区使用 --tz America/New_York。不要使用 SPY/ES 冒充 SPX。若有独立交易日历 CSV 可用 --calendar，必须覆盖完整研究月份；需确保日期完整、正确。
可选 `--spy-bars spy_1min.csv`：独立加入原研究标的 SPY 的同窗口对照；不替代 SPX 数据，使用相同时间戳格式及交易日历。
可选 --features extra.csv：timestamp,stock_bond_gap_pct,moc_imbalance_usd，必须是真实当时可获得的数据。
公开仓库不应上传有授权限制的历史行情、密钥或真实交易记录。

结果 CSV：
- month_end_events / summary：10、15、20、30、40点触及和收盘偏离概率
- month_end_analogs / probability_check：只用过去样本匹配，比较预测与历史均值的 Brier 分数
- holiday_events / summary：保留前一交易日收盘基准，并新增完整前一交易日的低点（仅事后统计）、可确认低点候选及其至目标日收盘的表现。研究候选为首个严格5分钟局部低点，左右各2根，右侧确认后下一分钟开盘为标的参考价；无候选不假设成交。不将事后最低价当实际入场价，不把该候选强制作为交易规则。
- preholiday_events / summary / skipped：两交易日标的涨跌、首日/次日/隔夜收益和不利波动；SPX 与可选 SPY 分开汇总，缺失分钟跳过，日历边界不完整不推断。
- month_end_skipped / holiday_skipped：缺失行情样本，避免把不完整日期纳入统计

## 局限

此版没有接入实时或历史 SPX 数据源，也没有真实历史 SPXW 期权买卖报价/结算值；不计算期权盈亏、不发布大波动交易信号。日线收盘参考使用最后一分钟K线收盘价，不能视为保证可成交或官方结算价。日期效应不等于盈利优势。模拟测试仅验证计算逻辑，不能证明策略有效。
