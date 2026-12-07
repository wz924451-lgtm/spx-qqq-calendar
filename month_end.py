#!/usr/bin/env python3
"""SPX 月末/季末尾盘大波动研究 V1.0（不下单、不预测方向）。
依赖 pip install pandas numpy exchange-calendars
用法 python SPX_month_end_volatility.py --bars spx_1min.csv --out results
行情 CSV: timestamp,open,high,low,close；timestamp 必须带时区，或指定 --tz America/New_York。
默认时间戳为每根分钟K线起始时间；结束时间标记请加 --bar-end。
可选 --calendar sessions.csv（date,open,close；date 是纽约交易日，open/close 是带时区的准确时间）。
日历须包含完整的研究月份。默认用 XNYS 正常交易日历，SPXW 到期日及结算值仍须另行核对。
仅接受真实 SPX 指数1分钟数据（不能把 SPY/ES 当成 SPX 点数）。
结果：events.csv, summary.csv, analog_paths.csv, probability_check.csv, skipped.csv。
可选 --features external.csv：timestamp（带时区）,stock_bond_gap_pct,moc_imbalance_usd。
外部数据必须为该时点实际已公布的数值，不可用收盘后数据回填；只接受与入场时点相差不超过2分钟的记录。
初版不计算期权盈亏，不把盘中触价当成可成交或获利。
运行 python SPX_month_end_volatility.py --self-test 进行人工构造数据测试。
"""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd

NY = 'America/New_York'
THRESHOLDS = [10, 15, 20, 30, 40]
FEATURES = ['day_move_pct','day_range_pct','pre30_range_pct','pre30_return_pct','pre30_rv_pct','month_move_pct']

def parse_ts(values, tz):
    result=[]
    for x in values:
        t=pd.Timestamp(x)
        if t.tzinfo is None:
            if not tz: raise ValueError('时间戳无时区；需要 --tz 参数')
            t=t.tz_localize(tz,ambiguous='raise',nonexistent='raise')
        result.append(t.tz_convert(NY))
    return pd.DatetimeIndex(result)

def load_bars(path,tz,bar_end):
    d=pd.read_csv(path)
    for c in ['timestamp','open','high','low','close']:
        if c not in d: raise ValueError(f'缺少列 {c}')
    d.index=parse_ts(d.pop('timestamp'),tz)
    if bar_end: d.index-=pd.Timedelta(minutes=1)
    if d.index.has_duplicates or (d.index.second!=0).any() or (d.index.microsecond!=0).any():
        raise ValueError('重复或非整分钟行情时间戳')
    d=d[['open','high','low','close']].apply(pd.to_numeric,errors='raise').sort_index()
    if not np.isfinite(d.to_numpy()).all() or (d<=0).any().any() or (d.high<d[['open','close','low']].max(axis=1)).any() or (d.low>d[['open','close','high']].min(axis=1)).any():
        raise ValueError('无效OHLC数据')
    return d

def calendar(bars, path):
    start=bars.index.min().date().replace(day=1)
    end=(pd.Timestamp(bars.index.max().date())+pd.offsets.MonthEnd(0)).date()
    if path:
        c=pd.read_csv(path)
        c['date']=pd.to_datetime(c.date).dt.date
        c['open']=parse_ts(c.open,None); c['close']=parse_ts(c.close,None)
        c=c.sort_values('date')
        if c.date.duplicated().any(): raise ValueError('日历日期重复')
        if c.date.min()>start+pd.Timedelta(days=7) or c.date.max()<end-pd.Timedelta(days=7): raise ValueError('日历范围不足')
        c=c[(c.date>=start)&(c.date<=end)]
    else:
        import exchange_calendars as xc
        ex=xc.get_calendar('XNYS',start=str(start),end=str(end))
        ss=ex.schedule.loc[str(start):str(end)]
        op='open' if 'open' in ss else 'market_open'; cl='close' if 'close' in ss else 'market_close'
        c=pd.DataFrame({'date':ss.index.date,'open':pd.to_datetime(ss[op].to_numpy(),utc=True).tz_convert(NY),'close':pd.to_datetime(ss[cl].to_numpy(),utc=True).tz_convert(NY)})
    return c.reset_index(drop=True)

