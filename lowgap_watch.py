#!/usr/bin/env python3
"""Non-earnings low-gap stock observations. No option signal or automatic orders."""
import argparse, io, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
import pandas as pd
import exchange_calendars as xc
import earnings_watch as ew

ET,CN=ew.ET,ew.CN
CAP_MIN=ew.CAP_MIN
at=ew.at
WORKERS=10

def now():return ew.now()

def wait_until(t,clock=None,pause=None):
    clock=clock or now;pause=pause or time.sleep
    while clock()<t:pause(min(5,max(.05,(t-clock()).total_seconds())))

def schedule(d):
    cal=xc.get_calendar("XNYS",start=str(d-timedelta(days=75)),end=str(d+timedelta(days=25)))
    today=pd.Timestamp(d)
    if not cal.is_session(today):return None
    old=[x.date() for x in cal.sessions_in_range(pd.Timestamp(d-timedelta(days=70)),today) if x<today][-21:]
    if len(old)!=21:raise RuntimeError("Incomplete session calendar")
    return cal,old

def session_open(cal,d):return cal.session_open(pd.Timestamp(d)).to_pydatetime().astimezone(ET)
def session_close(cal,d):return cal.session_close(pd.Timestamp(d)).to_pydatetime().astimezone(ET)
def full_session(cal,d):return session_open(cal,d)==at(d,9,30) and session_close(cal,d)==at(d,16,0)
def exit_after_five(cal,d):
    future=[x.date() for x in cal.sessions_in_range(pd.Timestamp(d),pd.Timestamp(d+timedelta(days=20))) if x.date()>d]
    if len(future)<5:raise RuntimeError("Missing exit calendar")
    return session_close(cal,future[4])

def day_daily(t):
    result={}
    for tm,row in ew.chart(t,"1d","3mo").items():
        if tm.date() in result:raise ValueError("duplicated daily prices")
        result[tm.date()]=row
    return result

def prior_levels(daily,days):
    if len(days)!=20 or any(d not in daily for d in days):raise ValueError("missing 20 prior sessions")
    prev=daily[days[-1]]["close"];lo20=min(daily[d]["low"] for d in days)
    if not ew.valid(prev) or not ew.valid(lo20):raise ValueError("invalid historical prices")
    return prev,lo20

def minute_data(t,d,span):
    opening=at(d,9,30)
    data={}
    for tm,row in ew.chart(t,"1m",span).items():
        if tm.date()==d and opening<=tm<at(d,16,0):
            n=(tm-opening).total_seconds()/60
            if int(n)!=n:raise ValueError("unaligned minute bar")
            data[int(n)]=row
    return data

def opening_filter(opening,prev,lo20,cap):
    return all(ew.valid(x) for x in (opening,prev,lo20,cap)) and cap>=CAP_MIN and opening/prev<=.95+1e-10 and opening<lo20

def opening_state(b,completed,prev,lo20,cap):
    """None = lack of current data; reject/watch/final states only causal."""
    if completed<1 or 0 not in b:return None
    opening=b[0]["open"]
    if not opening_filter(opening,prev,lo20,cap):return "reject"
    if completed<5 or any(i not in b for i in range(5)):return "watch"
    return "confirmed" if b[4]["close"]>opening else "reject_after_watch"

def fmt(tm):
    return f"{tm:%m-%d %H:%M} ET / 北京{tm.astimezone(CN):%m-%d %H:%M}"

def opening_text(d,row,opening,prev,lo20,cut,confirmed,next_session):
    gap=(opening/prev-1)*100
    label="首5分钟收阳已确认" if confirmed else "开盘候选，先观察"
    tm=at(d,9,35) if confirmed else at(d,9,31)
    finish=f"下一实际交易日{fmt(at(next_session,15,55))} 复核后才可能提示正股做多；今日不买。" if confirmed else "等09:35 ET首5分钟收阳确认；今日不买。"
    return (f"🟡 非财报低开反弹观察｜{row['ticker']}｜{label}\n"
            f"{fmt(tm)}｜开盘${opening:.2f}（{gap:+.2f}%）｜前20日最低${lo20:.2f}｜市值约{row['cap']/1e8:.0f}亿美元\n"
            f"{finish}\nSEC截至{fmt(cut)}未检出已知业绩相关披露；不是完整财报日历。不下单。")

