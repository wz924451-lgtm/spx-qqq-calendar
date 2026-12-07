"""Published historical benchmarks; static literature snapshot, NOT our backtest.
No pooling, no automatic probabilities, no trading signal. See each source/limitations.
"""
import csv
from pathlib import Path

AS_OF = '2026-12-07'
FOMC = 'https://www.skidmo.re/economics/documents/GKW_ReliefRalliesAfterFOMCAnnouncements-July2019.pdf'
HOLIDAY = 'https://ripbacktest.com/posts/pre-holiday-effect-spy/'
MACRO = 'https://www.exent.ai/resources/how-the-stock-market-reacts-to-the-jobs-report'
MONTH = 'https://doi.org/10.2469/faj.v64.n2.11'
MOMENTUM = 'https://doi.org/10.1016/j.jfineco.2018.05.009'
FIELDS = ('id','event','source_type','source','url','sample_period','instrument','window','sample_n','positive_n','positive_pct','mean_return_pct','mean_abs_return_pct','other_metric','limitations','checked_on')

def record(id,event,source_type,source,url,period,instrument,window,n=None,positive_n=None,positive_pct=None,mean=None,abs_mean=None,other='',limits=''):
    if positive_n is not None:
        positive_pct=round(100*positive_n/n,2)
    return dict(zip(FIELDS,(id,event,source_type,source,url,period,instrument,window,n,positive_n,positive_pct,mean,abs_mean,other,limits,AS_OF)))

