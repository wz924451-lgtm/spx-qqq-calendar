#!/usr/bin/env python3
"""SPX 日历研究：月末/季末大波动 + 特殊日期单日方向统计。
不下单。无实时行情时只发送日期提醒，不声称已预测涨跌或波动。
"""
import argparse
import json
import os
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
import numpy as np
import pandas as pd
import month_end as me
import macro_events as macro
import published_stats as published
import holiday_qqq as hq

NY=me.NY

def exchange_schedule(start,end):
    import exchange_calendars as xc
    ex=xc.get_calendar('XNYS',start=str(start),end=str(end))
    s=ex.schedule.loc[str(start):str(end)]
    op='open' if 'open' in s else 'market_open'
    cl='close' if 'close' in s else 'market_close'
    return pd.DataFrame({'date':s.index.date,'open':pd.to_datetime(s[op].to_numpy(),utc=True).tz_convert(NY),
                         'close':pd.to_datetime(s[cl].to_numpy(),utc=True).tz_convert(NY)})

def observed(d):
    return d-timedelta(days=1) if d.weekday()==5 else d+timedelta(days=1) if d.weekday()==6 else d

def thanksgiving(y):
    d=date(y,11,1)
    return d+timedelta(days=(3-d.weekday())%7+21)

def holiday_events(cal):
    """回测按事件分类；9/11遇休市跳过，不把下一日冒充9/11。"""
    cal=cal.sort_values('date').reset_index(drop=True)
    dates=list(cal.date); lookup={d:i for i,d in enumerate(dates)}
    if not dates: return []
    ev=[]
    def add(name,d):
        i=lookup.get(d,-1)
        if i>0:
            prev=cal.iloc[i-1]; row=cal.iloc[i]
            ev.append(dict(event=name,target_date=d,layout_date=prev.date,layout_open=prev.open,layout_close=prev.close,
                           target_open=row.open,target_close=row.close))
    def adjacent(anchor,before_name=None,after_name=None):
        # 不用研究区间边缘不完整的日期推断节日前后。
        if not (dates[0]<anchor<dates[-1]): return
        before=[d for d in dates if d<anchor]; after=[d for d in dates if d>anchor]
        if anchor in lookup: return  # 日历异常或节日并未休市
        if before_name and before: add(before_name,before[-1])
        if after_name and after: add(after_name,after[0])
    for y in range(dates[0].year,dates[-1].year+1):
        add('sep11',date(y,9,11))
        adjacent(thanksgiving(y),'thanksgiving_eve','black_friday')
        adjacent(observed(date(y,12,25)),'christmas_eve','post_christmas')
        adjacent(observed(date(y,7,4)),'independence_eve')
        # NYSE can remain open on Dec 31 when Jan 1 is Saturday.
        if dates[0]<date(y,1,1):
            first=next((d for d in dates if d.year==y and d.month==1),None)
            if first: add('new_year_first',first)
    return sorted(ev,key=lambda r:(r['target_date'],r['event']))

# Reference idea (not copied code): QuantConnect, Pre Holiday Effect
# https://www.quantconnect.com/research/15301/pre-holiday-effect/
# Adaptation: use two actual exchange sessions, not a two-calendar-day lookahead.
PREHOLIDAY_LABELS={'new_year':'元旦','independence':'独立日','thanksgiving':'感恩节','christmas':'圣诞节'}

PREHOLIDAY_LABELS.update(hq.EXTRA)

def preholiday_windows(cal):
    """Two actual sessions before each of the ten covered exchange holidays.
    Require surrounding calendar coverage; do not infer closure from missing bars.
    """
    cal=cal.sort_values('date').reset_index(drop=True)
    dates=list(cal.date)
    if not dates: return []
    windows=[]
    for year in range(dates[0].year,dates[-1].year+1):
        anchors={'new_year':observed(date(year,1,1)),
                 'independence':observed(date(year,7,4)),
                 'thanksgiving':thanksgiving(year),
                 'christmas':observed(date(year,12,25))}
        anchors.update(hq.closures(year))
        for holiday,anchor in anchors.items():
            if not (dates[0]<anchor<dates[-1]) or anchor in dates: continue
            before=cal[cal.date<anchor]
            if len(before)<2: continue
            first,last=before.iloc[-2],before.iloc[-1]
            if (anchor-last.date).days>5 or (cal[cal.date>anchor].iloc[0].date-anchor).days>5: continue
            windows.append(dict(holiday=holiday,holiday_date=anchor,
                                first_date=first.date,last_date=last.date,
                                first_open=first.open,first_close=first.close,
                                last_open=last.open,last_close=last.close))
    return sorted(windows,key=lambda x:x['holiday_date'])

