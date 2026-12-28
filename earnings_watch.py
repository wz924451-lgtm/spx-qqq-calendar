#!/usr/bin/env python3
"""Earnings-day opening research, Discord observations only (no orders)."""
import argparse
import base64
import csv
import io
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from pathlib import Path

ET = ZoneInfo("America/New_York")
CN = ZoneInfo("Asia/Shanghai")
UTC = ZoneInfo("UTC")
UA = "Mozilla/5.0"
SEC_UA = "spx-qqq-calendar market research https://github.com/wz924451-lgtm/spx-qqq-calendar"
CAP_URL = "https://raw.githubusercontent.com/MeridianAlgo/TickerAtlas/main/data/US_Stocks.csv"
SEC_MAP = "https://www.sec.gov/files/company_tickers.json"
SEC_ROOT = "https://data.sec.gov/submissions/"
CAP_MIN = 100_000_000_000
PUT_CAP_MIN = 200_000_000_000
MAX_DELAY = timedelta(minutes=3)
SEC_LOCK = threading.Lock()
SEC_NEXT = 0.0

def now():
    return datetime.now(ET)

def at(d, h, m):
    return datetime(d.year,d.month,d.day,h,m,tzinfo=ET)

def read(url, sec=False, timeout=9):
    global SEC_NEXT
    if sec:
        with SEC_LOCK:
            delay = SEC_NEXT-time.monotonic()
            if delay > 0:
                time.sleep(delay)
            SEC_NEXT=time.monotonic()+0.22 # below 5 requests/sec
    req=Request(url,headers={"User-Agent":SEC_UA if sec else UA,"Accept":"*/*"})
    with urlopen(req,timeout=timeout) as r:
        return r.read()

def universe():
    try:
        mapping={x["ticker"]:int(x["cik_str"]) for x in json.loads(read(SEC_MAP,True)).values()}
    except Exception:
        mapping=json.loads(Path(__file__).with_name("earnings_cik_map.json").read_text())
        print("SEC ticker endpoint unavailable; using 2026-12-28 public ticker/CIK snapshot of US $10B+ issuers",flush=True)
    rows=list(csv.DictReader(io.StringIO(read(CAP_URL,timeout=30).decode("utf-8-sig"))))
    by_cik={}
    for r in rows:
        t=r["ticker"]
        if (not re.fullmatch("[A-Z]{1,5}",t) or t not in mapping
            or r["country"]!="United States" or r["currency"]!="USD"
            or r["quote_type"]!="EQUITY" or r.get("industry") in {"Shell Companies","Asset Management"}):
            continue
        try:
            cap=float(r["market_cap"])
            updated=datetime.fromisoformat(r["updated_at_utc"].replace("Z","+00:00"))
            assert updated.tzinfo is not None
        except (ValueError,TypeError,AssertionError):
            continue
        if not math.isfinite(cap) or cap<CAP_MIN or not timedelta(hours=-1)<=now()-updated<=timedelta(days=7):
            continue
        cik=mapping[t]
        if cik not in by_cik or cap>by_cik[cik]["cap"] or (cap==by_cik[cik]["cap"] and t>by_cik[cik]["ticker"]):
            by_cik[cik]={"ticker":t,"cik":cik,"cap":cap,"updated":updated.isoformat()}
    if len(by_cik)<50:
        raise RuntimeError("Market-cap universe unavailable/stale; do not use a fixed outdated list")
    print(f"Fresh cap universe: {len(by_cik)} US issuers, >=$100B",flush=True)
    return list(by_cik.values())

def event_in_window(recent, start, end):
    hits=[]
    for form,items,stamp in zip(recent["form"],recent["items"],recent["acceptanceDateTime"]):
        if form!="8-K" or "2.02" not in str(items) or not stamp: continue
        try: tm=datetime.fromisoformat(stamp.replace("Z","+00:00")).astimezone(ET)
        except ValueError: continue
        if start<=tm<end: hits.append(tm)
    return min(hits) if hits else None

def no_known_financial_filing(filings,start,end):
    """True only if the available recent SEC history certifies the requested window.

    Exclude 8-K Item 2.02 and 10-Q/K (including amendments); an absent or
    malformed relevant record/coverage is unknown, never an eligible ticker.
    This checks public filings, not a complete earnings-release calendar.
    """
    try:
        recent=filings["recent"]
        forms,items,stamps=(recent[k] for k in ("form","items","acceptanceDateTime"))
        if not forms or len(forms)!=len(items) or len(forms)!=len(stamps):
            return None
        times=[]
        blocked=False
        for form,item,stamp in zip(forms,items,stamps):
            relevant=form in ("8-K","8-K/A","10-Q","10-Q/A","10-K","10-K/A")
            try:
                tm=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                if tm.tzinfo is None:raise ValueError("timezone")
                tm=tm.astimezone(ET)
            except Exception:
                if relevant:return None
                continue
            times.append(tm)
            if not relevant or not start<=tm<end:continue
            if form in ("8-K","8-K/A"):
                if not isinstance(item,str) or not item.strip():return None
                if "2.02" in item:blocked=True
            else:
                blocked=True
        if not times:return None
        # SEC supplies older archive files when recent filings do not extend
        # far enough. Do not certify if the requested start is in that archive.
        if filings.get("files") and min(times)>start:return None
        return not blocked
    except Exception:return None

