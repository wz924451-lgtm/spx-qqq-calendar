#!/usr/bin/env python3
"""QQQ shares-only close pullback research alert; no broker or order execution."""
import argparse, json, os, time, math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import pandas as pd
import requests
import exchange_calendars as xc

ET=ZoneInfo("America/New_York")
CN=ZoneInfo("Asia/Shanghai")
STATE=Path(".qqq-swing-cache/last_signal.json")
UA={"User-Agent":"Mozilla/5.0"}
def chart(interval, span):
    for host in ("query1.finance.yahoo.com","query2.finance.yahoo.com"):
        try:
            r=requests.get(f"https://{host}/v8/finance/chart/QQQ",params={"range":span,"interval":interval,"includePrePost":"false"},headers=UA,timeout=7)
            r.raise_for_status()
            j=r.json()["chart"]["result"][0]
            if j.get("meta",{}).get("symbol")!="QQQ": raise ValueError("wrong symbol")
            a=pd.DataFrame(j["indicators"]["quote"][0],index=pd.to_datetime(j["timestamp"],unit="s",utc=True).tz_convert(ET))
            a=a[["open","high","low","close"]].sort_index()
            return a[~a.index.duplicated(keep=False)]
        except Exception:
            continue
    raise RuntimeError("QQQ chart data unavailable")

def good(x): return pd.notna(x) and math.isfinite(float(x)) and float(x)>0
def setup(today):
    return xc.get_calendar("XNYS",start=str(today-timedelta(days=100)),end=str(today+timedelta(days=14)))
def session_close(cal,ds): return cal.session_close(pd.Timestamp(ds)).tz_convert(ET)
def ts_at(ds,h,m): return pd.Timestamp(datetime(ds.year,ds.month,ds.day,h,m,tzinfo=ET))
def qualifies(price,prev,two):
    return all(good(x) for x in (price,prev,two)) and price<prev and price/two<=0.99+1e-12
def latest_eligible(values,last=None):
    out=[]
    for i,flag in values:
        if flag and (last is None or i-last>=8):
            out.append(i);last=i
    return out

def historical(cal,daily,bars,today):
    dates=[s.date() for s in cal.sessions_in_range(pd.Timestamp(today-timedelta(days=58)),pd.Timestamp(today))]
    if len(dates)<20: raise ValueError("insufficient trading calendar")
    closes={t.date():float(v) for t,v in daily.close.items() if t.date()<today and good(v)}
    history=[]; missing=[]
    for i,ds in enumerate(dates[:-1]):
        if i<2 or session_close(cal,ds).hour!=16: continue
        t=ts_at(ds,15,50)
        if t not in bars.index or not good(bars.loc[t,"close"]) or dates[i-1] not in closes or dates[i-2] not in closes:
            missing.append(ds);continue
        history.append((i,qualifies(float(bars.loc[t,"close"]),closes[dates[i-1]],closes[dates[i-2]])))
    if len(history)<25 or len(missing)>2 or any(ds in dates[-10:-1] for ds in missing):
        raise ValueError("insufficient recent 15:55 history; refuse unreliable cooldown")
    if dates[-2] not in closes or dates[-3] not in closes: raise ValueError("missing prior daily closes")
    last=None
    if STATE.exists():
        saved=json.loads(STATE.read_text()).get("last_signal")
        for i,ds in enumerate(dates):
            if ds.isoformat()==saved:
                last=i;break
    eligible=latest_eligible([(i,v) for i,v in history if last is None or i>last],last)
    if eligible:last=eligible[-1]
    return dates,closes[dates[-2]],closes[dates[-3]],last

def record(ds):
    STATE.parent.mkdir(parents=True,exist_ok=True)
    STATE.write_text(json.dumps({"last_signal":ds.isoformat()}))

def message(today,price,prev,two,opening,high,low,at):
    change=(price/prev-1)*100; decline=(price/two-1)*100
    ran=(high-low)/prev*100; body=(price/opening-1)*100
    closepos=(price-low)/(high-low) if high>low else .5
    red=ran>=2 and body<=-1 and closepos<=.3
    candle="长阴收低（15:55快照，尚非最终日K）" if red else "普通回撤"
    return (f"📈 QQQ正股反弹观察 | {today:%m-%d}\n"
            f"入场参考：信号当天15:55 ET（北京时间{at.astimezone(CN):%H:%M}）\n"
            f"QQQ {price:.2f}美元｜今日 {change:+.2f}%｜两日 {decline:+.2f}%\n"
            f"形态：{candle}；不买期权。\n"
            "历史：80次信号，5个交易日后上涨59次（73.8%），平均+1.28%。\n"
            "风险：历史最差5天-9.93%；隔夜跳空会越过止损。已有仓位不加仓；若提醒迟到或价格变化大，不按历史参考价追单。\n"
            "仅研究提醒，不自动下单。")