ROWS = [
    record('fomc_sep','FOMC','同行评审论文','Gu/Kurov/Wolfe (2018), Table 1A',FOMC,'2012-01 至 2016-12','E-mini S&P 500 期货','决议前5至后55分钟；含SEP和记者会',21,17,mean=.485,other='研究报告年化Sharpe约1.78',limits='方向上涨比例；非QQQ/SPXW期权胜率；样本小；历史制度不同。'),
    record('fomc_no_sep','FOMC','同行评审论文','Gu/Kurov/Wolfe (2018), Table 1A',FOMC,'2012-01 至 2016-12','E-mini S&P 500 期货','决议前5至后55分钟；无SEP',19,11,mean=-.023,limits='历史无SEP组；不是当前任何会议的概率。'),
    record('nfp_day','NFP','第三方公开统计（未独立复算）','Exent (2026), 跨事件对照表',MACRO,'2015-01 至 2026-10-20','SPY 标普500代理','前收至事件交易日收盘',138,positive_pct=54,abs_mean=.86,limits='上涨率为原文四舍五入；非开盘反转；遇休市部分样本改用下个交易日。'),
    record('cpi_day','CPI','第三方公开统计（未独立复算）','Exent (2026), 跨事件对照表',MACRO,'2016-07 至 2026-10-20','SPY 标普500代理','前收至事件交易日收盘',124,positive_pct=56,abs_mean=.79,limits='上涨率为原文四舍五入；非开盘反转。'),
    record('fomc_day','FOMC','第三方公开统计（未独立复算）','Exent (2026), 跨事件对照表',MACRO,'2016-07 至 2026-10-20','SPY 标普500代理','前收至事件交易日收盘',84,positive_pct=44,abs_mean=.93,limits='所有决议，不限SEP；非决议后单独窗口。'),
    record('momentum','NFP/CPI','同行评审论文','Gao/Han/Li/Zhou (2018)',MOMENTUM,'1993-02-01 至 2013-12-31','SPY','以前收至10:00收益预测15:30至16:00收益',other='显著顺势关系；部分宏观发布日更强',limits='没有核实非农/CPI各自QQQ开盘反转率；不能当作期权胜率。'),
    record('gap_counter','NFP/CPI','第三方公开回测（未独立复算）','Backtester / Daena Digital','https://backtester.daenadigital.com/strategies/gap-fade-gap-fill/','2024-01-02 至 2024-06-28','SPY','高开超过0.5%做空；填缺口或尾盘平仓',18,positive_pct=44.4,other='累计收益-0.1%',limits='一般交易日，不是非农/CPI专门样本；规则与B不同；样本很小。'),
    record('holiday_all','HOLIDAY','第三方公开回测（未独立复算）','RIP Backtest (2026)',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','节前倒数第二日收盘至最后一日收盘',298,positive_pct=55.7,mean=.064,other='往返成本0.04%；未通过作者全部检验',limits='最后一个交易日，非两日全天；非SPXW期权。'),
    record('thanksgiving','thanksgiving','第三方公开回测（未独立复算）','RIP Backtest (2026)',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','感恩节前最后交易日，收盘至收盘',33,positive_pct=66.7,mean=.166,limits='已扣0.04%往返成本；小样本；不是黑五当天。'),
    record('christmas','christmas','第三方公开回测（未独立复算）','RIP Backtest (2026)',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','圣诞节前最后交易日，收盘至收盘',33,positive_pct=57.6,mean=.156,limits='已扣0.04%往返成本；不是圣诞后首日。'),
    record('independence','independence','第三方公开回测（未独立复算）','RIP Backtest (2026)',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','独立日前最后交易日，收盘至收盘',34,positive_pct=70.6,mean=.198,limits='已扣0.04%往返成本；小样本。'),
    record('new_year','new_year','第三方公开回测（未独立复算）','RIP Backtest (2026)',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','元旦前最后交易日，收盘至收盘',28,positive_pct=32.1,mean=-.341,limits='已扣0.04%往返成本；不是新年首个交易日的表现。'),
    record('holiday_two','HOLIDAY','第三方公开回测（未独立复算）','RIP Backtest (2026), Section 09',HOLIDAY,'1993-01-29 至 2026-10-20','SPY','节前两交易日收益变体',mean=.093,other='作者列为事后描述性对照，未通过全部检验',limits='不等于本项目从倒数第二日开盘的窗口；未核实胜率。'),
    record('holiday_old','HOLIDAY','同行评审论文','Ariel (1990)','https://doi.org/10.1111/j.1540-6261.1990.tb03731.x','1963 至 1982','美国股票市场组合','八个节前交易日',other='平均收益为普通日的9–14倍',limits='早期市场历史；不是上涨概率或期权收益。'),
    record('sep11','sep11','第三方公开统计（未独立复算）','Moby Waller (2013)','https://seekingalpha.com/article/1686742-stock-market-performance-around-september-11th-since-2002','2002 至 2012','SPX','9月11日收盘相对前收；周末移至后一个交易日',11,8,limits='本项目只统计9/11本日开市，口径不同；11个旧样本。'),
    record('month_daily','MONTH','同行评审论文','McConnell/Xu (2008)',MONTH,'1926 至 2005','美国市值加权股票组合','月末最后一日及次月前三日；日均',mean=.15,other='其他16个交易日日均-0.001%',limits='多日方向效应非最后10/30分钟波动；不能支持虚10点双买胜率。'),
    record('auction','MONTH','同行评审论文','Who trades at the close? (2023)','https://www.sciencedirect.com/science/article/pii/S1386418123000502','2010 与 2018 对照','美国股票','收盘集合竞价',other='收盘竞价占成交额2010年3.11%、2018年7.48%；指数再平衡日也未见相对成交量的明显异常价格偏离',limits='成交额不等于价格波动；非SPX点数。'),
    record('zero_dte','MONTH','公开工作论文','Almeida/Freire/Hizmeri, 0DTE Asset Pricing (2024版)','https://www.paris-december.eu/sites/default/files/papers/2024/paper-rodrigo-hizmeri.pdf','2012-01-06 至 2023-07-03','标普500 0DTE期权','日内不同时点至到期，平值双买等',other='研究发现平值双买平均收益为负',limits='非月末最后10分钟或季末30分钟，非虚10点宽跨式；不据此计算本策略胜率。'),
]
BY_ID={r['id']:r for r in ROWS}

def write_csv(out):
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    with (out/'published_benchmarks.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=FIELDS); w.writeheader(); w.writerows(ROWS)

def notes(keys):
    """keys are event IDs derived from the existing calendar, not trade signals."""
    keys=set(keys); out=[]
    for k,name in [('NFP','非农'),('CPI','CPI'),('FOMC','FOMC')]:
        if k in keys:
            r=BY_ID[k.lower()+'_day']
            out.append(f"{name}：SPY历史全日 | {r['sample_n']}次 | 上涨{r['positive_pct']}% | 平均绝对涨跌{r['mean_abs_return_pct']:.2f}%（Exent，非期权收益）")
    if keys & {'NFP','CPI'}:
        out.append('开盘反转B：无同口径QQQ胜率；普通SPY高开做空公开小样本18笔，胜率44.4%（非事件日专测）。')
    if 'FOMC' in keys:
        out.append('Gu等2012–16：ES决议前5至后55分，有SEP 17/21上涨(80.95%)、均值+0.485%；无SEP 11/19、均值-0.023%。不是本次胜率。')
    if 'MONTH' in keys:
        out.append('月末公开对照：1926–2005月末至次月前三日日均+0.15%；不等于末10/30分钟大波动。虚10点双买收益及胜率尚无同口径统计。')
    for k,name in [('thanksgiving','感恩节'),('christmas','圣诞'),('independence','独立日'),('new_year','元旦')]:
        if k in keys:
            r=BY_ID[k]
            out.append(f"{name}前最后交易日：SPY 1993–2026样本{r['sample_n']}次，扣成本盈利比例{r['positive_pct']}%，平均{r['mean_return_pct']:+.3f}%（非节后/两日/期权）。")
    if 'HOLIDAY' in keys:
        out.append('节前对照：SPY 298笔、扣成本55.7%盈利；两日变体均值+0.093%（第三方，非独立验证）。')
    if 'sep11' in keys:
        out.append('9·11公开旧样本：SPX 2002–12，8/11上涨（72.73%）；周末用次日，和本项目口径不同。')
    if keys & {'black_friday','post_christmas','new_year_first'}:
        out.append('节后/新年首日：不使用节前上涨率冒充；同口径胜率待统计。')
    return out

def self_test():
    assert len({r['id'] for r in ROWS})==len(ROWS)
    assert all(r['url'].startswith('https://') and r['limitations'] for r in ROWS)
    assert BY_ID['fomc_sep']['positive_pct']==80.95
    assert BY_ID['new_year']['mean_return_pct']<0
    assert not notes([])
    assert all('SEP' not in x for x in notes(['CPI']))
    assert any('72.73%' in x for x in notes(['sep11']))
    assert not any('55.7%' in x for x in notes(['black_friday']))
    print('PASS: published benchmarks, source fields, separate events and metrics.')