def preholiday_backtest(bars,cal,symbol='SPX'):
    """Independent underlying-price benchmark, open of T-2 to close of T-1."""
    events=[]; skipped=[]
    for e in preholiday_windows(cal):
        idx1=pd.date_range(e['first_open'],e['first_close']-pd.Timedelta(minutes=1),freq='min')
        idx2=pd.date_range(e['last_open'],e['last_close']-pd.Timedelta(minutes=1),freq='min')
        idx=idx1.append(idx2)
        if not idx.isin(bars.index).all():
            skipped.append(dict(symbol=symbol,holiday=e['holiday'],holiday_date=e['holiday_date'],
                                reason='missing_preholiday_session_or_minute'))
            continue
        day1=bars.loc[idx1]; day2=bars.loc[idx2]; block=bars.loc[idx]
        entry=float(day1.open.iloc[0]); middle=float(day1.close.iloc[-1])
        next_open=float(day2.open.iloc[0]); exit_price=float(day2.close.iloc[-1])
        events.append(dict(**e,symbol=symbol,entry_reference=entry,exit_reference=exit_price,
                           first_day_pct=(middle/entry-1)*100,
                           overnight_pct=(next_open/middle-1)*100,
                           last_day_pct=(exit_price/next_open-1)*100,
                           return_pct=(exit_price/entry-1)*100,up=int(exit_price>entry),
                           max_adverse_pct=max(0.,(1-float(block.low.min())/entry)*100),
                           max_favorable_pct=max(0.,(float(block.high.max())/entry-1)*100)))
    df=pd.DataFrame(events)
    summary=[]
    if not df.empty:
        for (sym,holiday),g in df.groupby(['symbol','holiday']):
            summary.append(dict(symbol=sym,holiday=holiday,samples=len(g),
                                up_rate=g.up.mean(),mean_return_pct=g.return_pct.mean(),
                                median_return_pct=g.return_pct.median(),
                                mean_first_day_pct=g.first_day_pct.mean(),
                                mean_last_day_pct=g.last_day_pct.mean(),
                                mean_overnight_pct=g.overnight_pct.mean(),
                                median_adverse_pct=g.max_adverse_pct.median()))
    return df,pd.DataFrame(summary),pd.DataFrame(skipped,columns=['symbol','holiday','holiday_date','reason'])

def confirmed_low_candidate(prior):
    """研究候选：首个严格5分钟局部低点，左右各2根；右侧收盘后下一根1分钟开盘作参考。
    不以事后最低点当成交价；无确认则不产生候选。不用于实时下单。
    """
    if len(prior)<26: return None
    # The input is a complete session aligned from its exchange open.
    n=len(prior)//5
    if n<5: return None
    lows=prior.low.iloc[:n*5].to_numpy().reshape(n,5).min(axis=1)
    for i in range(2,n-2):
        if all(lows[i]<lows[j] for j in (i-2,i-1,i+1,i+2)):
            k=(i+3)*5 # both right-side 5m candles have closed
            if k<len(prior):
                return prior.index[k],float(prior.open.iloc[k]),float(lows[i])
    return None

def holiday_backtest(bars,cal):
    events=[]; skipped=[]
    for e in holiday_events(cal):
        t=pd.Timestamp(e['target_open']); c=pd.Timestamp(e['target_close'])
        prev=pd.Timestamp(e['layout_close'])-pd.Timedelta(minutes=1)
        idx=pd.date_range(t,c-pd.Timedelta(minutes=1),freq='min')
        if prev not in bars.index or not idx.isin(bars.index).all():
            skipped.append({'event':e['event'],'target_date':e['target_date'],'reason':'missing_prior_close_or_target_minutes'}); continue
        anchor=float(bars.loc[prev,'close']); day=bars.loc[idx]
        op=float(day.open.iloc[0]); cl=float(day.close.iloc[-1])
        maxup=float(day.high.max())-anchor; maxdown=anchor-float(day.low.min())
        r=dict(**e,entry_reference_spx=anchor,target_open_spx=op,target_close_spx=cl,
               overnight_points=op-anchor,intraday_points=cl-op,close_points=cl-anchor,
               overnight_pct=(op/anchor-1)*100,intraday_pct=(cl/op-1)*100,close_pct=(cl/anchor-1)*100,
               max_up_points=maxup,max_down_points=maxdown,
               high_time=day.high.idxmax().isoformat(),low_time=day.low.idxmin().isoformat(),
               up=int(cl>anchor))
        # The original previous-close reference remains the control group.
        # Whole layout-session low is hindsight only, not an executable entry.
        prior_idx=pd.date_range(pd.Timestamp(e['layout_open']),prev,freq='min')
        r['layout_complete']=int(prior_idx.isin(bars.index).all())
        r['confirmed_low_candidate']=0
        if r['layout_complete']:
            layout=bars.loc[prior_idx]
            r['hindsight_day_low']=float(layout.low.min())
            candidate=confirmed_low_candidate(layout)
            if candidate:
                ct,cp,pl=candidate
                r.update(confirmed_low_candidate=1,candidate_time=ct.isoformat(),
                         candidate_reference_spx=cp,candidate_pivot_low=pl,
                         candidate_to_target_close_points=cl-cp,
                         candidate_to_target_close_pct=(cl/cp-1)*100,
                         candidate_max_adverse_points=max(0.,cp-min(float(layout.loc[ct:].low.min()),float(day.low.min()))))
        for n in (10,20,30,40):
            r[f'close_up_{n}']=int(cl-anchor>=n)
            r[f'touch_up_{n}']=int(maxup>=n)
        events.append(r)
    df=pd.DataFrame(events)
    summaries=[]
    if not df.empty:
        for name,g in df.groupby('event'):
            complete=g[g.layout_complete==1]
            picks=g[g.confirmed_low_candidate==1]
            summaries.append(dict(event=name,samples=len(g),layout_complete_samples=len(complete),candidate_samples=len(picks),
                  candidate_up_rate=(picks.candidate_to_target_close_points>0).mean() if len(picks) else np.nan,
                  candidate_mean_close_pct=picks.candidate_to_target_close_pct.mean() if len(picks) else np.nan,
                  up_rate=g.up.mean(),mean_close_pct=g.close_pct.mean(),
                  median_close_pct=g.close_pct.median(),mean_overnight_pct=g.overnight_pct.mean(),
                  mean_intraday_pct=g.intraday_pct.mean(),median_max_up_points=g.max_up_points.median(),
                  median_max_down_points=g.max_down_points.median(),
                  **{f'close_up_{n}_rate':g[f'close_up_{n}'].mean() for n in (10,20,30,40)},
                  **{f'touch_up_{n}_rate':g[f'touch_up_{n}'].mean() for n in (10,20,30,40)}))
    return df,pd.DataFrame(summaries),pd.DataFrame(skipped,columns=['event','target_date','reason'])