def entry_text(d,row,signal,price,exit_tm,cut):
    return (f"🟢 非财报低开反弹｜{row['ticker']} 正股做多观察\n"
            f"D0 {signal['date']}：开盘低开{signal['gap']:.2f}%，低于过去20日最低价，首5分钟收阳。\n"
            f"入场：{fmt(at(d,15,55))}｜参考价${price:.2f}（15:54已完成K线收盘，不是保证成交价）。\n"
            f"持有参考：入场后5个交易日，{fmt(exit_tm)}收盘观察退出。\n"
            "历史正股未设止损：59/65（90.8%）上涨，平均+7.36%；近一年10/12，同日等权20/26；最差浮亏-11.99%。开盘5分钟低点止损会明显降低历史胜率，暂无验证过的止损。\n"
            f"SEC截至{fmt(cut)}未检出已知业绩披露（非完整财报日历）；正股研究非期权收益，不自动下单。")

def open_history(t,days):
    return prior_levels(day_daily(t),days)

def prefetch_history(tickers,days):
    out={};bad=set()
    def task(t):
        try:return t,open_history(t,days)
        except Exception:return t,None
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for future in as_completed([pool.submit(task,t) for t in tickers]):
            t,h=future.result()
            if h is None:bad.add(t)
            else:out[t]=h
    return out,bad

def get_open_snapshot(d,start,deadline):
    wait_until(at(d,9,26))
    while now()<deadline:
        try:
            data=ew.fetch_cache()
            if data["date"]!=d.isoformat():raise ValueError("wrong date")
            meta=data["non_earnings"]
            out=ew.validate_lowgap_snapshot(meta,d,start)
            print(f"Fresh low-gap SEC morning snapshot: {len(out)} eligible; coverage {meta['checked']}/{meta['universe']}",flush=True)
            return meta,out
        except Exception:time.sleep(5)
    raise RuntimeError("Fresh same-session per-ticker SEC morning certificate missing; no low-gap opening signals")

