#!/usr/bin/env python3
"""V1.7 QQQ-only cloud calendar observations. No orders, no raw market-data storage."""
import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from datetime import timedelta
import pandas as pd
import numpy as np
import spx_calendar as legacy
import macro_events as macro

NY = legacy.NY
ONE = pd.Timedelta(minutes=1)
STATE = Path('.live_state.json')
COLS = ['open','high','low','close']


def request_json(url, params, headers, source):
    req = Request(url+'?'+urlencode(params), headers={'Accept':'application/json',**headers})
    try:
        with urlopen(req,timeout=20) as res:
            return json.load(res)
    except HTTPError as exc:
        raise RuntimeError(f'{source} HTTP {exc.code}; 检查权限和密钥') from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError(f'{source} 请求失败') from None


def fetch(symbol, start, end):
    if symbol == 'QQQ':
        key,secret = (os.getenv(k,'').strip() for k in ('ALPACA_API_KEY','ALPACA_SECRET_KEY'))
        if not key or not secret: raise RuntimeError('未配置 Alpaca 密钥，跳过 QQQ')
        data = request_json('https://data.alpaca.markets/v2/stocks/QQQ/bars',
            {'timeframe':'1Min','start':start.tz_convert('UTC').isoformat(),
             'end':end.tz_convert('UTC').isoformat(),'feed':'iex','adjustment':'raw','limit':10000},
            {'APCA-API-KEY-ID':key,'APCA-API-SECRET-KEY':secret},'Alpaca QQQ')
        if data.get('next_page_token'): raise RuntimeError('QQQ 返回未完整分页')
        rows = data.get('bars') or []
        ts = pd.to_datetime([r['t'] for r in rows], utc=True)
    else: raise ValueError('unsupported symbol')
    idx = pd.DatetimeIndex(ts).tz_convert(NY)
    df = pd.DataFrame([[r[k] for k in 'ohlc'] for r in rows],columns=COLS,index=idx).sort_index()
    if df.empty: raise RuntimeError(f'{symbol} 无行情')
    if (df.index.has_duplicates or (df.index.second!=0).any() or
        (df.index.microsecond!=0).any() or not np.isfinite(df.to_numpy(dtype=float)).all() or
        (df<=0).any().any() or (df.high<df[['open','low','close']].max(axis=1)).any() or
        (df.low>df[['open','high','close']].min(axis=1)).any()):
        raise RuntimeError(f'{symbol} 无效分钟数据')
    return df.loc[(df.index>=start)&(df.index<end)]


def plan(cal,now):
    today=now.date()
    rows=cal[cal.date==today]
    if rows.empty: return None
    row=rows.iloc[0]
    op,cl=row.open,row.close
    if not op<=now<cl: return None
    month_last=not any(d>today and d.month==today.month and d.year==today.year for d in cal.date)
    month_start=cl-pd.Timedelta(minutes=30 if today.month in (3,6,9,12) else 10)
    events=[e for e in legacy.holiday_events(cal) if e['layout_date']==today]
    macro_kinds=[k for k,days in macro.DATES.items() if today in days]
    def clock(h,m): return op.replace(hour=h,minute=m)
    active_macro=[k for k in macro_kinds if
        (k=='FOMC' and clock(13,55)<=now<clock(15,30)) or
        (k!='FOMC' and (clock(9,35)<=now<clock(10,35) or cl-pd.Timedelta(minutes=30)<=now<cl))]
    active_month=month_last and month_start<=now<cl
    if not (events or active_macro or active_month): return None
    prior=cal[cal.date<today].iloc[-1]
    return dict(op=op,cl=cl,prior=prior,holiday=events,macro=active_macro,
                month=active_month,month_start=month_start)


def block(df,a,b):
    if b<=a: return None
    idx=pd.date_range(a,b-ONE,freq='min')
    return df.loc[idx] if idx.isin(df.index).all() else None