LABELS={'sep11':'9·11纪念日','thanksgiving_eve':'感恩节前','black_friday':'黑色星期五',
        'christmas_eve':'圣诞节前','post_christmas':'圣诞节后','independence_eve':'独立日前','new_year_first':'新年首个交易日'}

# Historical calendar-date gap study: raw regular-session open versus previous close.
# Exact calendar dates, not rolled; 2024–2026 sample, not a trading signal.
GAP_WATCH = {
    (4, 2): (
        'QQQ / IWM 连续三年低开超过1%',
        'QQQ：2024 -1.09%，2025 -1.39%，2026 -1.77%',
        'IWM：2024 -1.23%，2025 -1.37%，2026 -1.85%',
    ),
    (7, 31): (
        'QQQ 连续三年高开超过1%',
        'QQQ：2024 +2.26%，2025 +1.15%，2026 +1.25%',
        '另外，2022–2026年7月最后交易日5/5高开，其中3/5超过1%。',
    ),
}

def gap_date_reminders(cal, today):
    """One notice on the preceding actual exchange session; never roll the target."""
    days=sorted(set(cal.date))
    if today not in days:
        return []
    lines=[]
    for (month,day),details in GAP_WATCH.items():
        target=date(today.year,month,day)
        previous=[d for d in days if d<target]
        if not previous or today!=previous[-1]:
            continue
        status='目标日正常开市，请届时核对实际跳空方向及幅度。' if target in days else '目标日休市，仅回顾历史，不顺延、不作为交易信号。'
        lines.append(f"**ETF 跳空观察｜{target:%m/%d} 前一交易日提醒**\n"
                     +'\n'.join(details)+f"\n{target} {status}\n"
                     "跳空=当日开盘价/上一实际交易日收盘价−1。历史样本仅三年，非期权收益或买卖指令。")
    return lines

def reminders(cal,today,scope='all'):
    cal=cal.sort_values('date')
    if today not in set(cal.date): return []
    lines=[]
    months=cal.groupby(pd.to_datetime(cal.date).dt.to_period('M'))
    for _,g in months:
        r=g.iloc[-1]
        if r.date==today and scope in ('all','month'):
            q=today.month in (3,6,9,12)
            t=pd.Timestamp(r.close)-pd.Timedelta(minutes=30 if q else 10)
            lines.append(f"SPX / QQQ｜{'季末30分钟' if q else '普通月末10分钟'}｜{t:%H:%M} ET｜观察当日到期双买")
            close=pd.Timestamp(r.close)
            entry=close-pd.Timedelta(minutes=22)
            exit_start=close-pd.Timedelta(minutes=5)
            cancel=close-pd.Timedelta(minutes=2)
            last=close-pd.Timedelta(minutes=1)
            def clocks(at):
                return f"{at:%H:%M}（北京 {at.tz_convert('Asia/Shanghai'):%m/%d %H:%M}）"
            lines[-1]+=(
                f"\n\n**MU 月末模拟｜美东 {close:%H:%M} 收盘**"
                "\n仅当日到期，每组 1 Call + 1 Put，合计限价 ≤ $200（组合报价 ≤ $2.00）。"
                "\n手动核对到期日和两腿报价。无当日合约、超限或无法确认就跳过。"
                f"\n\n🟣 **A｜{clocks(entry)}** 两侧各虚值 $10。"
                f"\n{exit_start:%H:%M} 起平仓，不持有至到期。"
                f"\n\n🔵 **B｜{clocks(exit_start)}** 同行权价平值双买。"
                f"\n{clocks(cancel)} 撤销未成交部分，不追价。"
                f"\n{clocks(last)} 开始平仓，确认成交，临近收盘可能无法平仓。"
                "\n对照测试｜B 时段可手动记录两侧各虚值 $5 的报价，沿用相同限价和时间，不额外开仓。"
                "\n两方案独立模拟，不自动下单。"
            )
    for e in holiday_events(cal):
        if scope not in ('all','holiday'): continue
        target=e['target_date']
        if e['layout_date']==today:
            lines.append(f"{LABELS[e['event']]}｜**偏多观察**\n正常交易时段全天观察低点，不必等尾盘\n目标日 {target:%m/%d} {pd.Timestamp(e['target_close']):%H:%M} 收盘\n候选期权 {target:%m/%d} 到期（以实际合约为准）")
        if target==today:
            lines.append(f"{LABELS[e['event']]}｜**今日为目标日**\n{pd.Timestamp(e['target_close']):%H:%M} 收盘，本次观察结束，不跨日持仓")
    if scope in ('all','holiday'):
        for e in preholiday_windows(cal):
            if today in (e['first_date'],e['last_date']):
                stage='倒数第二个交易日' if today==e['first_date'] else '最后一个交易日'
                if e['holiday'] in hq.EXTRA:
                    lines.append(f"{PREHOLIDAY_LABELS[e['holiday']]}｜{e['holiday_date']:%m/%d} 休市，节前最后交易日 {e['last_date']:%m/%d} 美东 12:00 观察做多")
                    continue
                lines.append(f"节前对照｜{PREHOLIDAY_LABELS[e['holiday']]} {e['first_date']:%m/%d}–{e['last_date']:%m/%d}（{stage}）｜偏多")
    return lines