def scan_disclosures(stocks,start,end,non_start=None):
    def check(r):
        try:
            filings=json.loads(read(f"{SEC_ROOT}CIK{r['cik']:010}.json",True,timeout=6))["filings"]
            event=event_in_window(filings["recent"],start,end)
            cleared=no_known_financial_filing(filings,non_start,end) if non_start is not None else None
            return r,event,True,cleared
        except Exception:return r,None,False,None
    with ThreadPoolExecutor(max_workers=8) as pool:
        result=list(pool.map(check,stocks))
    failed_rows=[r for r,_,valid,_ in result if not valid]
    if failed_rows:
        with ThreadPoolExecutor(max_workers=4) as pool:
            retry=list(pool.map(check,failed_rows))
        result=[x for x in result if x[2]]+retry
    failures=[r["ticker"] for r,_,valid,_ in result if not valid]
    print(f"SEC coverage {len(result)-len(failures)}/{len(result)}; missing {','.join(failures) or 'none'}",flush=True)
    if len(failures)>len(stocks)*0.15:
        raise RuntimeError("SEC disclosure coverage inadequate; no unreliable alerts")
    cert={"checked":sum(valid and cleared is not None for _,_,valid,cleared in result),
          "eligible":[r for r,_,valid,cleared in result if valid and cleared is True]}
    if non_start is not None:
        print(f"Non-earnings exclusion coverage {cert['checked']}/{len(stocks)}; eligible {len(cert['eligible'])}",flush=True)
    return {r["ticker"]:{**r,"event":tm} for r,tm,valid,_ in result if valid and tm is not None},len(result)-len(failures),cert

def earnings_candidates(stocks,start,end):
    candidates,checked,_=scan_disclosures(stocks,start,end)
    return candidates,checked

def valid(x):
    return isinstance(x,(int,float)) and math.isfinite(x) and x>0

def chart(ticker,interval,span):
    for host in ("query1.finance.yahoo.com","query2.finance.yahoo.com"):
        try:
            url=f"https://{host}/v8/finance/chart/{ticker}?"+urlencode({"range":span,"interval":interval,"includePrePost":"false"})
            j=json.loads(read(url,timeout=5))["chart"]["result"][0]
            meta=j["meta"]
            if meta.get("symbol")!=ticker or meta.get("exchangeTimezoneName")!="America/New_York":
                raise ValueError("symbol/timezone mismatch")
            if interval=="1m" and meta.get("exchangeDataDelayedBy",0)>0:
                raise ValueError("explicit delayed data")
            q=j["indicators"]["quote"][0]
            out={}
            for i,ts in enumerate(j["timestamp"]):
                tm=datetime.fromtimestamp(ts,ET)
                row={k:q[k][i] for k in ("open","high","low","close","volume")}
                if not all(valid(row[k]) for k in ("open","high","low","close")): continue
                if row["high"]<max(row["open"],row["close"]) or row["low"]>min(row["open"],row["close"]) or row["high"]/row["low"]>1.5: continue
                if tm in out: raise ValueError("duplicated bars")
                out[tm]=row
            if not out: raise ValueError("empty chart")
            return out
        except Exception:
            continue
    raise RuntimeError(f"{ticker} {interval} chart unavailable")

def sessions(d):
    import exchange_calendars as xc
    import pandas as pd
    cal=xc.get_calendar("XNYS",start=str(d-timedelta(days=70)),end=str(d+timedelta(days=3)))
    session=pd.Timestamp(d)
    if not cal.is_session(session): return None
    old=[x for x in cal.sessions_in_range(pd.Timestamp(d-timedelta(days=60)),session) if x<session][-20:]
    if len(old)!=20: raise RuntimeError("insufficient session calendar")
    return [x.date() for x in old],cal.session_close(old[-1]).to_pydatetime().astimezone(ET)

def history(t,days):
    daily={tm.date():row for tm,row in chart(t,"1d","3mo").items()}
    bars=chart(t,"5m","60d")
    if any(d not in daily for d in days): raise ValueError("missing prior daily bars")
    five=[bars.get(at(d,9,30)) for d in days]
    avg=None
    if all(row and valid(row["volume"]) for row in five):
        avg=sum(row["volume"] for row in five)/20
    return daily[days[-1]]["close"],max(daily[d]["high"] for d in days),avg

def opening_watch(b,prev,hi20,avg5,completed,cap):
    """Opening-price screen only. It is not a trading signal."""
    if completed<1 or 0 not in b or not valid(prev) or not valid(cap) or not valid(b[0]["open"]):
        return []
    opening=b[0]["open"]
    gap=(opening/prev-1)*100
    sides=[]
    if cap>=PUT_CAP_MIN and gap>=8-1e-9 and valid(hi20) and opening>hi20:
        sides.append("PUT")
    if cap>=CAP_MIN and gap>=10-1e-9 and valid(avg5):
        sides.append("CALL")
    return sides

def opening_message(r,sides,d,opening,prev,hi20):
    op=at(d,9,30)
    gap=(opening/prev-1)*100
    msg=(f"🟡 财报开盘候选｜{r['ticker']}（{' / '.join(sides)}）\n"
         f"{op:%H:%M} ET / 北京{op.astimezone(CN):%H:%M}开盘价 ${opening:.2f}｜高开{gap:.2f}%｜市值约{r['cap']/1e8:.0f}亿美元\n"
         "仅候选观察，尚未确认入场，不提前下单。")
    if "PUT" in sides:
        tm=at(d,9,45)
        msg+=f"\n🔴 PUT候选：已高开≥8%、开盘超过前20日高点${hi20:.2f}；等{tm:%H:%M} ET（北京{tm.astimezone(CN):%H:%M}）首15分钟收阴才正式提醒。"
    if "CALL" in sides:
        tm=at(d,9,36)
        msg+=f"\n🟢 CALL候选：已高开≥10%；等首5分钟放量≥10倍且1分钟收盘突破首5分钟高点，最早{tm:%H:%M} ET（北京{tm.astimezone(CN):%H:%M}）确认。"
    return msg+"\n正式确认后再发K线图、正股入场/止损参考和持有时间。"

