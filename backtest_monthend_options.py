"""SPXW month-end long straddle/strangle, no orders.
Input CSV: quote_time,spot_time,spot,expiry,root,strike,right,bid,ask,settlement
Timezone-aware timestamps; settlement is official SPX PM closing value.
One row per observed quote. Use snapshots at or immediately before entry.
"""
import argparse, os
from pathlib import Path
import numpy as np
import pandas as pd
import exchange_calendars as xc

def monthends(asof):
    end=pd.Timestamp(asof).normalize().replace(day=1)-pd.Timedelta(days=1)
    start=(end.to_period("M")-23).start_time
    cal=xc.get_calendar("XNYS",start=str(start.date()),end=str(end.date()))
    sessions=cal.schedule.loc[str(start.date()):str(end.date())].copy()
    sessions["date"]=sessions.index.tz_localize(None)
    last=sessions.groupby(sessions.date.dt.to_period("M")).tail(1)
    return [(r.date.date(),pd.Timestamp(r.close).tz_convert("America/New_York")-pd.Timedelta(minutes=10)) for r in last.itertuples()]

def evaluate(quotes,d,t,wing,cap=6.,fee=0.):
    r=dict(date=str(d),entry_time=t.isoformat(),wing_points=wing,status="missing_quotes")
    if quotes.empty:return r
    q=quotes[(quotes.expiry==str(d))&(quotes.root=="SPXW")].copy()
    q=q[(q.quote_time<=t)&(q.quote_time>=t-pd.Timedelta(seconds=60))&(q.spot_time<=t)&(q.spot_time>=t-pd.Timedelta(seconds=60))]
    if q.empty:return r
    # Latest observable reference spot, independent of subsequent settlement.
    spot=float(q.sort_values("spot_time").iloc[-1].spot)
    if not np.isfinite(spot) or spot<=0:return dict(r,status="invalid_spot")
    q=q.sort_values("quote_time").drop_duplicates(["strike","right"],keep="last")
    strikes=set(q.loc[q.right=="C","strike"])&set(q.loc[q.right=="P","strike"])
    if not strikes:return r
    atm=min(strikes,key=lambda k:(abs(k-spot),k))
    ks=[atm+wing,atm-wing]
    legs=[q[(q.strike==k)&(q.right==side)] for k,side in zip(ks,("C","P"))]
    if any(x.empty for x in legs):return dict(r,spot=spot,atm=atm,status="missing_exact_strike")
    c,p=[x.iloc[0] for x in legs]
    if any(not np.isfinite(x.bid) or not np.isfinite(x.ask) or x.bid<0 or x.ask<=0 or x.ask<x.bid for x in (c,p)):
        return dict(r,status="invalid_quote")
    if abs((c.quote_time-p.quote_time).total_seconds())>30:return dict(r,status="asynchronous_quotes")
    ask=float(c.ask+p.ask); mid=float((c.bid+c.ask+p.bid+p.ask)/2)
    r.update(spot=spot,atm=atm,call_strike=ks[0],put_strike=ks[1],ask_points=ask,mid_points=mid)
    if ask>cap:return dict(r,status="over_budget")
    settlement=q.settlement.dropna().unique()
    if len(settlement)!=1 or not np.isfinite(settlement[0]) or settlement[0]<=0:return dict(r,status="missing_or_conflicting_settlement")
    st=float(settlement[0]); payout=max(st-ks[0],0)+max(ks[1]-st,0)
    return dict(r,status="simulated_entry",settlement=st,payout_points=payout,pnl_usd=(payout-ask)*100-fee,mid_pnl_usd=(payout-mid)*100-fee,return_pct=100*((payout-ask)*100-fee)/(ask*100))

def selftest():
    t=pd.Timestamp("2026-11-30 15:50",tz="America/New_York")
    q=pd.DataFrame([dict(quote_time=t,spot_time=t,spot=6000,expiry="2026-11-30",root="SPXW",strike=k,right=s,bid=1,ask=2,settlement=6010) for k in (5995,6000,6005) for s in ("C","P")])
    assert evaluate(q,t.date(),t,0)["pnl_usd"]==600
    assert evaluate(q,t.date(),t,5)["pnl_usd"]==100
    assert evaluate(q,t.date(),t,0,cap=3)["status"]=="over_budget"
    assert evaluate(q.assign(quote_time=t+pd.Timedelta(seconds=1)),t.date(),t,0)["status"]=="missing_quotes"
    assert len(monthends("2026-12-13"))==24
    print("Self-test passed")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--quotes");p.add_argument("--asof",default=pd.Timestamp.now(tz="America/New_York").date().isoformat())
    p.add_argument("--out",default="monthend_results");p.add_argument("--fee",type=float,default=0.)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();selftest()
    if a.self_test:return
    q=pd.DataFrame()
    if a.quotes:
        q=pd.read_csv(a.quotes,dtype={"expiry":str,"root":str,"right":str})
        for col in ("quote_time","spot_time"):
            if any(pd.Timestamp(x).tzinfo is None for x in q[col]):raise ValueError("Timezone required")
            q[col]=pd.to_datetime(q[col],utc=True,format="mixed")
        for col in ("spot","strike","bid","ask","settlement"):q[col]=pd.to_numeric(q[col],errors="coerce")
    rows=[evaluate(q,d,t,w,fee=a.fee) for d,t in monthends(a.asof) for w in (0,5,10)]
    df=pd.DataFrame(rows);out=Path(a.out);out.mkdir(exist_ok=True)
    df.to_csv(out/"monthly_trades.csv",index=False)
    summary=[]
    for w,g in df.groupby("wing_points"):
        filled=g[g.status=="simulated_entry"]
        pnl=filled.get("pnl_usd",pd.Series(dtype=float))
        summary.append(dict(wing_points=w,months=len(g),trades=len(filled),over_budget=(g.status=="over_budget").sum(),missing_or_invalid=(~g.status.isin(["simulated_entry","over_budget"])).sum(),win_rate_pct=100*(pnl>0).mean() if len(pnl) else np.nan,total_pnl_usd=pnl.sum() if len(pnl) else np.nan,average_pnl_usd=pnl.mean() if len(pnl) else np.nan))
    s=pd.DataFrame(summary);s.to_csv(out/"summary.csv",index=False);print(s.to_string(index=False))
    print("Ask fills are conservative simulations, not actual trades. Fee per combo optional. Missing data is not a loss or zero return.")
    if not a.quotes:print("DATA_REQUIRED: no historical SPXW quotes/settlement supplied; only calendar coverage generated")
if __name__=="__main__":main()