# Rates compare the close before the first session with the final close.
# Long samples: Stock Trader's Almanac July 2026 newsletter, Nov 24 2026
# December Outlook p.21, and LPL's 2025 Santa Claus Rally research.
LONG_RATES = {
    'july': '2005–25 90.5%（19/21）',
    'nas_july': '2005–25 85.7%（18/21）',
    'thanksgiving_eve': '1952–2025 77.0%（57/74）',
    'black_friday': '1952–2025 71.6%（53/74）',
    'thank_pair': '1952–2025 85.1%（63/74）',
    'santa': '1950起至2025年报告 78%',
}
SEASON_NAMES = {**LABELS, 'july':'7月首日','nas_july':'7月首日',
                'thank_pair':'感恩节周三至周五','santa':'圣诞行情（年末5日＋年初2日）',
                'new_year_eve':'元旦前最后交易日'}

def season_windows(cal):
    days=sorted(cal.date)
    positions={d:i for i,d in enumerate(days)}
    events=[(e['event'],e['layout_date'],e['target_date'],e['target_date'])
            for e in holiday_events(cal)]
    for year in sorted({d.year for d in days}):
        july=[d for d in days if d.year==year and d.month==7]
        if july and positions[july[0]]:
            for key in ('july','nas_july'):
                events.append((key,days[positions[july[0]]-1],july[0],july[0]))
        th=thanksgiving(year)
        wed,fri=th-timedelta(days=1),th+timedelta(days=1)
        if positions.get(wed) and fri in positions:
            events.append(('thank_pair',days[positions[wed]-1],wed,fri))
        dec=[d for d in days if d.year==year and d.month==12]
        jan=[d for d in days if d.year==year+1 and d.month==1]
        if len(dec)>=6 and len(jan)>=2:
            events.append(('santa',dec[-6],dec[-5],jan[1]))
            if date(year+1,1,1).weekday()!=5:
                events.append(('new_year_eve',dec[-2],dec[-1],dec[-1]))
    return sorted(events,key=lambda event:event[2])

FRED_URL='https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500,NASDAQCOM'

def season_results(data):
    data=data.copy()
    data.index=pd.to_datetime(data.index).date
    cal=exchange_schedule(date(2016,12,1),date(max(data.index).year+1,1,31))
    results={key:{} for key in SEASON_NAMES}
    for key,base,start,end in season_windows(cal):
        if start.year<2017: continue
        series=data['NASDAQCOM' if key=='nas_july' else 'SP500']
        a,b=series.get(base),series.get(end)
        if pd.notna(a) and pd.notna(b) and a>0 and b>0:
            results[key][start.year]=int(b>a)
    return results

# FRED through 2026-12-23. Start year -> positive close-to-close return.
SNAPSHOT={'black_friday': {2017: 1, 2018: 0, 2019: 0, 2020: 1, 2021: 0, 2022: 0, 2023: 1, 2024: 1, 2025: 1, 2026: 1},
 'christmas_eve': {2017: 0, 2018: 0, 2019: 0, 2020: 1, 2021: 1, 2022: 1, 2023: 1, 2024: 1, 2025: 1},
 'independence_eve': {2017: 1, 2018: 0, 2019: 1, 2020: 1, 2021: 1, 2022: 1, 2023: 1, 2024: 1, 2025: 1, 2026: 1},
 'july': {2017: 1, 2018: 1, 2019: 1, 2020: 1, 2021: 1, 2022: 1, 2023: 1, 2024: 1, 2025: 0, 2026: 0},
 'nas_july': {2017: 0, 2018: 1, 2019: 1, 2020: 1, 2021: 1, 2022: 1, 2023: 1, 2024: 1, 2025: 0, 2026: 0},
 'new_year_eve': {2017: 0, 2018: 1, 2019: 1, 2020: 1, 2022: 0, 2023: 0, 2024: 0, 2025: 0},
 'new_year_first': {2017: 1, 2018: 1, 2019: 1, 2020: 1, 2021: 0, 2022: 1, 2023: 0, 2024: 0, 2025: 0, 2026: 1},
 'post_christmas': {2017: 0, 2018: 1, 2019: 1, 2020: 1, 2021: 1, 2022: 0, 2023: 1, 2024: 0, 2025: 0},
 'santa': {2017: 1, 2018: 1, 2019: 1, 2020: 1, 2021: 1, 2022: 1, 2023: 0, 2024: 0, 2025: 0},
 'sep11': {2017: 1, 2018: 1, 2019: 1, 2020: 1, 2023: 1, 2024: 1, 2025: 1, 2026: 1},
 'thank_pair': {2017: 1, 2018: 0, 2019: 1, 2020: 1, 2021: 0, 2022: 1, 2023: 1, 2024: 1, 2025: 1, 2026: 1},
 'thanksgiving_eve': {2017: 0, 2018: 1, 2019: 1, 2020: 0, 2021: 1, 2022: 1, 2023: 1, 2024: 0, 2025: 1, 2026: 0}}

def updated_results():
    results={k:v.copy() for k,v in SNAPSHOT.items()}
    try:
        with urlopen(FRED_URL,timeout=8) as response:
            current=season_results(pd.read_csv(response,index_col=0))
        for key,values in current.items():
            results[key].update(values)
    except Exception as exc:
        print('FRED unavailable, using dated snapshot',type(exc).__name__)
    return results

def rate_text(values, first, last):
    sample=[v for y,v in values.items() if first<=y<=last]
    if not sample: return f'{first}–{last} 无样本'
    n=sum(sample)
    return f'{first}–{last} {n/len(sample):.1%}（{n}/{len(sample)}）'