def signal(b,prev,hi20,avg5,completed,cap):
    """b maps minute index 0=09:30 to OHLCV; only completed contiguous bars count."""
    n=min(60,completed)
    if n<5 or any(i not in b for i in range(5)) or not valid(prev) or not valid(cap) or cap<CAP_MIN:return []
    opening=b[0]["open"]
    gap=(opening/prev-1)*100
    if gap<8-1e-9: return []
    signals=[]
    if cap>=PUT_CAP_MIN and n>=15 and all(i in b for i in range(15)) and opening>hi20 and b[14]["close"]<opening:
        signals.append(("PUT",15,gap,None,b[14]["close"]))
    v=[b[i]["volume"] for i in range(5)]
    if gap>=10-1e-9 and valid(avg5) and all(isinstance(x,(int,float)) and math.isfinite(x) and x>=0 for x in v):
        rv=sum(v)/avg5
        if rv>=10:
            high=max(b[i]["high"] for i in range(5))
            for i in range(5,n):
                if i not in b:break # cannot certify first breakout if a minute is missing
                if b[i]["close"]>high:
                    signals.append(("CALL",i+1,gap,rv,b[i]["close"]))
                    break
    return signals

def risk_levels(s,b):
    direction,m,_,_,entry=s
    # Structural reference, not a backtested stop or executable option quote.
    stop=max(b[i]["high"] for i in range(15)) if direction=="PUT" else min(b[i]["low"] for i in range(5))
    return entry,stop,abs(stop/entry-1)*100

def chart_png(r,s,d,b):
    # Draw only information available as of confirmation; no future candles.
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    direction,m,_,_,_=s
    entry,stop,risk=risk_levels(s,b)
    fig,ax=plt.subplots(figsize=(8.2,4.8),dpi=145)
    bg="#101827"; fig.patch.set_facecolor(bg); ax.set_facecolor(bg)
    width=15 if direction=="PUT" else 5
    ax.axvspan(-.5,width-.5,color="#8395b1",alpha=.14)
    for i in range(m):
        row=b[i]; o,c,h,l=(row[k] for k in ("open","close","high","low"))
        color="#36cba0" if c>=o else "#ff6879"
        ax.vlines(i,l,h,color=color,lw=1.25)
        if o==c: ax.hlines(c,i-.30,i+.30,color=color,lw=2)
        else: ax.add_patch(Rectangle((i-.30,min(o,c)),.60,abs(c-o),color=color))
    ax.axhline(entry,color="#5cbdff",lw=1.6,ls="--",label=f"Entry ref  ${entry:.2f}")
    ax.axhline(stop,color="#ffbd60",lw=1.6,ls="--",label=f"Risk stop ref  ${stop:.2f}")
    if direction=="CALL":
        ax.axhline(max(b[i]["high"] for i in range(5)),color="#a9aeca",lw=1,ls=":",label="First 5m high")
    ax.scatter(m-.5,entry,s=70,marker="v" if direction=="PUT" else "^",color="#5cbdff",zorder=5)
    ax.set_xlim(-.7,m+1.5)
    low=min(stop,entry,*(b[i]["low"] for i in range(m)))
    high=max(stop,entry,*(b[i]["high"] for i in range(m)))
    pad=max((high-low)*.12,entry*.001)
    ax.set_ylim(low-pad,high+pad)
    ticks=sorted(set(range(0,m, max(5, math.ceil(m/6))))|{m})
    ax.set_xticks([i-.5 for i in ticks],[(at(d,9,30)+timedelta(minutes=i)).strftime("%H:%M") for i in ticks])
    ax.tick_params(colors="#d7e3f5",labelsize=10)
    ax.grid(axis="y",alpha=.15,color="#a9b8cf")
    for spine in ax.spines.values(): spine.set_color("#41516c")
    ts=at(d,9,30)+timedelta(minutes=m)
    ax.set_title(f"{r['ticker']}  |  {direction}  |  {d}  {ts:%H:%M} ET",color="#f3f7ff",fontsize=15,fontweight="bold",loc="left",pad=12)
    ax.set_xlabel(f"1-minute completed candles  |  shaded: first {width}m  |  stop distance {risk:.2f}%",color="#d7e3f5",fontsize=10)
    leg=ax.legend(loc="best",facecolor=bg,edgecolor="#41516c",labelcolor="#f3f7ff",fontsize=10)
    fig.text(.5,.025,"Reference underlying prices only; stop not backtested. No future candles.",color="#a9b8cf",ha="center",fontsize=9)
    fig.tight_layout(rect=(0,.055,1,1))
    buf=io.BytesIO()
    try: fig.savefig(buf,format="png",facecolor=bg)
    finally: plt.close(fig)
    return buf.getvalue()