def evaluate(symbol,df,p,now):
    """Only completed candles, no hindsight, no signal outside declared window."""
    cutoff=min((now-pd.Timedelta(seconds=15)).floor('min'),p['cl'])
    op,cl=p['op'],p['cl']
    if cutoff<=op or cutoff-ONE not in df.index:
        raise RuntimeError(f'{symbol} 最新预期分钟K线缺失；可能延迟，跳过')
    def clock(h,m): return op.replace(hour=h,minute=m)
    def fresh(t): return pd.Timedelta(0)<=now-t<=pd.Timedelta(minutes=5,seconds=30)
    result=[]
    if symbol=='QQQ':
        if p['month']:
            # Actual observed range, not forecast or an options entry signal.
            look=block(df,p['month_start']-pd.Timedelta(minutes=30),p['month_start'])
            if look is not None:
                name='季末30分钟' if op.month in (3,6,9,12) else '月末10分钟'
                pre=block(df,p['month_start']-pd.Timedelta(minutes=60),p['month_start']-pd.Timedelta(minutes=30))
                span=float(look.high.max()-look.low.min())
                previous_span=float(pre.high.max()-pre.low.min()) if pre is not None else 0
                comparison=f'最近30分钟振幅为之前30分钟的 {span/previous_span:.2f} 倍。' if previous_span>0 else '前段数据不足，无法比较振幅。'
                result.append(('month',f'{name}观察窗口已开始。{comparison}仅说明已发生的波动，不预测尾盘大波动，不提供买入指令。'))
        if p['holiday']:
            day=block(df,op,cutoff)
            if day is not None:
                c=legacy.confirmed_low_candidate(day)
                if c and fresh(c[0]):
                    labels='、'.join(legacy.LABELS[e['event']] for e in p['holiday'])
                    targets='、'.join(sorted({str(e['target_date']) for e in p['holiday']}))
                    result.append(('holiday',f'{labels}｜目标交易日 {targets}｜已出现原模型首个5分钟局部低点候选（左右各2根已确认）。仅供观察，不代表当日最低点。'))
    for kind in p['macro']:
        label=macro.LABELS[kind]
        prior_close=p['prior'].close-ONE
        if kind=='FOMC':
            rng_start=clock(14,30); last=clock(15,15); exit_at=clock(15,30)
            allowed=(-1,1)
            if now>=clock(13,55) and now<clock(14,55) and now.date() in macro.SEP_DATES and fresh(clock(13,55)):
                result.append((kind+'-A',f'{label} A｜SEP公开研究观察窗口开始（13:55–14:55 ET）。历史参考，不是买入指令。'))
        else:
            if prior_close not in df.index or op not in df.index: continue
            delta=float(df.loc[op,'open'])-float(df.loc[prior_close,'close'])
            allowed=(-1,) if delta>0 else (1,) if delta<0 else ()
            rng_start=op;last=clock(10,30);exit_at=clock(11,0)
            morning=block(df,op,clock(10,0)) if cutoff>=clock(10,0) else None
            if now>=cl-pd.Timedelta(minutes=30) and morning is not None:
                change=float(morning.close.iloc[-1])-float(df.loc[prior_close,'close'])
                if change:
                    result.append((kind+'-A',f'{label} A｜前收至10:00方向：{"向上" if change>0 else "向下"}；尾盘30分钟动量研究观察。'))
        if now>=exit_at or not allowed or cutoff<rng_start+pd.Timedelta(minutes=10): continue
        opening=block(df,rng_start,rng_start+pd.Timedelta(minutes=5))
        if opening is None: continue
        hi,lo=opening.high.max(),opening.low.min()
        t=rng_start+pd.Timedelta(minutes=5)
        while t+pd.Timedelta(minutes=5)<=min(last,cutoff):
            end=t+pd.Timedelta(minutes=5)
            bars=block(df,t,end)
            if bars is None: break
            close=bars.close.iloc[-1]
            sign=1 if close>hi else -1 if close<lo else 0
            if sign in allowed:
                if fresh(end):
                    detail='记者会区间突破' if kind=='FOMC' else '开盘缺口反转确认'
                    result.append((kind+'-B',f'{label} B｜{detail}：{"向上" if sign>0 else "向下"}｜5分钟K线于 {end:%H:%M} ET 收盘确认。仅研究提醒。'))
                break
            t=end
    return result


def load_state(day):
    if not STATE.exists(): return {'day':day,'sent':[]}
    data=json.loads(STATE.read_text())
    if data.get('day')!=day: return {'day':day,'sent':[]}
    if not isinstance(data.get('sent'),list): raise RuntimeError('去重状态无效')
    return data