def season_lines(cal,today,scope,results=None):
    due=[w for w in season_windows(cal) if today==w[2] or
         (scope!='noon' and today==w[1])]
    if not due or (scope=='noon' and not any(
            today==w['last_date'] for w in preholiday_windows(cal))): return []
    if results is None: results=updated_results()
    lines=[]
    for key,base,start,end in due:
        index='纳斯达克综合指数' if key=='nas_july' else '标普500'
        tag='提前一天' if today==base else '今日开始'
        last=start.year-1
        values=results[key]
        history=LONG_RATES.get(key) if last>=2025 else None
        if not history: history=rate_text(values,2017,last) if last>=2017 else '无样本'
        recent=rate_text(values,last-4,last)
        title=f"**{tag}｜{SEASON_NAMES[key]} · {index}**"
        period=f"{base:%m/%d} 收盘 → {end:%m/%d} 收盘"
        lines.append(f"{title}\n{period}\n历史上涨 {history}\n近5年 {recent}")
    lines[-1]+='\n按起始年统计，仅计有效指数样本，不代表午盘或期权胜率。'
    return lines


def session_notice(cal, today, scope):
    rows=cal[cal.date==today]
    if rows.empty: return []
    close=pd.Timestamp(rows.iloc[0].close)
    def clocks(t):
        return f"美东 {t:%H:%M}（北京 {t.tz_convert('Asia/Shanghai'):%m/%d %H:%M}）"
    lines=[]
    if scope in ('holiday','all','noon'):
        for e in preholiday_windows(cal):
            if today==e['last_date']:
                noon=close.replace(hour=12,minute=0)
                lines.append(f"**{PREHOLIDAY_LABELS[e['holiday']]}前最后交易日｜QQQ 做多计划**\n⏰ {clocks(noon)}")
    if scope=='noon' and not lines: return []
    if lines or (scope in ('holiday','all') and any(
            today==e['first_date'] for e in preholiday_windows(cal))):
        lines.append("📚 **公开策略参考（与 QQQ 午盘计划分开）**\n"
                     "QuantConnect｜未来两个自然日内有假日就持有 SPY，其余时间空仓。\n"
                     "StockCharts｜短线示例为节前买股，节后首个交易日开盘卖出。")
    if close.hour<16 or lines:
        label='🚨 今日半日市' if close.hour<16 else '今日正股'
        lines.insert(0,f"**{label}｜{clocks(close)}收盘**")
    return lines

def send_discord(message):
    hook=os.getenv('DISCORD_WEBHOOK','').strip()
    if not hook: raise RuntimeError('DISCORD_WEBHOOK 未配置')
    # No URL or response body in logs (webhook URL is a credential).
    try:
        req=Request(hook,data=json.dumps({'content':message,'allowed_mentions':{'parse':[]}},ensure_ascii=False).encode(),headers={'Content-Type':'application/json','User-Agent':'SPXCalendarResearch/1.0'},method='POST')
        with urlopen(req,timeout=20) as r:
            if not 200<=r.status<300: raise RuntimeError('Discord HTTP error')
    except Exception:
        raise RuntimeError('Discord 通知失败，请检查密钥和频道权限') from None

def run_backtest(args):
    bars=me.load_bars(args.bars,args.tz,args.bar_end)
    cal=me.calendar(bars,args.calendar)
    e,paths,skip=me.analyze(bars,cal)
    if not e.empty:
        e=me.attach_external(e,args.features)
        e,ap=me.walk_forward(e,paths); s=me.summarize(e); check=me.probability_check(e)
    else:
        ap=s=check=pd.DataFrame()
    he,hs,hskip=holiday_backtest(bars,cal)
    pe,ps,pskip=preholiday_backtest(bars,cal)
    if args.spy_bars:
        spy=me.load_bars(args.spy_bars,args.tz,args.bar_end)
        se,ss,sk=preholiday_backtest(spy,cal,'SPY')
        pe=pd.concat([pe,se],ignore_index=True)
        ps=pd.concat([ps,ss],ignore_index=True)
        pskip=pd.concat([pskip,sk],ignore_index=True)
    out=Path(args.out); out.mkdir(parents=True,exist_ok=True)
    for name,df in [('month_end_events',e),('month_end_summary',s),('month_end_analogs',ap),
      ('month_end_probability_check',check),('month_end_skipped',skip),('holiday_events',he),
      ('holiday_summary',hs),('holiday_skipped',hskip),('preholiday_events',pe),('preholiday_summary',ps),('preholiday_skipped',pskip)]:
        df.to_csv(out/f'{name}.csv',index=False,encoding='utf-8-sig')
    published.write_csv(out)
    print(f'Month-end events: {len(e)}; holiday events: {len(he)} (underlying only, no options P&L).')
    if e.empty and he.empty and pe.empty: raise SystemExit('没有完整样本，检查CSV与交易日历。')