def market_snapshot(today,bars):
    expected=pd.date_range(ts_at(today,9,30),ts_at(today,15,54),freq="min")
    session=bars.reindex(expected)
    if len(session)!=325 or not session.map(good).all().all(): raise ValueError("incomplete completed regular minutes")
    return float(session.close.iloc[-1]),float(session.open.iloc[0]),float(session.high.max()),float(session.low.min())

def send(msg,notify):
    print(msg)
    if not notify:return
    url=os.environ.get("DISCORD_WEBHOOK","")
    if not url: raise RuntimeError("Discord webhook not configured")
    try:r=requests.post(url,json={"content":msg,"allowed_mentions":{"parse":[]}},timeout=8)
    except Exception:raise RuntimeError("Discord request failed") from None
    if not 200<=r.status_code<300:raise RuntimeError(f"Discord HTTP {r.status_code}")

def run(notify,smoke=False):
    now=datetime.now(ET);today=now.date()
    cal=setup(today)
    if smoke:
        while not cal.is_session(pd.Timestamp(today)) or (today==now.date() and now.hour<16) or session_close(cal,today).hour!=16:
            today-=timedelta(days=1)
    if not cal.is_session(pd.Timestamp(today)) or session_close(cal,today).hour!=16:
        print("No full session; skip");return
    cutoff=ts_at(today,15,55);deadline=ts_at(today,15,59)
    if not smoke and pd.Timestamp.now(tz=ET)>=deadline:
        print("Late schedule; no stale alert");return
    daily=chart("1d","3mo"); hist=chart("5m","60d")
    dates,prev,two,last=historical(cal,daily,hist,today)
    if smoke:
        t=ts_at(today,15,50)
        if t not in hist.index or not good(hist.loc[t,"close"]):raise ValueError("historical smoke data missing")
        price=float(hist.loc[t,"close"])
        print(f"Smoke only: {today}, reference {price:.2f}, eligible={qualifies(price,prev,two)}, cooldown={last is not None and len(dates)-1-last<8}")
        return
    if last is not None and len(dates)-1-last<8:
        print("8-session cooldown; no signal");return
    while pd.Timestamp.now(tz=ET)<cutoff+pd.Timedelta(seconds=5):
        time.sleep(2)
    snap=None
    while pd.Timestamp.now(tz=ET)<deadline:
        try:snap=market_snapshot(today,chart("1m","5d"));break
        except Exception:time.sleep(7)
    if snap is None or pd.Timestamp.now(tz=ET)>=deadline:
        print("Data late or incomplete; no stale alert");return
    p,o,h,l=snap
    if not qualifies(p,prev,two):
        print("No qualifying pullback");return
    send(message(today,p,prev,two,o,h,l,cutoff),notify)
    if notify:record(today)

def self_test():
    assert qualifies(99,100,100)
    assert not qualifies(99.01,100,100)
    assert not qualifies(99,98,100)
    assert not qualifies(float("nan"),100,100)
    assert latest_eligible([(0,True),(2,True),(7,True),(8,True),(15,True),(16,True)])==[0,8,16]
    assert latest_eligible([(5,True),(8,True),(13,True)],last=5)==[13]
    dt=pd.Timestamp("2026-12-28").date()
    ix=pd.date_range(ts_at(dt,9,30),ts_at(dt,15,54),freq="min")
    df=pd.DataFrame({"open":100.,"high":101.,"low":98.,"close":99.},index=ix)
    assert market_snapshot(dt,df)==(99.,100.,101.,98.)
    try:market_snapshot(dt,df.iloc[:-1])
    except ValueError:pass
    else:raise AssertionError("incomplete minute bars accepted")
    assert "73.8%" in message(dt,99,100,101,100,101,98,ts_at(dt,15,55))
    print("Self-test passed: threshold, cooldown, completed bars, message.")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=["self-test","smoke","notify"],default="self-test")
    arg=parser.parse_args()
    if arg.mode=="self-test":self_test()
    else:run(arg.mode=="notify",smoke=arg.mode=="smoke")