def watch_open(d,eligible,history,cut,next_session,fetch=None,emit=None,clock=None,pause=None):
    """Opening pass and confirmation; at most one candidate/watch per ticker."""
    fetch=fetch or minute_data;emit=emit or ew.send;clock=clock or now;pause=pause or time.sleep
    opening=at(d,9,30);pre_deadline=at(d,9,35);deadline=at(d,9,38)
    active={t:r for t,r in eligible.items() if t in history}
    errors=set(eligible)-set(active);pre=set();formal=set();pre_missed=set();checked=set()
    if not active:
        if errors:raise RuntimeError("No usable history")
        print("No SEC-cleared low-gap stock candidates");return
    wait_until(opening+timedelta(minutes=1,seconds=5),clock,pause)
    while active and clock()<deadline:
        def task(t):
            captured=clock()
            try:
                b=fetch(t,d,"1d")
                completed=max(0,int((captured-opening-timedelta(seconds=5)).total_seconds()//60))
                return t,b,completed
            except Exception:return t,{},0
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for f in as_completed([pool.submit(task,t) for t in active]):
                t,b,completed=f.result()
                if t not in active:continue
                r=active[t];prev,lo20=history[t];state=opening_state(b,completed,prev,lo20,r["cap"])
                if state is None:continue
                checked.add(t)
                if state=="reject":
                    active.pop(t);continue
                op=b[0]["open"]
                eligible_pre=opening_filter(op,prev,lo20,r["cap"])
                if eligible_pre and t not in pre:
                    pre.add(t)
                    if clock()>=pre_deadline:pre_missed.add(t)
                    else:
                        try:emit(opening_text(d,r,op,prev,lo20,cut,False,next_session))
                        except Exception:errors.add(t)
                if state in ("confirmed","reject_after_watch"):
                    active.pop(t)
                    if state=="confirmed":
                        if clock()>=deadline:errors.add(t);continue
                        if t not in formal:
                            formal.add(t)
                            try:emit(opening_text(d,r,op,prev,lo20,cut,True,next_session))
                            except Exception:errors.add(t)
        if active and clock()<deadline:pause(5)
    print(f"Low-gap open coverage: {len(checked)}/{len(eligible)}, {len(pre)-len(pre_missed)} opening candidates, {len(formal)} D0 watches, {len(pre_missed)} late candidates skipped, {len(active)+len(errors)} unavailable/errors",flush=True)
    if active or errors or pre_missed:raise RuntimeError("Incomplete/late low-gap opening coverage; no stale retries")

def live_open():
    d=now().date();info=schedule(d)
    if info is None:print("Market closed");return
    cal,old=info
    if not full_session(cal,d):print("Shortened session not in tested D0 regime; skip");return
    if now()>=at(d,9,38):raise RuntimeError("Opening watcher started too late")
    days=old[-20:];history={}
    # Preload the currently published universe before the morning cache arrives.
    # No signal relies on preliminary universe membership; reconcile fresh SEC cert.
    if now()<at(d,9,24):
        try:
            provisional=ew.universe()
            history,_=prefetch_history([r["ticker"] for r in provisional],days)
        except Exception:print("Early history preload incomplete; use fresh SEC cache")
    meta,eligible=get_open_snapshot(d,at(days[-2],9,30),at(d,9,33))
    missing=[t for t in eligible if t not in history]
    if missing:
        extra,_=prefetch_history(missing,days);history.update(extra)
    after=[x.date() for x in cal.sessions_in_range(pd.Timestamp(d),pd.Timestamp(d+timedelta(days=14))) if x.date()>d]
    if not after:raise RuntimeError("Next trading session unavailable")
    watch_open(d,eligible,history,ew.public_time(meta["cutoff"]),after[0])

def reconstruct_one(t,row,d0,days,daily_fn=None,minute_fn=None):
    """Reconstruct D0 from completed prior bars and D0-certified cap metadata."""
    daily_fn=daily_fn or day_daily;minute_fn=minute_fn or minute_data
    daily=daily_fn(t)
    prev,lo20=prior_levels(daily,days)
    if d0 not in daily:raise ValueError("D0 daily bar missing")
    daily_open=daily[d0]["open"]
    if not ew.valid(daily_open):raise ValueError("D0 daily open invalid")
    # Cheap daily prefilter with tolerance, then exact D0 opening-minute check.
    if daily_open/prev>.95*1.0015 or daily_open/lo20>1.0015:return None
    b=minute_fn(t,d0,"5d")
    if any(i not in b for i in range(5)):raise ValueError("D0 first 5m incomplete")
    opening=b[0]["open"]
    if abs(opening/daily_open-1)>.0015:raise ValueError("D0 daily and minute open mismatch")
    if opening_state(b,5,prev,lo20,row["cap"])!="confirmed":return None
    return {"date":d0,"gap":(opening/prev-1)*100,"opening":opening,"lo20":lo20,"row":row}

def reconstruct(previous,d0,days):
    found={};failed=set()
    def task(t):
        try:return t,reconstruct_one(t,previous[t],d0,days),True
        except Exception:return t,None,False
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for f in as_completed([pool.submit(task,t) for t in previous]):
            t,x,ok=f.result()
            if not ok:failed.add(t)
            elif x is not None:found[t]=x
    print(f"D0 low-gap reconstruction: {len(found)} qualifying, {len(previous)-len(failed)}/{len(previous)} price coverage",flush=True)
    return found,failed

def entry_chart(row,signal,d,b,price,exit_tm):
    # Use completed 5-minute candles only, no 15:55 or later partial bar.
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    bg="#101827";fig,ax=plt.subplots(figsize=(9,4.5),dpi=145)
    fig.patch.set_facecolor(bg);ax.set_facecolor(bg)
    plotted=[]
    for i in range(0,385,5):
        if any(j not in b for j in range(i,i+5)):continue
        o=b[i]["open"];c=b[i+4]["close"]
        h=max(b[j]["high"] for j in range(i,i+5));l=min(b[j]["low"] for j in range(i,i+5))
        x=i/5;col="#36cba0" if c>=o else "#ff6879"
        ax.vlines(x,l,h,color=col,lw=1.0)
        if o==c:ax.hlines(c,x-.33,x+.33,color=col,lw=1.7)
        else:ax.add_patch(Rectangle((x-.33,min(o,c)),.66,abs(c-o),color=col))
        plotted.append((h,l))
    if not plotted or 384 not in b:plt.close(fig);raise ValueError("Missing entry chart")
    ax.axhline(price,color="#5cbdff",ls="--",lw=1.5,label=f"15:55 entry ref ${price:.2f}")
    ax.scatter(77,price,color="#5cbdff",marker="^",s=70,zorder=5)
    ax.set_xticks([0,12,24,36,48,60,72,77],["09:30","10:30","11:30","12:30","13:30","14:30","15:30","15:55"])
    ax.set_xlim(-1,78);ax.tick_params(colors="#e3edf8");ax.grid(axis="y",color="#a9b8cf",alpha=.14)
    ax.set_title(f"{row['ticker']} | {d} | Long stock watch",color="white",loc="left",fontsize=15,fontweight="bold")
    ax.set_xlabel(f"D0 {signal['date']} gap {signal['gap']:+.2f}% | Exit ref {exit_tm:%m-%d %H:%M} ET | No validated stop",color="#e3edf8")
    for spine in ax.spines.values():spine.set_color("#41516c")
    ax.legend(loc="best",facecolor=bg,labelcolor="#e3edf8")
    fig.tight_layout()
    buf=io.BytesIO()
    try:fig.savefig(buf,format="png",facecolor=bg)
    finally:plt.close(fig)
    return buf.getvalue()

def get_close_certificate(d,d0,start,previous,clock=None,pause=None,fetch=None):
    clock=clock or now;pause=pause or time.sleep
    fetch=fetch or (lambda:ew.fetch_public_json("lowgap_disclosures_close.json"))
    while clock()<at(d,15,58):
        try:
            meta=fetch();cleared=ew.validate_lowgap_close(meta,d,d0,start,previous)
            print(f"Fresh D1 SEC certificate, {len(cleared)}/{len(previous)} eligible",flush=True)
            return meta,cleared
        except Exception:pause(5)
    raise RuntimeError("Missing fresh same-session near-close SEC certificate; no entry")

def watch_close(d,found,cleared,cut,exit_tm,fetch=None,emit=None,render=None,clock=None,pause=None):
    fetch=fetch or minute_data;emit=emit or ew.send;render=render or entry_chart;clock=clock or now;pause=pause or time.sleep
    active={t:signal for t,signal in found.items() if t in cleared}
    if not active:
        print("No D0 reversals with individual D1 SEC clearance");return
    # 15:54 bar is completed by 15:55; allow publication a few seconds.
    wait_until(at(d,15,55)+timedelta(seconds=5),clock,pause)
    sent=set();errors=set();deadline=at(d,15,58)
    while active and clock()<deadline:
        def work(t):
            try:return t,fetch(t,d,"1d")
            except Exception:return t,{}
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for f in as_completed([pool.submit(work,t) for t in active]):
                t,b=f.result()
                if 384 not in b or not ew.valid(b[384]["close"]):continue
                sig=active.pop(t);row=sig["row"];price=b[384]["close"]
                if clock()>=deadline:errors.add(t);continue
                msg=entry_text(d,row,sig,price,exit_tm,cut);png=None
                try:png=render(row,sig,d,{i:v for i,v in b.items() if 0<=i<=384},price,exit_tm)
                except Exception:
                    msg+="\n图表暂不可用，请用券商实时K线核对。";errors.add(t)
                if clock()>=deadline:errors.add(t);continue
                # Mark before attempt: ambiguous Discord failure is not retried.
                sent.add(t)
                try:emit(msg,png)
                except Exception:errors.add(t)
        if active and clock()<deadline:pause(5)
    print(f"Low-gap D1 entry: {len(sent)} attempts, {len(active)} missing/late, {len(errors)} errors",flush=True)
    if active or errors:raise RuntimeError("Incomplete/late low-gap close coverage; no stale retries")

def live_close():
    d=now().date();info=schedule(d)
    if info is None:print("Market closed");return
    cal,old=info;d0=old[-1]
    if not full_session(cal,d) or not full_session(cal,d0):
        print("D0/D1 shortened session not tested; no entry");return
    if now()>=at(d,15,58):raise RuntimeError("Close watcher started too late")
    data=ew.fetch_cache()
    if data["date"]!=d.isoformat():raise RuntimeError("Missing D1 morning cache")
    if data.get("previous_non_earnings") is None:
        print("No matching D0 SEC snapshot; no entry (e.g. first startup day)");return
    start=at(old[-3],9,30)
    previous=ew.validate_lowgap_snapshot(data["previous_non_earnings"],d0,start)
    found,failed=reconstruct(previous,d0,old[:-1])
    if found:
        meta,cleared=get_close_certificate(d,d0,start,previous)
        watch_close(d,found,cleared,ew.public_time(meta["cutoff"]),exit_after_five(cal,d))
    else:print("No qualifying D0 low-gap reversals; no entry")
    if failed:raise RuntimeError("D0 price reconstruction incomplete; inspect coverage")

def self_test():
    from email.parser import BytesParser
    from email.policy import default
    import json
    d0=date(2026,12,28);d=date(2026,12,29)
    cal,old=schedule(d0)
    assert old[-1]==date(2026,12,24) and not full_session(cal,old[-1]) # Christmas Eve and holiday
    cal,old=schedule(d)
    assert old[-1]==d0 and full_session(cal,d)
    assert schedule(date(2026,12,25)) is None
    assert exit_after_five(cal,d).date()==date(2027,1,6)
    def bar(o,c):return {"open":o,"close":c,"high":max(o,c)+.1,"low":min(o,c)-.1,"volume":100}
    first={i:bar(94,95) for i in range(5)}
    assert opening_state(first,0,100,95,CAP_MIN) is None
    assert opening_state(first,1,100,95,CAP_MIN)=="watch"
    assert opening_state(first,5,100,94,CAP_MIN)=="reject" # strict new low
    assert opening_state(first,5,98,95,CAP_MIN)=="reject" # less than 5%
    assert opening_state({0:first[0],4:first[4]},5,100,95,CAP_MIN)=="watch"
    assert opening_state(first,5,100,95,CAP_MIN)=="confirmed"
    red={**first,4:bar(94,93)}
    assert opening_state(red,5,100,95,CAP_MIN)=="reject_after_watch"
    r={"ticker":"TEST","cik":1,"cap":CAP_MIN}
    history={date(2026,10,1)+timedelta(days=i):bar(100,100) for i in range(20)}
    days=sorted(history)
    daily={**history,d0:bar(94,95)}
    sig=reconstruct_one("TEST",r,d0,days,lambda t:daily,lambda *a:first)
    assert sig and round(sig["gap"])==-6
    assert reconstruct_one("TEST",r,d0,days,lambda t:daily,lambda *a:red) is None
    # Real opening flow with fake clock, first5 only visible after completion.
    current=[at(d0,9,30)];out=[]
    def clock():return current[0]
    def pause(s):current[0]+=timedelta(seconds=s)
    def fetch(t,dd,span):
        n=int((clock()-at(dd,9,30)).total_seconds()//60)
        return {i:v for i,v in first.items() if i<n}
    def emit(msg,png=None):out.append((clock(),msg,png))
    watch_open(d0,{"TEST":r},{"TEST":(100,95)},at(d0,9,26),d,fetch,emit,clock,pause)
    assert len(out)==2 and out[0][0]<at(d0,9,35) and out[1][0]>=at(d0,9,35)
    assert all("今日不买" in msg for _,msg,_ in out)
    current[0]=at(d,15,54);out.clear()
    all_b={i:bar(99,100) for i in range(386)}
    exit_tm=exit_after_five(cal,d)
    watch_close(d,{"TEST":sig},set(),at(d,15,48),exit_tm,lambda *a:all_b,emit,lambda *a:b"fake",clock,pause)
    assert not out
    watch_close(d,{"TEST":sig},{"TEST"},at(d,15,48),exit_tm,lambda *a:all_b,emit,lambda *a:b"fake",clock,pause)
    assert len(out)==1 and out[0][0]>=at(d,15,55) and out[0][2]==b"fake"
    assert all(x in out[0][1] for x in ("59/65","90.8%","7.36%","11.99%","15:55","01-06 16:00","15:48","正股","暂无验证过的止损"))
    png=entry_chart(r,sig,d,{i:v for i,v in all_b.items() if i<=384},100,exit_tm)
    assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png)>1000
    req=ew.webhook_request("https://example.invalid/webhook",out[0][1],png)
    parts=list(BytesParser(policy=default).parsebytes(("Content-Type: "+req.get_header("Content-type")+"\r\n\r\n").encode()+req.data).iter_parts())
    assert json.loads(parts[0].get_payload(decode=True))["content"]==out[0][1] and parts[1].get_payload(decode=True)==png
    ew.self_test_lowgap_certificates()
    print("Low-gap self-test passed: holidays, D0 opening/confirmation, prior-session reconstruction, per-ticker D1 exclusion, 15:55 reference, 5 actual sessions, PNG/multipart. No Discord.")

def smoke():
    daily=day_daily("AAPL");bars=ew.chart("AAPL","1m","5d")
    assert len(daily)>=21 and bars
    data=ew.fetch_cache()
    if data.get("non_earnings") is not None:
        dd=date.fromisoformat(data["date"])
        info=schedule(dd)
        if info:
            _,old=info
            ew.validate_lowgap_snapshot(data["non_earnings"],dd,at(old[-2],9,30))
    else:print("Legacy public cache: first new low-gap snapshot is awaiting scheduled prep")
    print("Low-gap data smoke passed: Yahoo daily and minutes, public earnings cache. No Discord.")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--mode",choices=["self-test","smoke","open","close"],default="self-test")
    mode=p.parse_args().mode
    {"self-test":self_test,"smoke":smoke,"open":live_open,"close":live_close}[mode]()
