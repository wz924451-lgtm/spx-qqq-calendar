"""Macro-event calendar snapshot and underlying-price research (not trading signals)."""
from datetime import date
import pandas as pd

# Official schedules checked on 2026-12-07. Dates after that are subject to revision.
# BLS: https://www.bls.gov/ces/publications/news-release-schedule.htm
# CPI archive: https://www.bls.gov/bls/news-release/cpi.htm
# https://www.bls.gov/schedule/news_release/empsit.htm
# https://www.bls.gov/schedule/news_release/cpi.htm
# Fed: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
# Revised 2027: https://www.federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm
# October 26–27, 2027 is a strategy-only meeting, not a normal rate decision.
CHECKED=date(2026,12,7)
COVERAGE_END=date(2027,12,31)
RAW={
    'NFP': '2026-01-09 2026-02-11 2026-03-06 2026-04-03 2026-05-08 2026-06-05 2026-07-02 2026-08-07 2026-09-04 2026-10-02 2026-11-06 2026-12-04 2027-01-08 2027-02-05 2027-03-05 2027-04-02 2027-05-07 2027-06-04 2027-07-02 2027-08-06 2027-09-03 2027-10-08 2027-11-05 2027-12-03',
    'CPI': '2026-01-13 2026-02-13 2026-03-11 2026-04-10 2026-05-12 2026-06-10 2026-07-14 2026-08-12 2026-09-11 2026-10-14 2026-11-10 2026-12-10 2027-01-13 2027-02-11 2027-03-10 2027-04-13 2027-05-12 2027-06-10 2027-07-14 2027-08-11 2027-09-14 2027-10-14 2027-11-10 2027-12-10',
    'FOMC': '2026-01-28 2026-03-18 2026-04-29 2026-06-17 2026-07-29 2026-09-16 2026-10-28 2026-12-09 2027-01-27 2027-03-17 2027-04-28 2027-06-09 2027-07-28 2027-09-15 2027-11-17',
}
DATES={k:{date.fromisoformat(x) for x in v.split()} for k,v in RAW.items()}
LABELS={'NFP':'非农就业','CPI':'CPI 通胀','FOMC':'FOMC 利率决议'}

def macro_reminders(today, scope='all'):
    """Independent of exchange opening; data releases can occur on market holidays."""
    if scope not in ('all','macro-am','macro-pm'):
        return []
    lines=[]
    for kind,dates in DATES.items():
        if today not in dates: continue
        if scope=='macro-am' and kind=='FOMC': continue
        if scope=='macro-pm' and kind!='FOMC': continue
        if kind=='FOMC':
            details='预计14:00决议，14:30记者会｜A公开研究：有SEP经济预测时研究13:55至14:55做多；B自定义：14:30后5分钟区间突破确认方向'
        else:
            details='08:30数据公布｜A公开研究：前收至10:00方向，尾盘30分钟顺势；B自定义：高开跌破/低开突破开盘5分钟区间才观察反转'
        if kind=='FOMC' and today not in SEP_DATES:
            details='预计14:00决议，14:30记者会｜A公开研究：SEP未确认或无SEP，本次不评估A；B自定义：14:30后5分钟区间突破确认方向'
        lines.append(f'宏观事件｜{LABELS[kind]}｜{details} ET｜QQQ主观察，SPX辅助｜日期/时间以官方最新公告为准，休市时不假设可以交易')
    return lines