def message(r,s,d,b):
    direction,m,gap,rv,price=s
    ts=at(d,9,30)+timedelta(minutes=m)
    prefix=f"{'🔴' if direction=='PUT' else '🟢'} 财报观察｜{r['ticker']} {direction}\n"
    header=f"{ts:%H:%M} ET / 北京{ts.astimezone(CN):%H:%M}｜高开{gap:.2f}%｜市值约{r['cap']/1e8:.0f}亿美元\n"
    if direction=="PUT":
        rule="市值≥2000亿美元，高开≥8%，开盘超前20日最高价，首15分钟收阴。"
        instrument="工具：正股融券做空观察（需可借券）；若用期权为买PUT，未回测期权收益。"
        hold=45
        stats="45分钟19/21（90.5%）；30分钟18/21（85.7%）；收盘18/21（85.7%）。当天平仓观察，不留隔夜。"
    else:
        rule=f"市值≥1000亿美元，高开≥10%，首5分钟放量{rv:.1f}倍，首个分钟收盘突破首5分钟高点。"
        instrument="工具：正股买入做多观察；若用期权为买CALL，未回测期权收益。"
        hold=120
        stats="120分钟11/12（91.7%）；30分钟10/12（83.3%）；收盘8/12（66.7%）。"
    exit_ts=ts+timedelta(minutes=hold)
    duration=f"持有参考：信号后{hold}分钟｜{exit_ts:%H:%M} ET / 北京{exit_ts.astimezone(CN):%m-%d %H:%M}观察平仓（该批小样本内最高正股方向正确率）。\n历史：{stats}"
    entry,stop,risk=risk_levels(s,b)
    stop_basis="首15分钟最高价" if direction=="PUT" else "首5分钟最低价"
    return (prefix+header+rule+"\n"+instrument+"\n"+duration+f"\n入场参考：${entry:.2f}（信号K收盘）｜止损参考：${stop:.2f}（{stop_basis}，距离{risk:.2f}%）。\n止损仅为结构参考、未经回测；是正股点位，不是期权价格。SEC Item 2.02已披露业绩 {r['event']:%m-%d %H:%M} ET，需核对是否正式季度财报。\n"
            "历史为正股方向，不是期权盈亏；以券商实时行情核对，不追迟到或冲突信号；仅提醒，不下单。")

def webhook_request(url,msg,png=None):
    payload={"content":msg,"allowed_mentions":{"parse":[]}}
    if png is None:
        data=json.dumps(payload).encode()
        content_type="application/json"
    else:
        import uuid
        boundary="earnings-"+uuid.uuid4().hex
        payload["attachments"]=[{"id":0,"filename":"signal.png"}]
        data=(f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\nContent-Type: application/json\r\n\r\n".encode()
              +json.dumps(payload).encode()+f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"signal.png\"\r\nContent-Type: image/png\r\n\r\n".encode()
              +png+f"\r\n--{boundary}--\r\n".encode())
        content_type=f"multipart/form-data; boundary={boundary}"
    return Request(url,data=data,headers={"Content-Type":content_type,"User-Agent":UA},method="POST")

def send(msg,png=None):
    url=os.getenv("DISCORD_WEBHOOK")
    if not url:raise RuntimeError("Discord webhook not configured")
    req=webhook_request(url,msg,png)
    try:
        with urlopen(req,timeout=8) as resp:
            if not 200<=resp.status<300: raise RuntimeError("bad webhook response")
    except Exception:
        raise RuntimeError("Discord delivery failed; verify existing message before retry") from None
    print(msg,flush=True)

def wait_for(tm):
    while now()<tm: time.sleep(min(5,max(0.1,(tm-now()).total_seconds())))

def public_time(value):
    tm=datetime.fromisoformat(value.replace("Z","+00:00"))
    if tm.tzinfo is None:raise ValueError("missing timezone")
    return tm.astimezone(ET)

def validate_lowgap_snapshot(meta,d,expected_start):
    if meta["version"]!=1 or meta["date"]!=d.isoformat():raise ValueError("wrong low-gap snapshot date/version")
    start,cut,made=(public_time(meta[k]) for k in ("start","cutoff","prepared_at"))
    if start!=expected_start or not at(d,9,25)<=cut<=at(d,9,30) or not cut<=made<=at(d,9,34) or made>now()+timedelta(minutes=1):
        raise ValueError("low-gap snapshot stale/wrong window")
    universe,checked=meta["universe"],meta["checked"]
    if not isinstance(universe,int) or not isinstance(checked,int) or universe<50 or not .85*universe<=checked<=universe:
        raise ValueError("insufficient low-gap SEC coverage")
    out={};ciks=set()
    for row in meta["eligible"]:
        t=row["ticker"];cik=row["cik"];cap=row["cap"];updated=public_time(row["updated"])
        if not re.fullmatch("[A-Z]{1,5}",t) or t in out or not isinstance(cik,int) or cik<=0 or cik in ciks or not valid(cap) or cap<CAP_MIN:
            raise ValueError("invalid low-gap ticker certificate")
        if not made-timedelta(days=7)<=updated<=made+timedelta(minutes=1):
            raise ValueError("stale/future cap snapshot")
        out[t]=row;ciks.add(cik)
    if len(out)>checked:raise ValueError("eligible exceeds checked")
    return out

def validate_lowgap_close(meta,d,d0,expected_start,previous):
    if meta["version"]!=1 or meta["date"]!=d.isoformat() or meta["signal_date"]!=d0.isoformat():
        raise ValueError("wrong close certificate dates")
    start,cut,made=(public_time(meta[k]) for k in ("start","cutoff","prepared_at"))
    if start!=expected_start or not at(d,15,47)<=cut<at(d,15,55) or not cut<=made<=at(d,15,58) or made>now()+timedelta(minutes=1):
        raise ValueError("close certificate stale/wrong window")
    total,checked=meta["universe"],meta["checked"]
    if not isinstance(total,int) or not isinstance(checked,int) or total!=len(previous) or not .85*total<=checked<=total:
        raise ValueError("insufficient close SEC coverage")
    eligible=set()
    for row in meta["eligible"]:
        t=row["ticker"]
        if t not in previous or t in eligible or row["cik"]!=previous[t]["cik"]:
            raise ValueError("invalid close ticker certificate")
        eligible.add(t)
    if len(eligible)>checked:raise ValueError("eligible exceeds checked")
    return eligible

