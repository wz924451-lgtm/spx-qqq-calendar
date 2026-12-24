"""11 completed month-end sessions of the SPX cash index, no ETF proxy."""
from datetime import date
import io
from urllib.request import urlopen
import pandas as pd
import numpy as np

SOURCE='https://huggingface.co/datasets/thillsss/SPX-MES-VIX-data/resolve/main/SPX_full_1min_CT.txt'
CLOSE='https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500'

def sessions(cal,today):
    periods=pd.period_range(end=pd.Period(today,'M')-1,periods=11,freq='M')
    df=cal.sort_values('date')
    table=df.groupby(pd.to_datetime(df.date).dt.to_period('M')).tail(1)
    table=table.set_index(pd.to_datetime(table.date).dt.to_period('M'))
    return table.loc[periods].iloc[::-1]

def series(cal,today,minute_source=SOURCE,close_source=CLOSE):
    table=sessions(cal,today)
    select={str(d).encode() for d in table.date}
    stream=urlopen(minute_source,timeout=95) if minute_source==SOURCE else open(minute_source,'rb')
    with stream as f:
        head=f.readline()
        if not head.startswith(b'datetime,open,high,low,close'): raise ValueError('unexpected data header')
        raw=head+b''.join(row for row in f if row[:10] in select)
    x=pd.read_csv(io.BytesIO(raw),parse_dates=['datetime'],index_col=0)
    if len(x): x.index=x.index.tz_localize('America/Chicago').tz_convert('America/New_York')
    try:
        if close_source==CLOSE:
            with urlopen(CLOSE,timeout=15) as f: close_source=io.BytesIO(f.read())
        official=pd.read_csv(close_source,index_col=0,na_values=['.'])['SP500']
    except Exception: official={}
    out=[]
    for _,r in table.iterrows():
        grid=pd.date_range(r.open,r.close,freq='min',inclusive='left')
        z=x.loc[x.index.isin(grid)]
        path=None
        end=official.get(str(r.date),np.nan)
        if len(z)==len(grid) and z.index.is_unique and np.isfinite(end):
            z=z.reindex(grid)
            a=np.r_[z.open.iloc[0],z.close.to_numpy()[:-1],float(end)]
            if np.isfinite(a).all() and (a>0).all(): path=a
        out.append((r.date,r.close,path))
    return out