def macro_backtest(bars, cal, symbol, gap_min_pct=0.0):
    """Descriptive event study. Gap is regular-session open vs last session close.
    All measured windows are complete, no future data used as entry price.
    """
    cal=cal.sort_values('date').reset_index(drop=True)
    lookup={r.date:i for i,r in cal.iterrows()}
    rows=[]; skips=[]
    start=bars.index.min().date(); end=bars.index.max().date()
    for kind,dates in DATES.items():
        for d in sorted(dates):
            if not start<=d<=end: continue
            i=lookup.get(d)
            if i is None or (kind!='FOMC' and i==0):
                skips.append(dict(symbol=symbol,event=kind,date=d,reason='no_session_or_prior_session'))
                continue
            row=cal.iloc[i]; opening=pd.Timestamp(row.open); close=pd.Timestamp(row.close)
            if kind=='FOMC':
                anchor=opening.normalize()+pd.Timedelta(hours=14)
                windows=(15,30,60)
                reference_time=anchor-pd.Timedelta(minutes=1)
            else:
                anchor=opening
                windows=(5,15,30,60,90)
                reference_time=pd.Timestamp(cal.iloc[i-1].close)-pd.Timedelta(minutes=1)
            if reference_time not in bars.index or anchor not in bars.index:
                skips.append(dict(symbol=symbol,event=kind,date=d,reason='missing_reference_or_open'))
                continue
            ref=float(bars.loc[reference_time,'close'])
            op=float(bars.loc[anchor,'open'])
            gap=(op/ref-1)*100
            direction='not_applicable' if kind=='FOMC' else ('flat' if abs(gap)<=gap_min_pct else ('up' if gap>0 else 'down'))
            for minutes in windows:
                horizon=anchor+pd.Timedelta(minutes=minutes)
                idx=pd.date_range(anchor,horizon-pd.Timedelta(minutes=1),freq='min')
                if horizon>close or not idx.isin(bars.index).all():
                    skips.append(dict(symbol=symbol,event=kind,date=d,minutes=minutes,reason='incomplete_window'))
                    continue
                block=bars.loc[idx]; last=float(block.close.iloc[-1])
                low=float(block.low.min()); high=float(block.high.max())
                rev=(last<op if direction=='up' else last>op) if direction in ('up','down') else None
                fill=(low<=ref if direction=='up' else high>=ref) if direction in ('up','down') else None
                rows.append(dict(symbol=symbol,event=kind,date=d,minutes=minutes,anchor=anchor.isoformat(),
                                 prior_reference=ref,open_reference=op,gap_pct=gap if kind!='FOMC' else None,
                                 gap_direction=direction,move_pct=(last/op-1)*100,
                                 range_pct=(high-low)/op*100,
                                 max_up_pct=max(0.,(high/op-1)*100),
                                 max_down_pct=max(0.,(1-low/op)*100),
                                 reversal=rev,gap_filled=fill))
    return pd.DataFrame(rows),pd.DataFrame(skips,columns=['symbol','event','date','minutes','reason'])

def summarize_macro(events):
    if events.empty: return pd.DataFrame()
    rows=[]
    for (sym,event,direction,minutes),g in events.groupby(['symbol','event','gap_direction','minutes']):
        rows.append(dict(symbol=sym,event=event,gap_direction=direction,minutes=minutes,
                         samples=len(g),mean_move_pct=g.move_pct.mean(),median_range_pct=g.range_pct.median(),
                         reversal_rate=g.reversal.dropna().astype(float).mean(),
                         gap_fill_rate=g.gap_filled.dropna().astype(float).mean()))
    return pd.DataFrame(rows)

def paired_macro(events):
    """Exact same event/date/window QQQ and SPX comparison; no proxy substitution."""
    if events.empty: return pd.DataFrame()
    cols=['event','date','minutes','gap_direction','gap_pct','move_pct','reversal','gap_filled']
    q=events[events.symbol=='QQQ'][cols]
    s=events[events.symbol=='SPX'][cols]
    return q.merge(s,on=['event','date','minutes'],suffixes=('_QQQ','_SPX'),validate='one_to_one')

# A1: Gao et al. (2018), Market intraday momentum. Original SPY research:
# https://doi.org/10.1016/j.jfineco.2018.05.009
# A2: Relief Rallies after FOMC Announcements as a Resolution of Uncertainty.
# https://www.sciencedirect.com/science/article/pii/S0927539818300604
# Original assets/windows differ from the present QQQ/SPX adaptation.
# SEP dates explicitly identified in official 2026 calendar. Revised 2027
# calendar does not specify SEP for each meeting: no extrapolation.
SEP_DATES={date.fromisoformat(x) for x in
           '2026-03-18 2026-06-17 2026-09-16 2026-12-09'.split()}