def existing_cache():
    # A caller may materialize the exact current public JSON before prepare.
    # If absent, the same public repo API supplies it without new permissions.
    try:return json.loads(Path("earnings_disclosures.json").read_text())
    except Exception:return fetch_cache()

def previous_lowgap_snapshot(d,days):
    try:
        previous=existing_cache()
        if previous["date"]==days[-1].isoformat():
            meta=previous.get("non_earnings")
        elif previous["date"]==d.isoformat():
            meta=previous.get("previous_non_earnings")
        else:meta=None
        if meta is not None:
            validate_lowgap_snapshot(meta,days[-1],at(days[-3],9,30))
            return meta
    except Exception:pass
    print("No certified previous-session low-gap snapshot; next-day entry will skip missing D0",flush=True)
    return None

def prepare():
    """Run on a computer with lawful SEC access; output public filing metadata only."""
    d=now().date();info=sessions(d)
    if info is None:
        print("Market closed; no cache");return
    days,prior_close=info
    previous=previous_lowgap_snapshot(d,days)
    stocks=universe()
    opening=at(d,9,30)
    cutoff=min(now(),opening)
    start=at(days[-2],9,30)
    candidates,checked,cert=scan_disclosures(stocks,prior_close,cutoff,start)
    made=now()
    meta={"version":1,"date":d.isoformat(),"start":start.isoformat(),"cutoff":cutoff.isoformat(),
          "prepared_at":made.isoformat(),"universe":len(stocks),"checked":cert["checked"],"eligible":cert["eligible"]}
    # Adding fields is backwards-compatible. Earnings delivery must not rely
    # on the optional low-gap certificate being complete or the prior cache.
    payload={"version":1,"date":d.isoformat(),"start":prior_close.isoformat(),"cutoff":cutoff.isoformat(),
             "prepared_at":made.isoformat(),"universe":len(stocks),"checked":checked,
             "candidates":[{**r,"event":r["event"].isoformat()} for r in candidates.values()],
             "non_earnings":meta,"previous_non_earnings":previous}
    try:validate_lowgap_snapshot(meta,d,start)
    except Exception as e:print(f"Low-gap snapshot unusable ({type(e).__name__}); earnings cache still valid for its original checks",flush=True)
    Path("earnings_disclosures.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n")
    print(f"Prepared {len(candidates)} actual public SEC earnings candidates for {d}, coverage {checked}/{len(stocks)}.")

def prepare_lowgap_close():
    """Fresh near-close public SEC certificate for prior-session candidates."""
    d=now().date();info=sessions(d)
    if info is None:print("Market closed; no close cache");return
    days,prior_close=info;d0=days[-1]
    import exchange_calendars as xc
    import pandas as pd
    cal=xc.get_calendar("XNYS",start=str(d-timedelta(days=10)),end=str(d+timedelta(days=2)))
    if prior_close!=at(d0,16,0) or cal.session_close(pd.Timestamp(d)).to_pydatetime().astimezone(ET)!=at(d,16,0):
        print("D0 or D1 shortened session; no close certificate");return
    if not at(d,15,47)<=now()<at(d,15,55):
        raise RuntimeError("Close SEC prep must start 15:47–15:54 ET")
    source=existing_cache()
    if source["date"]!=d.isoformat():raise RuntimeError("Missing same-session morning cache")
    start=at(days[-3],9,30)
    previous=validate_lowgap_snapshot(source["previous_non_earnings"],d0,start)
    # D0 cap is the screen; never demand that D1 price changes preserve cap.
    cutoff=now()
    if cutoff>=at(d,15,55):raise RuntimeError("Close cache cutoff elapsed")
    _,_,cert=scan_disclosures(list(previous.values()),prior_close,cutoff,start)
    payload={"version":1,"date":d.isoformat(),"signal_date":d0.isoformat(),"start":start.isoformat(),
             "cutoff":cutoff.isoformat(),"prepared_at":now().isoformat(),"universe":len(previous),
             "checked":cert["checked"],"eligible":[{"ticker":r["ticker"],"cik":r["cik"]} for r in cert["eligible"]]}
    validate_lowgap_close(payload,d,d0,start,previous)
    Path("lowgap_disclosures_close.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n")
    print(f"Prepared low-gap SEC close certificate: D0 {d0}; D1 {d}; eligible {len(payload['eligible'])}/{len(previous)}, cutoff {cutoff:%H:%M:%S} ET",flush=True)

def fetch_public_json(filename):
    if filename not in ("earnings_disclosures.json","lowgap_disclosures_close.json"):
        raise ValueError("unsupported public metadata file")
    url=f"https://api.github.com/repos/wz924451-lgtm/spx-qqq-calendar/contents/{filename}?ref=main"
    headers={"User-Agent":"earnings-watch","Accept":"application/vnd.github+json","Cache-Control":"no-cache"}
    token=os.getenv("GITHUB_TOKEN")
    if token:headers["Authorization"]="Bearer "+token
    try:
        with urlopen(Request(url,headers=headers),timeout=6) as r:
            meta=json.load(r)
        return json.loads(base64.b64decode(meta["content"]))
    except Exception:raise RuntimeError(f"Public {filename} unavailable") from None

def fetch_cache():
    return fetch_public_json("earnings_disclosures.json")