def draw(rows,today,symbol="SPX"):
    mu=symbol=="MU"
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    font=next((f.name for f in font_manager.fontManager.ttflist if f.name.startswith('Noto Sans CJK')),None)
    zh=font is not None
    if zh: plt.rcParams['font.family']=[font,'DejaVu Sans']
    ink='#112d4e'; muted='#49637c'; gold='#a66406'
    fig,axes=plt.subplots(11,2,figsize=(11,20),gridspec_kw={'width_ratios':[1.44,1]},facecolor='#f2f6fb')
    fig.subplots_adjust(left=.077,right=.971,top=.926,bottom=.045,wspace=.18,hspace=.69)
    fig.text(.034,.969,symbol+'   /   '+('月末最后交易日' if zh else 'Month-end sessions')+f'     {rows[-1][0]:%Y.%m} – {rows[0][0]:%Y.%m}',fontsize=20,weight='bold',color=ink)
    fig.text(.035,.947,'全天走势   ·   相对开盘涨跌幅' if zh else 'Full session   /   % from open',fontsize=13,color=muted)
    heading='最后 30 分钟   ·   点数变化' if zh else 'Last 30 min   /   points'
    if mu: heading='尾盘走势 %   ·   标题为美元涨跌' if zh else 'Last 30 min (%) / changes in USD'
    fig.text(.643,.947,heading,fontsize=13,color=muted)
    for (d,close,p),(left,right) in zip(rows,axes):
        quarter=d.month%3==0
        title=str(d)+(('   季末' if zh else '   Q-end') if quarter else '')
        left.set_title(title,loc='left',weight='bold',fontsize=12,color=gold if quarter else ink)
        if p is None:
            for ax in (left,right): ax.axis('off')
            left.text(.05,.4,'数据不全' if zh else 'Incomplete data')
            continue
        if mu:
            full=np.asarray(p['pct'])
            tail=100*((100+full[-7:])/(100+full[-7])-1)
        else:
            full=(p/p[0]-1)*100
            tail=p[-31:]-p[-31]
        step=5 if mu else 1
        for ax,a in [(left,full),(right,tail)]:
            n=(len(a)-1)*step
            c='#007e70' if a[-1]>=0 else '#c6394c'
            ax.axhline(0,color='#96a9bc',lw=.9)
            ax.axvspan(n-(30 if ax==left else 10),n,color='#fff0ce')
            ax.plot(np.arange(len(a))*step,a,color=c,lw=1.3 if ax==left else 1.8)
            ax.scatter(n,a[-1],s=17,color=c,clip_on=False,zorder=4)
            ax.set_xlim(0,n)
            ax.margins(y=.12)
            ax.spines[:].set_visible(False)
            ax.tick_params(length=0,labelsize=9,colors=muted)
            ax.yaxis.set_major_locator(plt.MaxNLocator(3))
            ticks=[0,n//2,n] if ax==left else [0,8 if mu else 10,20,25,30]
            ax.set_xticks(ticks,[(close-pd.Timedelta(minutes=n-t)).strftime('%H:%M') for t in ticks])
        left.set_title(f'{full[-1]:+.2f}%',loc='right',fontsize=12,color='#007e70' if full[-1]>=0 else '#c6394c')
        for i,loc in [(30,'left'),(10,'center'),(5,'right')]:
            delta=p['usd'][(30,10,5).index(i)] if mu else p[-1]-p[-i-1]
            label=('末' if zh else '')+str(i)+('分' if zh else 'm')
            right.set_title(f'{label}  {delta:+.2f}',loc=loc,fontsize=10,color='#007e70' if delta>=0 else '#c6394c')
        if mu:
            right.axvline(8,ls='--',color='#803abe',lw=1.5)
            marker=right.get_xticklabels()[1]
            marker.set_color('#803abe')
            marker.set_weight('bold')
        blue='#2855c9'
        right.axvline(25,ls='--',color=blue,lw=1.4)
        right.scatter(25,tail[25//step],s=22,color=blue,zorder=5)
        for tick,color in zip(right.get_xticklabels()[2:4],(gold,blue)):
            tick.set_color(color)
            tick.set_weight('bold')
        right.axvline(20,ls='--',color=gold,lw=1)
        right.scatter(20,tail[20//step],s=15,color=gold,zorder=5)
    foot='美东时间  ·  每分钟取值，终点为指数日收盘  ·  各行独立刻度  ·  金线为收盘前 10 分钟，蓝线为收盘前 5 分钟' if zh else 'ET  /  1 minute  /  final point = daily close  /  independent scales  /  gold = last 10 min, blue = last 5 min'
    if mu:
        foot='美东 5 分钟采样  ·  紫线仅标模拟入场时间  ·  金线末 10 分钟，蓝线末 5 分钟' if zh else 'ET / 5 min / purple: entry time only / gold: 10 min, blue: 5 min'
        if any(str(d)=='2026-02-27' for d,_,_ in rows):
            foot+=('  ·  2月末 15:30 取 15:28 分钟线收盘' if zh else ' / Feb 2026: 15:28 bar at 15:30')
    fig.text(.034,.015,foot,color=muted,fontsize=10 if mu else 11)
    buf=io.BytesIO()
    fig.savefig(buf,dpi=160)
    plt.close(fig)
    return buf.getvalue()

def render(cal,today):
    rows=series(cal,today)
    missing=[str(d) for d,_,p in rows if p is None]
    if len(missing)==len(rows): raise ValueError('no complete SPX data')
    return draw(rows,today),missing

def test(cal):
    rows=sessions(cal,date(2026,12,31))
    assert len(rows)==11 and rows.date.iloc[0]==date(2026,11,30)
    assert rows.date.iloc[-1]==date(2026,1,30)
    assert rows.date.iloc[1]==date(2026,10,30)