def views_backtest(bars,cal,symbol,gap_min_pct=0.0):
    """Two independent viewpoints; reference-price directional research only.
    No options pricing, stop execution assumptions, or automatic orders.
    """
    cal=cal.sort_values('date').reset_index(drop=True)
    lookup={r.date:i for i,r in cal.iterrows()}
    start,end=bars.index.min().date(),bars.index.max().date()
    records=[]
    for event,dates in DATES.items():
        for d in sorted(dates):
            if not start<=d<=end: continue
            ix=lookup.get(d)
            for view in ('A_public','B_custom'):
                record=dict(symbol=symbol,event=event,date=d,view=view,status='skipped')
                records.append(record)
                if ix is None:
                    record['reason']='market_closed_or_calendar_missing'; continue
                row=cal.iloc[ix]; op=pd.Timestamp(row.open); close=pd.Timestamp(row.close)
                def clock(h,m):
                    return op.replace(hour=h,minute=m,second=0,microsecond=0)
                def block(a,b):
                    if a<op or b>close or a>=b: return None
                    ids=pd.date_range(a,b-pd.Timedelta(minutes=1),freq='min')
                    if not ids.isin(bars.index).all(): return None
                    return bars.loc[ids]
                direction=0; entry=None; exit_at=None
                if view=='A_public' and event=='FOMC':
                    if d not in SEP_DATES:
                        record.update(status='no_signal',reason='SEP_absent_or_not_confirmed'); continue
                    direction=1; entry=clock(13,55); exit_at=clock(14,55)
                    record['rule']='SEP_relief_rally'
                elif view=='A_public':
                    if ix==0:
                        record['reason']='missing_prior_session'; continue
                    prior=pd.Timestamp(cal.iloc[ix-1].close)-pd.Timedelta(minutes=1)
                    morning=block(op,clock(10,0))
                    if prior not in bars.index or morning is None:
                        record['reason']='missing_morning_or_prior_close'; continue
                    delta=float(morning.close.iloc[-1])-float(bars.loc[prior,'close'])
                    direction=1 if delta>0 else -1 if delta<0 else 0
                    record['rule']='first_to_last_half_hour_momentum'
                    entry=close-pd.Timedelta(minutes=30); exit_at=close
                else:
                    if event=='FOMC':
                        rng_start=clock(14,30); last_confirm=clock(15,15); exit_at=clock(15,30)
                        allowed=(-1,1); record['rule']='press_conference_range_break'
                    else:
                        if ix==0:
                            record['reason']='missing_prior_session'; continue
                        prior=pd.Timestamp(cal.iloc[ix-1].close)-pd.Timedelta(minutes=1)
                        if prior not in bars.index or op not in bars.index:
                            record['reason']='missing_prior_close_or_open'; continue
                        gap=(float(bars.loc[op,'open'])/float(bars.loc[prior,'close'])-1)*100
                        record['gap_pct']=gap
                        if abs(gap)<=gap_min_pct:
                            record.update(status='no_signal',reason='flat_or_small_gap'); continue
                        allowed=(-1,) if gap>0 else (1,)
                        rng_start=op; last_confirm=clock(10,30); exit_at=clock(11,0)
                        record['rule']='opening_gap_confirmed_reversal'
                    opening_range=block(rng_start,rng_start+pd.Timedelta(minutes=5))
                    if opening_range is None:
                        record['reason']='missing_initial_range'; continue
                    hi=float(opening_range.high.max()); lo=float(opening_range.low.min())
                    record.update(range_high=hi,range_low=lo)
                    t=rng_start+pd.Timedelta(minutes=5)
                    missing=False
                    while t+pd.Timedelta(minutes=5)<=last_confirm:
                        end_bar=t+pd.Timedelta(minutes=5)
                        candle=block(t,end_bar)
                        if candle is None:
                            missing=True; break
                        observed=float(candle.close.iloc[-1])
                        sign=1 if observed>hi else -1 if observed<lo else 0
                        if sign in allowed:
                            direction=sign; entry=end_bar; break
                        t=end_bar
                    if missing:
                        record['reason']='missing_confirmation_window'; continue
                if not direction:
                    record.update(status='no_signal',reason='no_valid_direction'); continue
                path=block(entry,exit_at)
                if path is None:
                    record['reason']='missing_entry_exit_or_minutes'; continue
                px=float(path.open.iloc[0]); ex=float(path.close.iloc[-1])
                gain=direction*(ex/px-1)*100
                adverse=(1-float(path.low.min())/px)*100 if direction>0 else (float(path.high.max())/px-1)*100
                record.update(status='observed',reason='',direction='long' if direction>0 else 'short',
                              entry=entry.isoformat(),exit=exit_at.isoformat(),entry_reference=px,exit_reference=ex,
                              signed_return_pct=gain,direction_hit=int(gain>0),max_adverse_pct=max(0.,adverse))
    return pd.DataFrame(records)

def summarize_views(events):
    if events.empty: return pd.DataFrame()
    rows=[]
    for (sym,event,view),g in events.groupby(['symbol','event','view']):
        e=g[g.status=='observed']
        rows.append(dict(symbol=sym,event=event,view=view,event_count=len(g),observed=len(e),
                         no_signal=int((g.status=='no_signal').sum()),skipped=int((g.status=='skipped').sum()),
                         direction_hit_rate=e.direction_hit.mean() if len(e) else None,
                         mean_signed_return_pct=e.signed_return_pct.mean() if len(e) else None,
                         median_adverse_pct=e.max_adverse_pct.median() if len(e) else None))
    return pd.DataFrame(rows)

def paired_views(events):
    if events.empty: return pd.DataFrame()
    e=events[events.status=='observed']
    if e.empty: return pd.DataFrame()
    cols=['event','date','view','direction','signed_return_pct','direction_hit','entry']
    a=e[e.symbol=='QQQ'][cols]; b=e[e.symbol=='SPX'][cols]
    out=a.merge(b,on=['event','date','view'],suffixes=('_QQQ','_SPX'),validate='one_to_one')
    out['same_direction']=out.direction_QQQ==out.direction_SPX
    return out