def validate_cache(payload,d,prior_close,earliest):
    if payload["version"]!=1 or payload["date"]!=d.isoformat():raise ValueError("wrong date")
    start=datetime.fromisoformat(payload["start"])
    cut=datetime.fromisoformat(payload["cutoff"])
    made=datetime.fromisoformat(payload["prepared_at"])
    if start!=prior_close or not earliest<=cut<=at(d,9,30) or made<cut or made>now()+timedelta(minutes=1):
        raise ValueError("wrong disclosure window/freshness")
    if payload["universe"]<50 or payload["checked"]<payload["universe"]*.85:
        raise ValueError("inadequate SEC coverage")
    out={}
    for r in payload["candidates"]:
        tm=datetime.fromisoformat(r["event"])
        if not start<=tm<cut or not re.fullmatch("[A-Z]{1,5}",r["ticker"]) or r["cap"]<CAP_MIN:
            raise ValueError("invalid cached event")
        out[r["ticker"]]={**r,"event":tm}
    print(f"SEC public metadata cache {cut:%m-%d %H:%M} ET, coverage {payload['checked']}/{payload['universe']}",flush=True)
    return out

def cached_candidates(d,prior_close):
    # A direct SEC request from GitHub returned 403. Use only a fresh public cache
    # prepared independently on an authorized SEC-accessible computer.
    wait_for(at(d,9,30))
    while now()<at(d,9,34):
        try:
            return validate_cache(fetch_cache(),d,prior_close,at(d,9,25))
        except Exception:
            time.sleep(8)
    raise RuntimeError("Fresh same-session public SEC metadata unavailable; skip signals")