def analyze(bars,cal):
    # Always identify last trading day from calendar, not from the last available bar.
    cal=cal.copy(); cal['month']=pd.to_datetime(cal.date).dt.to_period('M')
    out=[]; paths={}; skipped=[]
    sessions={d:g for d,g in bars.groupby(bars.index.date)}
    for m, group in cal.groupby('month',sort=True):
        row=group.iloc[-1]; d=row.date; q=d.month in (3,6,9,12); minutes=30 if q else 10
        close=pd.Timestamp(row.close); opening=pd.Timestamp(row.open); entry=close-pd.Timedelta(minutes=minutes)
        idx=pd.date_range(opening,close-pd.Timedelta(minutes=1),freq='min')
        day=sessions.get(d)
        if day is None or not idx.isin(day.index).all():
            skipped.append({'date':str(d),'reason':'missing_session_or_minute'}); continue
        day=day.loc[idx]; pre=day.loc[day.index<entry]; post=day.loc[day.index>=entry]
        if len(pre)<30 or len(post)!=minutes:
            skipped.append({'date':str(d),'reason':'invalid_window'}); continue
        p=float(post.open.iloc[0]); op=float(day.open.iloc[0]); tail=pre.tail(30); prior=float(pre.close.iloc[-1]); ref=None
        # Previous month's final regular-session close only: no current month's future data.
        prev=cal[(cal.month<m)]
        if len(prev):
            pr=prev.iloc[-1]; t=pd.Timestamp(pr.close)-pd.Timedelta(minutes=1)
            if t in bars.index: ref=float(bars.loc[t,'close'])
        # Entry open is used only as a price anchor; all predictors are from completed pre-entry bars.
        up=max(0.,float(post.high.max())-p); down=max(0.,p-float(post.low.min())); end=float(post.close.iloc[-1]); mx=max(up,down)
        rv=float(np.sqrt(np.sum(np.diff(np.log(tail.close.to_numpy()))**2))*100)
        r=dict(date=str(d),kind='quarter' if q else 'month',entry=entry.isoformat(),close=close.isoformat(),entry_spx=p,
               day_move_pct=(prior/op-1)*100,day_range_pct=(pre.high.max()-pre.low.min())/op*100,
               pre30_range_pct=(tail.high.max()-tail.low.min())/prior*100,pre30_return_pct=(prior/tail.open.iloc[0]-1)*100,
               pre30_rv_pct=rv,month_move_pct=(prior/ref-1)*100 if ref else np.nan,
               max_up=up,max_down=down,max_abs=mx,max_abs_pct=mx/p*100,close_move=end-p,
               close_abs=abs(end-p),range_points=float(post.high.max()-post.low.min()))
        for t in THRESHOLDS:
            r[f'touch_{t}']=int(mx>=t); r[f'close_{t}']=int(abs(end-p)>=t)
        out.append(r); paths[str(d)]=(post.close.to_numpy()/p-1)*100
    return pd.DataFrame(out),paths,pd.DataFrame(skipped,columns=['date','reason'])

def attach_external(events,path):
    if not path: return events
    e=pd.read_csv(path); e.index=parse_ts(e.pop('timestamp'),None); e=e.sort_index()
    cols=[c for c in ['stock_bond_gap_pct','moc_imbalance_usd'] if c in e]
    if not cols or e.index.has_duplicates: raise ValueError('外部特征缺失或时间重复')
    for c in cols:
        e[c]=pd.to_numeric(e[c],errors='raise')
    if 'moc_imbalance_usd' in e: e['moc_imbalance_usd']=e['moc_imbalance_usd'].abs()
    events=events.copy()
    for i,r in events.iterrows():
        t=pd.Timestamp(r.entry); avail=e.loc[e.index<=t]
        if len(avail) and t-avail.index[-1]<=pd.Timedelta(minutes=2):
            for c in cols: events.loc[i,c]=avail.iloc[-1][c]
    return events

def walk_forward(events,paths,k=10,min_history=12):
    events=events.sort_values('date').reset_index(drop=True).copy(); analog=[]
    for i,r in events.iterrows():
        prior=events.iloc[:i]; pool=prior[prior.kind==r.kind]
        active=[f for f in FEATURES if pd.notna(r[f]) and pool[f].notna().sum()>=min_history]
        # Optional flow features require actual timestamped history; absent values are not zeros.
        for f in ['stock_bond_gap_pct','moc_imbalance_usd']:
            if f in events and pd.notna(r[f]) and pool.dropna(subset=active+[f]).shape[0]>=min_history: active.append(f)
        if len(active)<4: continue
        pool=pool.dropna(subset=active)
        if len(pool)<min_history: continue
        x=pool[active].astype(float); scale=x.std(ddof=0).replace(0,1)
        dist=(((x-r[active].astype(float))/scale)**2).mean(axis=1)**.5
        chosen=pool.loc[dist.nsmallest(k).index]
        events.loc[i,'prior_samples']=len(pool); events.loc[i,'analog_count']=len(chosen)
        for t in THRESHOLDS:
            # Fraction of historical neighbors, not calibrated predictive probability.
            events.loc[i,f'analog_touch_{t}_rate']=chosen[f'touch_{t}'].mean()
            events.loc[i,f'analog_close_{t}_rate']=chosen[f'close_{t}'].mean()
            events.loc[i,f'baseline_touch_{t}_rate']=pool[f'touch_{t}'].mean()
        for j,date in enumerate(chosen.date):
            for minute,move in enumerate(paths[date],1):
                analog.append({'event_date':r.date,'historical_date':date,'rank':j+1,'minute':minute,'historical_move_pct':move,'scaled_move_points':move*r.entry_spx/100})
    return events,pd.DataFrame(analog,columns=['event_date','historical_date','rank','minute','historical_move_pct','scaled_move_points'])

