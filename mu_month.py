"""MU: persist only rounded intraday returns and three closing changes."""
import json
from pathlib import Path
from urllib.request import urlopen,Request
import numpy as np
import pandas as pd
from spx_month_chart import sessions,draw

BASE=Path(__file__).with_name('mu_month_returns.json')
CACHE=Path('.mu-cache/months.json')

def summarize(bars,daily,r):
    # Start-labelled bars. Last trade within each bucket, never a later price.
    grid=pd.date_range(r.open,r.close,inclusive='left',freq='5min')
    z=bars.loc[(bars.index>=r.open)&(bars.index<r.close),'close']
    if z.empty: return None
    prices=z.sort_index().resample('5min').last().reindex(grid).to_numpy(copy=True)
    ref=daily.loc[daily.index.date==r.date]
    if len(ref)!=1: return None
    op,end=ref.iloc[0][['open','close']].round(2)
    prices[-1]=end
    if not (np.isfinite(prices).all() and (prices>0).all() and op>0): return None
    return dict(pct=[0.0]+np.round(100*(prices/op-1),2).tolist(),
                usd=[round(float(end-prices[-1-n//5]),2) for n in (30,10,5)])

def download(host,interval,span):
    url=f'https://{host}.finance.yahoo.com/v8/finance/chart/MU?interval={interval}&range={span}'
    with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=14) as response:
        r=json.load(response)['chart']['result'][0]
    if r['meta']['symbol']!='MU': raise ValueError('unexpected symbol')
    idx=pd.to_datetime(r['timestamp'],unit='s',utc=True).tz_convert('America/New_York')
    return pd.DataFrame(r['indicators']['quote'][0],index=idx)

def read(path):
    if not path.exists(): return {}
    return json.loads(path.read_text())

def refresh(cal,today):
    table=sessions(cal,today)
    cache=read(CACHE)
    existing={**cache,**read(BASE)}
    if str(table.iloc[0].date) in existing: return
    for host in ('query1','query2'):
        try:
            bars=download(host,'5m','1mo')
            daily=download(host,'1d','3mo')
            for r in table.itertuples():
                if str(r.date) in existing: continue
                data=summarize(bars,daily,r)
                if data: cache[str(r.date)]=data
            if cache:
                CACHE.parent.mkdir(exist_ok=True)
                CACHE.write_text(json.dumps(cache,allow_nan=False))
            if str(table.iloc[0].date) in cache: return
        except Exception as exc: print('MU month update:',type(exc).__name__)

def render(cal,today):
    values={**read(CACHE),**read(BASE)}
    rows=[]
    for r in sessions(cal,today).itertuples():
        entry=values.get(str(r.date))
        if entry and len(entry['pct'])!=1+(r.close-r.open)//pd.Timedelta(minutes=5): entry=None
        rows.append((r.date,r.close,entry))
    missing=[str(d) for d,_,v in rows if v is None]
    if len(missing)==len(rows): raise ValueError('No complete MU sessions')
    return draw(rows,today,symbol='MU'),missing