def live():
    d=now().date()
    info=sessions(d)
    if info is None:print("Market closed");return
    days,prior_close=info
    opening=at(d,9,30)
    deadline=at(d,10,32)
    if now()>=opening+timedelta(minutes=5):
        raise RuntimeError("Workflow started too late for earnings monitoring")
    candidates=cached_candidates(d,prior_close)
    print(f"Earnings candidates: {','.join(sorted(candidates)) or 'none'}",flush=True)
    if not candidates:return
    def setup(t):
        try:return t,history(t,days)
        except Exception as e:
            print(f"{t}: historical validation failed: {type(e).__name__}",flush=True)
            return t,None
    with ThreadPoolExecutor(max_workers=5) as pool:
        prepared={t:x for t,x in pool.map(setup,candidates) if x is not None}
    if not prepared:raise RuntimeError("Earnings symbols but no usable history")
    active=dict(prepared);sent=set();missed=set();had_prices=set();coverage_errors=set()
    prechecked=set();pre_sent=set();pre_missed=set()
    while now()<deadline and active:
        wait_for(opening+timedelta(minutes=1,seconds=5))
        def fetch(t):
            fetched_at=now()
            try:
                bt=chart(t,"1m","5d")
                completed=math.floor((fetched_at-opening-timedelta(seconds=5)).total_seconds()/60)
                return t,{int((tm-opening).total_seconds()//60):bar for tm,bar in bt.items() if tm.date()==d and 0<=(tm-opening).total_seconds()<3600},completed
            except Exception:return t,None,0
        with ThreadPoolExecutor(max_workers=5) as pool:
            view=list(pool.map(fetch,list(active)))
        for t,b,completed in view:
            if not b or 0 not in b or completed<1:continue
            had_prices.add(t)
            prev,hi,avg=active[t]
            gap=(b[0]["open"]/prev-1)*100
            cap=candidates[t]['cap']
            if t not in prechecked:
                prechecked.add(t)
                sides=opening_watch(b,prev,hi,avg,completed,cap)
                if sides:
                    # Before completion of the first five-minute bar; never
                    # send a late opening watch after formal-entry monitoring begins.
                    if now()<opening+timedelta(minutes=5):
                        try:
                            send(opening_message(candidates[t],sides,d,b[0]["open"],prev,hi))
                            pre_sent.add(t)
                        except Exception:
                            pre_missed.add(t)
                            print(f"{t}: opening watch delivery failed; continuing formal signal monitoring",flush=True)
                    else:
                        pre_missed.add(t)
                        print(f"{t}: opening watch too late; continuing formal signal monitoring",flush=True)
            if gap<8-1e-9 or (cap<PUT_CAP_MIN and gap<10-1e-9):
                active.pop(t);continue
            if gap>=10-1e-9 and not valid(avg):
                coverage_errors.add(t)
                print(f"{t}: missing 20-session first-five-minute volume; CALL unavailable",flush=True)
            for s in signal(b,prev,hi,avg,completed,cap):
                key=(t,s[0])
                if key in sent or key in missed:continue
                tm=opening+timedelta(minutes=s[1])
                if now()-tm>MAX_DELAY:
                    missed.add(key);print(f"{t} {s[0]} stale; not sent",flush=True);continue
                msg=message(candidates[t],s,d,b)
                try:
                    png=chart_png(candidates[t],s,d,b)
                except Exception as e:
                    png=None
                    coverage_errors.add(t)
                    msg+="\n图表生成失败，请看文字点位。"
                    print(f"{t}: chart failed: {type(e).__name__}",flush=True)
                if now()-tm>MAX_DELAY:
                    missed.add(key);print(f"{t} {s[0]} stale after chart; not sent",flush=True);continue
                send(msg,png);sent.add(key)
            put_done=cap<PUT_CAP_MIN or (completed>=15 and all(i in b for i in range(15)))
            call_done=(gap<10-1e-9 or not valid(avg) or (t,"CALL") in sent or (t,"CALL") in missed
                       or (completed>=60 and all(i in b for i in range(60))))
            if put_done and call_done:active.pop(t,None)
        if active:time.sleep(12)
    print(f"Coverage: {len(had_prices)}/{len(prepared)} prepared, {len(pre_sent)} opening watches sent, {len(pre_missed)} opening watches missed, {len(sent)} formal signals sent, {len(missed)} stale skipped",flush=True)
    if len(had_prices)<len(prepared) or missed or pre_missed or len(prepared)<len(candidates) or active or coverage_errors:
        raise RuntimeError("Incomplete or late earnings coverage; inspect log")

def self_test_opening_flow():
    """No network: verify order, deduplication, and late-watch behavior."""
    from unittest.mock import patch
    import sys
    d=date(2026,12,28)
    opening=at(d,9,30)
    b={i:{"open":110,"close":110.5,"high":111,"low":110,"volume":2000} for i in range(15)}
    b[5]={"open":110.5,"close":111.2,"high":111.4,"low":110.5,"volume":2000}
    b[14]={"open":110,"close":109,"high":110,"low":109,"volume":2000}
    bars={opening+timedelta(minutes=i):v for i,v in b.items()}
    row={"ticker":"TEST","cap":PUT_CAP_MIN,"event":opening-timedelta(hours=1)}
    for late in (False,True):
        current=[opening-timedelta(minutes=1)]
        delivered=[]
        def wait(tm):
            current[0]=max(current[0],tm)
        def candidates(*args):
            if late:wait(opening+timedelta(minutes=5,seconds=5))
            return {"TEST":row}
        def sleep(seconds):current[0]+=timedelta(seconds=seconds)
        def fake_send(msg,png=None):delivered.append((current[0],msg,png))
        with patch.multiple(sys.modules[__name__],now=lambda:current[0],sessions=lambda d:([],opening-timedelta(days=1)),
                            cached_candidates=candidates,history=lambda *args:(100,109,1000),chart=lambda *args:bars,
                            wait_for=wait,send=fake_send,chart_png=lambda *args:b"test"),patch.object(time,"sleep",sleep):
            if late:
                try:
                    live()
                except RuntimeError as e:
                    assert "Incomplete or late" in str(e)
                else:
                    raise AssertionError("late opening-watch failure must be logged")
            else:
                live()
        if late:
            assert len(delivered)==2 and all("财报观察" in msg for _,msg,_ in delivered)
        else:
            assert len(delivered)==3
            assert "开盘候选" in delivered[0][1] and delivered[0][2] is None
            assert delivered[0][0]<opening+timedelta(minutes=5)
            assert "CALL" in delivered[1][1] and "财报观察" in delivered[1][1] and delivered[1][2]==b"test"
            assert "PUT" in delivered[2][1] and "财报观察" in delivered[2][1] and delivered[2][2]==b"test"

def self_test_lowgap_certificates():
    from unittest.mock import patch
    import sys
    d=date(2026,12,28); d0=date(2026,12,24); start=at(date(2026,12,22),9,30)
    cutoff=at(d,15,48)
    j={"recent":{"form":["8-K","10-Q"],"items":["8.01",""],
                 "acceptanceDateTime":["2026-12-28T17:30:00Z","2026-12-01T17:00:00Z"]},"files":[]}
    assert no_known_financial_filing(j,start,cutoff) is True
    j["recent"]["items"][0]="2.02,9.01"
    assert no_known_financial_filing(j,start,cutoff) is False
    j["recent"]["acceptanceDateTime"][0]="2026-12-28T21:30:00Z" # later than cutoff
    assert no_known_financial_filing(j,start,cutoff) is True
    j["recent"]["acceptanceDateTime"][0]=""
    assert no_known_financial_filing(j,start,cutoff) is None
    j["recent"]["acceptanceDateTime"][0]="2026-12-28T17:30:00Z"
    j["recent"]["form"][0]="10-K"
    assert no_known_financial_filing(j,start,cutoff) is False
    j["recent"]["form"]=["8-K"]
    assert no_known_financial_filing(j,start,cutoff) is None
    row={"ticker":"TEST","cik":1,"cap":CAP_MIN,"updated":at(d0,8,30).isoformat()}
    meta={"version":1,"date":d0.isoformat(),"start":start.isoformat(),"cutoff":at(d0,9,26).isoformat(),
          "prepared_at":at(d0,9,28).isoformat(),"universe":100,"checked":95,"eligible":[row]}
    close={"version":1,"date":d.isoformat(),"signal_date":d0.isoformat(),"start":start.isoformat(),
           "cutoff":cutoff.isoformat(),"prepared_at":at(d,15,50).isoformat(),"universe":1,"checked":1,"eligible":[{"ticker":"TEST","cik":1}]}
    with patch.object(sys.modules[__name__],"now",lambda:at(d,15,55)):
        previous=validate_lowgap_snapshot(meta,d0,start)
        assert list(previous)==["TEST"]
        assert validate_lowgap_close(close,d,d0,start,previous)=={"TEST"}
        for function in (lambda:validate_lowgap_snapshot({**meta,"checked":80},d0,start),
                         lambda:validate_lowgap_snapshot({**meta,"date":"2026-12-23"},d0,start),
                         lambda:validate_lowgap_close({**close,"cutoff":at(d,9,30).isoformat()},d,d0,start,previous),
                         lambda:validate_lowgap_close({**close,"eligible":[{"ticker":"OTHER","cik":2}]},d,d0,start,previous)):
            try:function()
            except ValueError:pass
            else:raise AssertionError("unusable low-gap certificate accepted")
    print("Low-gap public SEC cache certificates self-tested (no network/Discord).")

def self_test():
    self_test_lowgap_certificates()
    d=date(2026,12,28); opening=at(d,9,30)
    def bar(o,c,h=None,v=2000):return {"open":o,"close":c,"high":max(o,c) if h is None else h,"low":min(o,c),"volume":v}
    b={i:bar(110,110.5,111) for i in range(15)}
    b[5]=bar(110.5,111.2,111.4); b[14]=bar(110,109,110)
    assert opening_watch(b,100,109,1000,0,PUT_CAP_MIN)==[]
    assert opening_watch({},100,109,1000,1,PUT_CAP_MIN)==[]
    assert opening_watch(b,100,109,1000,1,PUT_CAP_MIN)==["PUT","CALL"]
    assert opening_watch(b,100,110,1000,1,PUT_CAP_MIN)==["CALL"]
    assert opening_watch(b,100,109,1000,1,PUT_CAP_MIN-1)==["CALL"]
    assert opening_watch(b,100,109,None,1,PUT_CAP_MIN)==["PUT"]
    assert opening_watch(b,100,109,1000,1,CAP_MIN-1)==[]
    assert opening_watch(b,105,109,1000,1,PUT_CAP_MIN)==[]
    assert opening_watch({0:bar(108,108)},100,107,1000,1,PUT_CAP_MIN)==["PUT"]
    candidate=opening_message({"ticker":"TEST","cap":PUT_CAP_MIN},["PUT","CALL"],d,110,100,109)
    assert all(x in candidate for x in ("财报开盘候选","不提前下单","09:45 ET","09:36 ET","PUT候选","CALL候选","正式确认后"))
    assert signal(b,100,109,1000,5,PUT_CAP_MIN)==[]
    assert [x[:2] for x in signal(b,100,109,1000,6,PUT_CAP_MIN)]==[("CALL",6)]
    assert [x[:2] for x in signal(b,100,109,1000,15,PUT_CAP_MIN)]==[("PUT",15),("CALL",6)]
    assert [x[:2] for x in signal(b,100,109,1000,15,PUT_CAP_MIN-1)]==[("CALL",6)]
    assert [x[:2] for x in signal(b,100,109,1000,15,CAP_MIN)]==[("CALL",6)]
    assert signal(b,100,109,1000,15,CAP_MIN-1)==[]
    assert signal(b,100,120,1001,15,PUT_CAP_MIN)==[]
    assert [x[0] for x in signal(b,100,109,None,15,PUT_CAP_MIN)]==["PUT"]
    assert signal(b,100,109,None,15,PUT_CAP_MIN-1)==[]
    missing={i:v for i,v in b.items() if i!=5}
    assert signal(missing,100,109,1000,15,PUT_CAP_MIN)==[]
    assert not signal(b,105,110,1000,15,PUT_CAP_MIN)
    j={"form":["8-K","8-K","8-K"],"items":["2.02","2.02","8.01"],"acceptanceDateTime":["2026-12-24T18:01:00Z","2026-12-28T14:31:00Z","2026-12-28T12:00:00Z"]}
    assert event_in_window(j,at(date(2026,12,24),13,0),opening)==at(date(2026,12,24),13,1)
    msg=message({"ticker":"TEST","cap":PUT_CAP_MIN,"event":opening},signal(b,100,109,1000,15,PUT_CAP_MIN)[0],d,b)
    assert all(x in msg for x in ("19/21","90.5%","22:45","10:30 ET","北京12-28 23:30","45分钟","正股融券做空","买PUT","不留隔夜","未回测期权收益"))
    call_msg=message({"ticker":"TEST","cap":CAP_MIN,"event":opening},signal(b,100,109,1000,15,CAP_MIN)[0],d,b)
    assert all(x in call_msg for x in ("11/12","91.7%","10/12","120分钟","11:36 ET","北京12-29 00:36","正股买入做多","买CALL","1000亿美元","未回测期权收益"))
    from email.parser import BytesParser
    from email.policy import default
    for sig in signal(b,100,109,1000,15,PUT_CAP_MIN):
        dr,m,_,_,price=sig
        rr={"ticker":"TEST","cap":PUT_CAP_MIN,"event":opening}
        entry,stop,risk=risk_levels(sig,b)
        assert entry==price and risk>0
        assert stop==(111.4 if dr=="PUT" else 110)
        png=chart_png(rr,sig,d,b)
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and len(png)>1000
        msg=message(rr,sig,d,b)
        assert f"${entry:.2f}" in msg and f"${stop:.2f}" in msg
        req=webhook_request("https://example.invalid/webhook",msg,png)
        parsed=BytesParser(policy=default).parsebytes(("Content-Type: "+req.get_header("Content-type")+"\r\n\r\n").encode()+req.data)
        parts=list(parsed.iter_parts())
        assert len(parts)==2 and json.loads(parts[0].get_payload(decode=True))["content"]==msg
        assert parts[1].get_payload(decode=True)==png
    self_test_opening_flow()
    print("Self-test passed: opening candidates, thresholds, completed bars, first breakout, missing data, events, levels, PNG and multipart payload.")

def smoke():
    stocks=universe()
    payload=fetch_cache()
    d=date.fromisoformat(payload["date"])
    days,prior_close=sessions(d)
    validate_cache(payload,d,prior_close,at(d,9,25))
    prev,hi,avg=history("AAPL",days)
    assert valid(prev) and valid(hi) and valid(avg)
    assert chart("AAPL","1m","5d")
    print(f"Smoke passed: SEC cache/AAPL, {len(stocks)} cap universe, Yahoo daily & 5m/1m, 20-session average={avg:.0f}; no Discord.")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--mode",choices=["self-test","smoke","notify","prepare","prepare-lowgap-close"],default="self-test")
    mode=p.parse_args().mode
    {"self-test":self_test,"smoke":smoke,"notify":live,"prepare":prepare,"prepare-lowgap-close":prepare_lowgap_close}[mode]()