def self_test():
    import qqq_events as charts
    import holiday_qqq as holidays
    full=exchange_schedule(date(2026,12,1),date(2028,1,31))
    holidays.check_extra(full)
    for w in preholiday_windows(full):
        if w['holiday'] in hq.EXTRA:
            assert session_notice(full,w['last_date'],'noon')
            assert not session_notice(full,w['first_date'],'noon')
            assert reminders(full,w['first_date'],'holiday')
    holidays.test(sorted(exchange_schedule(date(2022,1,1),date(2027,1,31)).date))
    charts.test(exchange_schedule(date(2026,1,1),date(2027,2,1)))
    import spx_month_chart
    spx_month_chart.test(exchange_schedule(date(2026,1,1),date(2026,12,31)))
    spx_month_chart.test_watch(exchange_schedule(date(2025,12,1),date(2027,12,31)))
    gap_cal=exchange_schedule(date(2024,1,1),date(2028,1,31))
    assert '连续三年低开' in gap_date_reminders(gap_cal,date(2027,4,1))[0]
    assert not gap_date_reminders(gap_cal,date(2027,4,2))
    assert '连续三年高开' in gap_date_reminders(gap_cal,date(2026,7,30))[0]
    assert '休市' in gap_date_reminders(gap_cal,date(2027,7,30))[0]
    assert not gap_date_reminders(gap_cal,date(2026,7,31))
    me.self_test()
    sessions=exchange_schedule(date(2025,12,1),date(2028,1,31))
    windows=season_windows(sessions)
    assert ('santa',date(2026,12,23),date(2026,12,24),date(2027,1,5)) in windows
    assert ('thank_pair',date(2026,11,24),date(2026,11,25),date(2026,11,27)) in windows
    assert not any(k=='sep11' and d.year==2027 for k,b,d,e in windows)
    assert '3/5' in rate_text(SNAPSHOT['july'],2022,2026)
    assert '4/4' in rate_text(SNAPSHOT['sep11'],2022,2026)
    assert len(season_lines(sessions,date(2026,6,30),'holiday',SNAPSHOT))==2
    assert not season_lines(sessions,date(2026,6,30),'noon',SNAPSHOT)
    # Synthetic exchange sessions for a controlled November/December/New Year test.
    dates=[date(2024,11,25),date(2024,11,26),date(2024,11,27),date(2024,11,29),
           date(2024,12,23),date(2024,12,24),date(2024,12,26),date(2024,12,31),date(2025,1,2),date(2025,1,3)]
    cal=pd.DataFrame([dict(date=d,open=pd.Timestamp(f'{d} 09:30',tz=NY),
             close=pd.Timestamp(f'{d} {"13:00" if (d.month,d.day) in [(11,29),(12,24)] else "16:00"}',tz=NY)) for d in dates])
    assert not session_notice(cal,date(2024,12,23),'noon')
    alert=session_notice(cal,date(2024,12,24),'noon')
    assert '半日市' in alert[0] and '12/25 02:00' in alert[0] and '12:00' in alert[1]
    for scope in ('holiday','noon'):
        preview='\n'.join(session_notice(cal,date(2024,12,24),scope))
        assert preview.count('QuantConnect')==preview.count('StockCharts')==1
        assert preview.index('12:00') < preview.index('QuantConnect')
    ev={r['event']:r for r in holiday_events(cal)}
    assert ev['black_friday']['layout_date']==date(2024,11,27)
    assert ev['thanksgiving_eve']['layout_date']==date(2024,11,26)
    assert ev['post_christmas']['layout_date']==date(2024,12,24)
    assert ev['new_year_first']['layout_date']==date(2024,12,31)
    d=[]
    for i,r in cal.iterrows():
        for t in pd.date_range(r.open,r.close-pd.Timedelta(minutes=1),freq='min'):
            p=5000+i*5
            d.append(dict(timestamp=t,open=p,high=p+3,low=p-3,close=p))
    bars=pd.DataFrame(d).set_index('timestamp')
    he,hs,skip=holiday_backtest(bars,cal)
    assert len(he)==5 and skip.empty and he.close_points.eq(5).all() and he.intraday_points.eq(0).all()
    assert reminders(cal,date(2024,12,31)) and any('季末30分钟' in x for x in reminders(cal,date(2024,12,31)))
    assert any('12:50' in x for x in reminders(cal,date(2024,11,29)))
    assert reminders(cal,date(2024,12,25))==[]
    assert all('季末' not in x for x in reminders(cal,date(2024,12,31),'holiday'))
    assert len(reminders(cal,date(2024,12,31),'month'))==1
    winter=reminders(cal,date(2024,12,31),'month')[0]
    assert all(t in winter for t in ('15:38','01/01 04:38','15:55','04:55','$200'))
    early=reminders(cal,date(2024,11,29),'month')[0]
    assert '12:38' in early and '12:55' in early and '12:50' in early
    assert all(v in early for v in ('12:58','12:59','平值','虚值 $5'))
    assert all(v in winter for v in ('15:58','15:59','虚值 $10','≤ $2.00','不追价'))
    assert any('全天观察低点' in x for x in reminders(cal,date(2024,11,27),'holiday'))
    # Five-minute lows [10,9,3,8,9] give a confirmed low after minute 24;
    # entry reference must be minute 25, not the earlier low.
    idx=pd.date_range('2024-11-27 09:30',periods=30,freq='min',tz=NY)
    prior=pd.DataFrame({'low':np.repeat([10,9,3,8,9,10],5), 'open':np.repeat([11,10,4,9,10,11],5)},index=idx)
    cand=confirmed_low_candidate(prior)
    assert cand==(idx[25],11.,3.)
    assert confirmed_low_candidate(prior.iloc[:25]) is None
    assert confirmed_low_candidate(prior.assign(low=3)) is None
    windows={e['holiday']:e for e in preholiday_windows(cal)}
    assert windows['thanksgiving']['first_date']==date(2024,11,26)
    assert windows['thanksgiving']['last_date']==date(2024,11,27)
    assert windows['christmas']['last_date']==date(2024,12,24)
    assert windows['new_year']['last_date']==date(2024,12,31)
    assert 'sep11' not in windows
    pe,ps,sk=preholiday_backtest(bars,cal)
    assert len(pe)==3 and sk.empty and pe.up.eq(1).all()
    tr=pe[pe.holiday=='thanksgiving'].iloc[0]
    assert abs(tr.return_pct-(5010/5005-1)*100)<1e-10
    missing=bars.drop(pd.Timestamp('2024-11-26 09:31',tz=NY))
    pe2,_,sk2=preholiday_backtest(missing,cal)
    assert len(pe2)==2 and sk2.holiday.tolist()==['thanksgiving']
    assert any('倒数第二个交易日' in x for x in reminders(cal,date(2024,11,26),'holiday'))
    assert all('节前效应对照' not in x for x in reminders(cal,date(2024,12,31),'month'))
    # Observed Monday closure: preceding sessions are Thursday and Friday, not weekends.
    dates2=[date(2021,12,22),date(2021,12,23),date(2021,12,27),
            date(2022,6,29),date(2022,6,30),date(2022,7,1),date(2022,7,5)]
    cal2=pd.DataFrame([dict(date=d,open=pd.Timestamp(f'{d} 09:30',tz=NY),
                              close=pd.Timestamp(f'{d} 16:00',tz=NY)) for d in dates2])
    w2={e['holiday']:e for e in preholiday_windows(cal2)}
    assert w2['independence']['first_date']==date(2022,6,30) and w2['independence']['last_date']==date(2022,7,1)
    print('PASS: holiday dates, prior session, year boundary, early close, two-session benchmark, missing-bars skip.')