def main(mode):
    now=pd.Timestamp.now(tz=NY)
    today=now.date()
    cal=legacy.exchange_schedule(today-timedelta(days=40),today+timedelta(days=40))
    p=plan(cal,now)
    if mode=='check':
        rows=cal[cal.date<=today]
        row=rows.iloc[-1]
        end=min(row.close,(now-pd.Timedelta(seconds=15)).floor('min'))
        if end<=row.open and len(rows)>1:
            row=rows.iloc[-2];end=row.close
        error=False
        for symbol in ('QQQ',):
            try:
                df=fetch(symbol,max(row.open,end-pd.Timedelta(minutes=30)),end)
                lag=(now-(df.index[-1]+ONE)).total_seconds()/60
                print(f'{symbol}: 获取成功，{len(df)}根；最新K线距离当前{lag:.1f}分钟（休市时不得判断实时权限）')
            except RuntimeError as exc:
                print(str(exc));error=True
        return int(error)
    if not p:
        print('非相关日期或观察时段，不请求行情')
        return 0
    state=load_state(str(today))
    # Keep only opaque event codes, never write prices, raw candles or credentials.
    cutoff=min((now-pd.Timedelta(seconds=15)).floor('min'),p['cl'])
    if cutoff<=p['op']: return 0
    errors=[]
    for symbol in ('QQQ',):
        keys=('ALPACA_API_KEY','ALPACA_SECRET_KEY')
        if not all(os.getenv(k,'').strip() for k in keys):
            print(f'{symbol}: 数据密钥未配置，本次不发送行情观察')
            continue
        try:
            start=p['prior'].close-ONE if p['macro'] else p['op']
            df=fetch(symbol,start,cutoff)
            signals=evaluate(symbol,df,p,now)
            for event,msg in signals:
                k=f'{today}:{symbol}:{event}'
                if k in state['sent']: continue
                # Do not send after session close or if the run was stuck.
                wall=pd.Timestamp.now(tz=NY)
                if wall>=p['cl'] or wall-now>pd.Timedelta(minutes=1):
                    print(f'{symbol}: 运行耗时过长或已收盘，不发即时观察'); continue
                source='Alpaca IEX（单一交易所）'
                notification=f'📅 {symbol} 云端日历研究｜{source}\n{msg}\n数据截止 {cutoff:%H:%M} ET；GitHub 调度可能延迟。未验证期权收益。'
                if mode=='dry-run':
                    print(f'{symbol}: {event} 已确认（仅预览）')
                    continue
                legacy.send_discord(notification)
                state['sent'].append(k)
                tmp=STATE.with_suffix('.tmp');tmp.write_text(json.dumps(state));tmp.replace(STATE)
                print(f'{symbol}: {event} 已通知')
        except RuntimeError as exc:
            print(str(exc));errors.append(symbol)
    return int(bool(errors))


def self_test():
    date=pd.Timestamp('2026-12-09',tz=NY)
    # Deterministic offline schedule fixture; actual runtime uses XNYS.
    days=pd.date_range('2026-11-16','2027-01-15',freq='B',tz=NY)
    cal=pd.DataFrame({'date':days.date,'open':days+pd.Timedelta(hours=9,minutes=30),
                      'close':days+pd.Timedelta(hours=16)})
    row=cal[cal.date==date.date()].iloc[0]
    now=date+pd.Timedelta(hours=14,minutes=40,seconds=20)
    p=plan(cal,now); assert p and 'FOMC' in p['macro']
    idx=pd.date_range(row.open,now.floor('min')-ONE,freq='min')
    vals=np.full(len(idx),600.)
    vals[idx>=date+pd.Timedelta(hours=14,minutes=35)]=602
    df=pd.DataFrame({'open':vals,'high':vals+.2,'low':vals-.2,'close':vals},index=idx)
    assert any(k=='FOMC-B' for k,_ in evaluate('QQQ',df,p,now))
    try: evaluate('QQQ',df.iloc[:-1],p,now)
    except RuntimeError: pass
    else: raise AssertionError('stale data accepted')
    # Dedup/event-window and late confirmation guard: add six completed
    # minutes to the original fixture; the 14:40 signal is now stale.
    later=now+pd.Timedelta(minutes=6)
    ext=pd.date_range(df.index[-1]+ONE,later.floor('min')-ONE,freq='min')
    late=pd.concat([df,pd.DataFrame({'open':602.,'high':602.2,'low':601.8,'close':602.},index=ext)])
    assert not any(k=='FOMC-B' for k,_ in evaluate('QQQ',late,p,later))
    assert not plan(cal,date+pd.Timedelta(hours=8))
    print('PASS 云端事件、收盘K线、缺失行情保护（模拟）')
    return 0

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--mode',choices=['scan','check','dry-run','self-test'],default='scan')
    args=ap.parse_args()
    raise SystemExit(self_test() if args.mode=='self-test' else main(args.mode))