def summarize(events):
    rows=[]
    for kind,g in events.groupby('kind'):
        for t in THRESHOLDS:
            n=len(g); p=g[f'touch_{t}'].mean(); c=g[f'close_{t}'].mean()
            z=1.96; den=1+z*z/n; center=(p+z*z/(2*n))/den; half=z*np.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
            rows.append(dict(kind=kind,samples=n,threshold=t,touch_rate=p,close_rate=c,touch_ci_low=max(0,center-half),touch_ci_high=min(1,center+half),median_max_abs=g.max_abs.median(),median_close_abs=g.close_abs.median()))
    return pd.DataFrame(rows)

def probability_check(events):
    rows=[]
    for kind,g in events.groupby('kind'):
        for t in THRESHOLDS:
            a=f'analog_touch_{t}_rate'; b=f'baseline_touch_{t}_rate'; y=f'touch_{t}'
            if a not in g: continue
            z=g.dropna(subset=[a,b]); n=len(z)
            if n: rows.append(dict(kind=kind,threshold=t,samples=n,analog_brier=((z[a]-z[y])**2).mean(),baseline_brier=((z[b]-z[y])**2).mean()))
    return pd.DataFrame(rows,columns=['kind','threshold','samples','analog_brier','baseline_brier'])

def self_test():
    d=[]; c=[]
    for month in range(1,5):
        date=(pd.Timestamp(2024,month,1)+pd.offsets.BMonthEnd(0)).date()
        o=pd.Timestamp(f'{date} 09:30',tz=NY); cl=pd.Timestamp(f'{date} 16:00',tz=NY)
        c.append(dict(date=date,open=o,close=cl))
        for j,t in enumerate(pd.date_range(o,cl-pd.Timedelta(minutes=1),freq='min')):
            p=5000.; move=20 if j==389 else 0
            d.append(dict(timestamp=t,open=p,high=p+move,low=p,close=p))
    bars=pd.DataFrame(d).set_index('timestamp'); ev,paths,skip=analyze(bars,pd.DataFrame(c))
    assert len(ev)==4 and skip.empty and ev.kind.tolist()==['month','month','quarter','month']
    assert ev.max_abs.eq(20).all() and ev.close_abs.eq(0).all()
    assert len(paths[ev.date.iloc[2]])==30 and len(paths[ev.date.iloc[0]])==10
    assert summarize(ev).query('threshold==20').touch_rate.eq(1).all()
    # Early close is based on actual calendar close, not 16:00.
    early=pd.DataFrame(c).iloc[:1].copy(); early.loc[0,'close']=early.loc[0,'open']+pd.Timedelta(minutes=210)
    e,_,_=analyze(bars,early); assert pd.Timestamp(e.entry.iloc[0]).hour==12 and pd.Timestamp(e.entry.iloc[0]).minute==50
    broken=bars.drop(bars.index[-1]); ev2,_,skip2=analyze(broken,pd.DataFrame(c)); assert len(ev2)==3 and len(skip2)==1
    # No current or future event may appear in historical analog paths.
    base=pd.concat([ev.assign(date=str(y)+'-'+ev.date.str[5:],month_move_pct=0) for y in range(2010,2024)],ignore_index=True)
    basepaths={r.date:np.zeros(30 if r.kind=='quarter' else 10) for _,r in base.iterrows()}
    wf,ap=walk_forward(base,basepaths); assert len(ap)>0 and (ap.historical_date<ap.event_date).all()
    assert not probability_check(wf).empty
    print('PASS: month/quarter windows, missing-data skip, touch vs close, historical-only analogs (synthetic data).')

def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--bars'); p.add_argument('--calendar'); p.add_argument('--features'); p.add_argument('--tz'); p.add_argument('--bar-end',action='store_true'); p.add_argument('--out',default='results'); p.add_argument('--self-test',action='store_true')
    args=p.parse_args()
    if args.self_test: self_test(); return
    if not args.bars: p.error('--bars is required')
    bars=load_bars(args.bars,args.tz,args.bar_end); cal=calendar(bars,args.calendar)
    events,paths,skipped=analyze(bars,cal)
    if events.empty: raise SystemExit('没有完整月末样本，请检查 SPX 1分钟数据与日历。')
    events=attach_external(events,args.features)
    events,analogs=walk_forward(events,paths); summary=summarize(events); check=probability_check(events)
    out=Path(args.out); out.mkdir(parents=True,exist_ok=True)
    for n,df in [('events',events),('summary',summary),('analog_paths',analogs),('skipped',skipped),('probability_check',check)]: df.to_csv(out/f'{n}.csv',index=False,encoding='utf-8-sig')
    print(summary.to_string(index=False)); print(f'Samples: {len(events)}; skipped: {len(skipped)}. No option P&L computed.')
if __name__=='__main__': main()