def run_macro_backtest(args):
    qqq=me.load_bars(args.qqq_bars,args.tz,args.bar_end)
    cal=me.calendar(qqq,args.calendar)
    e,sk=macro.macro_backtest(qqq,cal,'QQQ',args.gap_min_pct)
    v=macro.views_backtest(qqq,cal,'QQQ',args.gap_min_pct)
    if args.bars:
        spx=me.load_bars(args.bars,args.tz,args.bar_end)
        se,ssk=macro.macro_backtest(spx,cal,'SPX',args.gap_min_pct)
        e=pd.concat([e,se],ignore_index=True); sk=pd.concat([sk,ssk],ignore_index=True)
        v=pd.concat([v,macro.views_backtest(spx,cal,'SPX',args.gap_min_pct)],ignore_index=True)
    out=Path(args.out); out.mkdir(parents=True,exist_ok=True)
    for name,df in [('macro_events',e),('macro_summary',macro.summarize_macro(e)),
                    ('macro_paired',macro.paired_macro(e)),('macro_skipped',sk),
                    ('macro_views',v),('macro_views_summary',macro.summarize_views(v)),
                    ('macro_views_paired',macro.paired_views(v))]:
        df.to_csv(out/f'{name}.csv',index=False,encoding='utf-8-sig')
    published.write_csv(out)
    print(f'Macro windows: {len(e)} (underlying only; not option returns).')
    if e.empty: raise SystemExit('没有完整宏观事件样本，请检查历史行情和日历。')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=['self-test','calendar','backtest','macro-backtest','test-notification','published-stats'],default='self-test')
    p.add_argument('--date',help='仅供历史日期预览，不发送 Discord')
    p.add_argument('--notify',action='store_true')
    p.add_argument('--scope',choices=['all','month','holiday','macro-am','macro-pm','noon'],default='all')
    p.add_argument('--qqq-bars',help='宏观回测的QQQ一分钟行情')
    p.add_argument('--gap-min-pct',type=float,default=0.,help='宏观回测的最小缺口绝对百分比，默认0')
    p.add_argument('--spy-bars',help='可选SPY一分钟数据，仅独立节前效应对照')
    p.add_argument('--bars'); p.add_argument('--calendar'); p.add_argument('--features'); p.add_argument('--tz')
    p.add_argument('--bar-end',action='store_true'); p.add_argument('--out',default='results')
    a=p.parse_args()
    if a.mode=='self-test': self_test(); macro.self_test(); published.self_test(); return
    if a.mode=='published-stats':
        published.write_csv(a.out)
        print(json.dumps(published.ROWS,ensure_ascii=False,indent=2)); return
    if a.mode=='test-notification': send_discord('QQQ 日历策略通知测试｜模拟通知，非交易信号'); print('Test notification sent'); return
    if a.mode=='backtest':
        if not a.bars: p.error('--bars required')
        run_backtest(a); return
    if a.mode=='macro-backtest':
        if not a.qqq_bars: p.error('--qqq-bars required')
        if not np.isfinite(a.gap_min_pct) or a.gap_min_pct<0: p.error('--gap-min-pct must be non-negative and finite')
        run_macro_backtest(a); return
    today=date.fromisoformat(a.date) if a.date else pd.Timestamp.now(tz=NY).date()
    if a.date and a.notify: p.error('历史预览不可发送通知')
    lines=[]; keys=set()
    daily_events=[]
    notice=[]
    if a.scope in ('all','month','holiday','noon'):
        cal=exchange_schedule(date(today.year-1,1,1),date(today.year+1,1,31))
        if a.scope=='month' and not a.date:
            try:
                import mu_month
                mu_month.refresh(cal,today)
            except Exception as exc:
                print('MU refresh unavailable:',type(exc).__name__)
        notice=session_notice(cal,today,a.scope)
        lines=reminders(cal,today,a.scope) if a.scope!='noon' else []
        if a.scope in ('holiday','noon','all'):
            import holiday_qqq as holidays
            daily_events=holidays.events(today,a.scope,cal,season_windows(cal),preholiday_windows(cal))
            for k,y in daily_events:
                if k in PREHOLIDAY_LABELS and not any(
                    w['holiday']==k and today in (w['first_date'],w['last_date']) for w in preholiday_windows(cal)):
                    lines.append(f'{PREHOLIDAY_LABELS[k]}后首个交易日｜{today:%m/%d}')
                if k in hq.EXTRA:
                    lines.append(holidays.noon_stats(k,y))
            if ('sep11',today.year) in daily_events and date(today.year,9,11) not in set(cal.date):
                lines.append('9·11 前一交易日提醒｜今年 9 月 11 日休市，仅看历史走势。')
            lines=notice+season_lines(cal,today,a.scope)+lines
            notice=[]
        if a.scope in ('all','month') and today in set(cal.date):
            same=cal[(pd.to_datetime(cal.date).dt.year==today.year)&(pd.to_datetime(cal.date).dt.month==today.month)]
            if not same.empty and max(same.date)==today: keys.add('MONTH')
        if a.scope in ('all','holiday'):
            for e in holiday_events(cal):
                if today in (e['layout_date'],e['target_date']):
                    key={'thanksgiving_eve':'thanksgiving','christmas_eve':'christmas','independence_eve':'independence'}.get(e['event'],e['event'])
                    keys.add(key)
            for e in preholiday_windows(cal):
                if today in (e['first_date'],e['last_date']): keys.update(('HOLIDAY',e['holiday']))
    if a.scope in ('all','macro-am','macro-pm'):
        import qqq_events as charts
        sessions=exchange_schedule(date(today.year-1,1,1),date(today.year+1,1,31))
        if today>macro.COVERAGE_END:
            print('WARNING: macro calendar expired; update official event dates.')
        if not a.date and a.scope in ('macro-am','macro-pm'):
            charts.refresh(today)
        for kind,event in charts.due(today,a.scope,sessions):
            msg,png=charts.notice(kind,event,today,sessions)
            print(msg)
            if a.notify:
                if png:
                    charts.deliver(msg,png,kind,event,os.environ['DISCORD_WEBHOOK'],send_discord)
                else:
                    send_discord(msg)
        if a.scope!='all' or not lines: return
    watches=[]
    gap_notices=[]
    if a.scope in ('month','all'):
        import spx_month_chart
        watches=spx_month_chart.watch_due(cal,today)
        lines.extend(w[2] for w in watches)
        gap_notices=gap_date_reminders(cal,today)
        lines.extend(gap_notices)
    if not lines: print(f'{today}: 无日历事件'); return
    lines=notice+lines
    pictures=[]
    if daily_events:
        lines.append('📊 QQQ 近 5 年日 K｜金色标记事件日，前后各 3 个交易日。休市留空。')
        if a.notify:
            try:
                daily_prices=holidays.fetch()
                trading_days=sorted(exchange_schedule(date(today.year-11,12,1),date(today.year+1,1,31)).date)
                for k,y in daily_events:
                    if k in PREHOLIDAY_LABELS:
                        lines.append(holidays.stats(k,y,trading_days,daily_prices))
                    png,missing=holidays.draw(k,y,trading_days,daily_prices)
                    pictures.append((f'QQQ_{k}_{y}.png',png))
                    if missing: lines.append('行情缺失 '+', '.join(missing))
            except Exception as err:
                print('Daily charts failed:',type(err).__name__)
                lines.append('部分日 K 图暂不可用，保留文字提醒。')
    if 'MONTH' in keys:
        lines.append('📊 MU 过去11个月末｜紫线仅标模拟入场时间，5分钟取样，右图为尾盘相对收盘前30分钟的涨跌幅，标题列出末30、10、5分钟每股美元涨跌。')
        lines.append('📊 SPX 过去11个月末｜左图为全天相对开盘涨跌幅，右图为最后30分钟点数变化。金色虚线标记收盘前10分钟，蓝色虚线标记收盘前5分钟（正常交易日15:55）。')
        if a.notify:
            try:
                import spx_month_chart
                png,missing=spx_month_chart.render(cal,today)
                pictures.append((f'SPX_month_end_{today}.png',png))
                if missing: lines.append('SPX 行情不全，未绘制 '+', '.join(missing))
            except Exception as exc:
                print('SPX chart unavailable:',type(exc).__name__)
                lines.append('SPX 图片暂不可用。')
            try:
                import mu_month
                png,missing=mu_month.render(cal,today)
                pictures.append((f'MU_month_end_{today}.png',png))
                if missing: lines.append('MU 行情不全，未绘制 '+', '.join(missing))
            except Exception as exc:
                print('MU chart unavailable:',type(exc).__name__)
                lines.append('MU 图片暂不可用。')
    if watches and a.notify:
        for k,event,_ in watches:
            try:
                past=exchange_schedule(date(event.year-3,1,1),date(event.year-1,12,31))
                png,summary=spx_month_chart.watch_chart(past,k,event)
                lines.append(summary)
                if png: pictures.append((f'SPX_watch_{event}.png',png))
            except Exception as exc:
                print('SPX watch data unavailable:',type(exc).__name__)
                lines.append('历年 SPX 走势图暂不可用，保留日期提醒。')
    refs=published.notes(keys)
    prefix=''
    if lines[0].startswith('**🚨'):
        prefix=lines.pop(0)+'\n'
    label='QQQ + SPX + MU' if 'MONTH' in keys else 'QQQ'
    if a.scope=='month': label='月末开盘提醒｜SPX · QQQ · MU' if 'MONTH' in keys else 'SPX 尾盘观察'
    if a.scope=='month' and gap_notices and 'MONTH' not in keys:
        label='SPX / ETF 日历观察' if watches else 'ETF 跳空日期观察'
    msg=prefix+f'📅 **{label}｜{today} 美东**\n'+'\n\n'.join(lines)+'\n仅日历提醒，非交易信号。'
    print(msg)
    if refs:
        print('第三方统计（非QQQ胜率）', *refs, sep='\n')
    if a.notify:
        chunks=[]; current=''
        for line in msg.splitlines():
            if len(current)+len(line)+1>1900:
                chunks.append(current); current=''
            current+=('\n' if current else '')+line
        if current: chunks.append(current)
        for i,chunk in enumerate(chunks):
            if i==0 and pictures:
                from qqq_events import deliver_files
                deliver_files(chunk,pictures,os.environ['DISCORD_WEBHOOK'],send_discord)
            else: send_discord(chunk)
if __name__=='__main__': main()