def self_test():
    assert any('QQQ主观察' in x for x in macro_reminders(date(2026,12,10),'macro-am'))
    assert macro_reminders(date(2026,12,9),'macro-am')==[]
    assert len(macro_reminders(date(2026,12,9),'macro-pm'))==1
    assert not macro_reminders(date(2027,10,27),'macro-pm')
    assert macro_reminders(date(2027,11,17),'macro-pm')
    assert not macro_reminders(date(2026,12,11))
    tz='America/New_York'
    from datetime import timedelta
    d=date(2026,12,4)
    cal=pd.DataFrame([dict(date=x,open=pd.Timestamp(f'{x} 09:30',tz=tz),close=pd.Timestamp(f'{x} 16:00',tz=tz))
                      for x in (d-timedelta(days=1),d)])
    idx=pd.date_range(cal.iloc[1].open,periods=90,freq='min')
    prior=pd.Timestamp('2026-12-03 15:59',tz=tz)
    bars=pd.DataFrame(dict(open=101.,high=101.1,low=99.9,close=100.5),index=idx)
    bars.loc[prior]=[100.,100.,100.,100.]
    bars=bars.sort_index()
    e,sk=macro_backtest(bars,cal,'QQQ')
    assert len(e)==5 and sk.empty and e.reversal.all() and e.gap_filled.all()
    assert e.gap_direction.eq('up').all()
    e2,sk2=macro_backtest(bars.drop(idx[10]),cal,'SPX')
    assert len(e2)==1 and len(sk2)==4
    assert len(paired_macro(pd.concat([e,e2])))==1
    flat=bars.copy()
    flat.loc[idx,'open']=100.
    e3,_=macro_backtest(flat,cal,'QQQ')
    assert e3.gap_direction.eq('flat').all() and e3.reversal.isna().all()
    assert len(summarize_macro(e))==5
    # Synthetic gap-up fades beneath the completed opening range at 09:40.
    whole=pd.date_range(cal.iloc[1].open,cal.iloc[1].close-pd.Timedelta(minutes=1),freq='min')
    v=pd.DataFrame(dict(open=101.,high=101.2,low=100.8,close=101.),index=whole)
    v.loc[whole[5:10],['open','high','low','close']]=[100.7,100.8,100.3,100.4]
    v.loc[whole[10:90],['open','high','low','close']]=[100.3,100.4,99.7,99.8]
    v.loc[whole[29],'close']=100.2  # positive through 10:00, despite early fade
    v.loc[prior]=[100.,100.,100.,100.]
    v=v.sort_index()
    vv=views_backtest(v,cal,'QQQ')
    vb=vv[vv.view=='B_custom'].iloc[0]
    assert vb.status=='observed' and vb.direction=='short' and '09:40:00' in vb.entry and vb.direction_hit==1
    va=vv[vv.view=='A_public'].iloc[0]
    assert va.status=='observed' and va.direction=='long' and '15:30:00' in va.entry
    assert len(summarize_views(vv))==2
    assert len(paired_views(pd.concat([vv,vv.assign(symbol='SPX')])))==2
    missing=views_backtest(v.drop(whole[6]),cal,'QQQ')
    assert missing[missing.view=='B_custom'].iloc[0].status=='skipped'
    assert 'SEP未确认' in macro_reminders(date(2027,1,27),'macro-pm')[0]
    assert '13:55' in macro_reminders(date(2026,12,9),'macro-pm')[0]
    # Synthetic FOMC: range 14:30-14:35; 14:40 confirms an upside break.
    fd=date(2026,12,9)
    fc=pd.DataFrame([dict(date=fd,open=pd.Timestamp(f'{fd} 09:30',tz=tz),close=pd.Timestamp(f'{fd} 16:00',tz=tz))])
    fi=pd.date_range(fc.iloc[0].open,fc.iloc[0].close-pd.Timedelta(minutes=1),freq='min')
    fb=pd.DataFrame(dict(open=100.,high=100.2,low=99.8,close=100.),index=fi)
    fb.loc[fi[305:310],['open','high','low','close']]=[100.3,101.,100.2,100.8]
    fb.loc[fi[310:],['open','high','low','close']]=[100.8,101.2,100.7,101.]
    fv=views_backtest(fb,fc,'QQQ')
    assert fv.status.eq('observed').all()
    assert '14:40:00' in fv[fv.view=='B_custom'].iloc[0].entry
    assert '13:55:00' in fv[fv.view=='A_public'].iloc[0].entry
    print('PASS: public vs custom views, next-minute entry, missing data, QQQ/SPX comparison.')
    print('PASS: macro date routing, strategy-only FOMC exclusion, gap reversal, missing-window skip, QQQ/SPX pairing.')
