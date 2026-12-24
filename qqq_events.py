"""Five-star alerts only. Published data are rounded returns, never raw quotes."""
import io, json, math, uuid
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen
import pandas as pd
import macro_events as macro

NY='America/New_York'
CACHE=Path('.qqq-cache/returns.json')
SEED=Path(__file__).with_name('qqq_returns.json')
PCE='2026-01-22 2026-02-20 2026-03-13 2026-04-09 2026-04-30 2026-05-28 2026-06-25 2026-07-30 2026-08-26 2026-09-30 2026-10-29 2026-11-25 2026-12-23 2027-01-28 2027-02-25 2027-03-31 2027-04-29 2027-05-27 2027-06-25 2027-07-29 2027-08-25 2027-09-30 2027-10-28 2027-11-24 2027-12-22'
# https://apps.bea.gov/API/signup/release_dates.json : Personal Income and Outlays
DATES={k:macro.DATES[k] for k in ('CPI','NFP','FOMC')}
DATES['PCE']={date.fromisoformat(s) for s in PCE.split()}
NAMES={'CPI':'CPI 与核心 CPI','PCE':'PCE 与核心 PCE','NFP':'非农、失业率与平均时薪','FOMC':'FOMC 利率决议与发布会'}

def prices(frame,step,today):
    out={}
    events=set.union(*DATES.values())
    for d,x in frame.sort_index().groupby(frame.sort_index().index.date):
        if d not in events or d>=today: continue
        grid=pd.date_range(str(d)+' 09:30',periods=390//step,freq=f'{step}min')
        x=x.reindex(grid)
        op=x.open.iloc[0]
        closes=x.close.iloc[5//step-1::5//step]
        if not (op>0 and (closes>0).all()): continue
        out[str(d)]=[0]+[round(100*(c/op-1),2) for c in closes]
    return out

def refresh(today):
    for host in ('query1','query2'):
        try:
            url=f'https://{host}.finance.yahoo.com/v8/finance/chart/QQQ?interval=5m&range=1mo'
            with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=10) as r:
                item=json.load(r)['chart']['result'][0]
            assert item['meta']['symbol']=='QQQ'
            idx=pd.to_datetime(item['timestamp'],unit='s',utc=True).tz_convert(NY).tz_localize(None)
            x=pd.DataFrame(item['indicators']['quote'][0],index=idx)
            updates=prices(x[~x.index.duplicated()],5,today)
            if not updates: continue
            old=read(CACHE)
            old.update(updates)
            CACHE.parent.mkdir(exist_ok=True)
            CACHE.write_text(json.dumps(old,allow_nan=False))
            return
        except Exception as e:
            print('QQQ refresh skipped:',type(e).__name__)

def read(path):
    try:
        return {k:v for k,v in json.loads(path.read_text()).items()
                if len(v)==79 and v[0]==0 and all(math.isfinite(t) for t in v)}
    except Exception: return {}

def history(kind,event):
    first=(pd.Timestamp(event)-pd.DateOffset(months=11)).date()
    return sorted((d for d in DATES[kind] if first<=d<event),reverse=True)

def due(today,scope,cal):
    days=sorted(cal.date)
    for kind,dates in DATES.items():
        for event in sorted(dates):
            if not today<=event<=today+timedelta(days=7): continue
            prior=max((d for d in days if d<event),default=None)
            if (today==prior and scope in ('all','macro-am')) or (
                today==event and scope in ('all','macro-pm' if kind=='FOMC' else 'macro-am')):
                yield kind,event

def draw(kind,event,rows):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    n=(len(rows)+1)//2
    fig,axes=plt.subplots(n,2,figsize=(10,1.97*n+1.55),squeeze=False,facecolor='#f4f7fc')
    fig.subplots_adjust(left=.078,right=.98,top=1-.99/fig.get_figheight(),bottom=.49/fig.get_figheight(),wspace=.24,hspace=.68)
    ink='#152b46'
    fig.text(.035,1-.39/fig.get_figheight(),f'QQQ   /   {kind}     •     {event}',fontsize=18,weight='bold',color=ink)
    sub='09:30 open = 0%    /    5 min    /    ET    /    Prior 11 months'
    if kind=='FOMC': sub+='    /    Dashed: 14:00 & 14:30'
    fig.text(.035,1-.65/fig.get_figheight(),sub,color='#405675',fontsize=11)
    bound=max(.5,math.ceil(max(abs(v) for _,row in rows for v in row)*2)/2)
    for ax in axes.flat: ax.set_visible(False)
    for ax,(d,row) in zip(axes.flat,rows):
        ax.set_visible(True)
        c='#007967' if row[-1]>=0 else '#c5354b'
        ax.set_title(str(d),loc='left',fontsize=12,weight='bold',color=ink)
        ax.set_title(f'{row[-1]:+.2f}%',loc='right',fontsize=12,weight='bold',color=c)
        ax.axhline(0,color='#96a6b9',lw=.9)
        if kind=='FOMC':
            for x in (54,60): ax.axvline(x,color='#a56705',ls='--',lw=1.3)
        ax.fill_between(range(79),row,0,color=c,alpha=.1)
        ax.plot(row,lw=1.8,color=c)
        ax.set(xlim=(0,78),ylim=(-bound,bound),yticks=[-bound,0,bound])
        ax.yaxis.set_major_formatter(PercentFormatter(100,decimals=int(bound%1!=0)))
        ax.set_xticks([0,30,54,78],['09:30','12:00','14:00','16:00'])
        ax.tick_params(length=0,labelsize=9,colors='#455b75')
        ax.spines[:].set_visible(False)
    fig.text(.035,.12/fig.get_figheight(),'Labels show open-to-close return. Regular sessions only. Missing days excluded.',fontsize=10,color=ink)
    buf=io.BytesIO()
    fig.savefig(buf,format='png',dpi=145)
    plt.close(fig)
    return buf.getvalue()

def notice(kind,event,today,cal):
    days=set(cal.date)
    data={**read(CACHE),**read(SEED)}
    rows=[]; closed=[]; missing=[]
    for d in history(kind,event):
        if d not in days: closed.append(str(d))
        elif str(d) not in data: missing.append(str(d))
        else: rows.append((d,data[str(d)]))
    tag='今日' if event==today else '前一交易日预告'
    times=['14:00','14:30'] if kind=='FOMC' else ['08:30']
    def clock(t):
        cn=pd.Timestamp(f'{event} {t}',tz=NY).tz_convert('Asia/Shanghai')
        return f'美东 {t}（北京 {cn:%m/%d %H:%M}）'
    lines=[f'⭐⭐⭐⭐⭐ **{tag}｜{NAMES[kind]}**', f'{event}  '+ ' / '.join(map(clock,times))]
    if event not in days: lines.append('当日美股休市')
    lines.append(f'QQQ 过去 11 个月同类事件｜{len(rows)} 个完整交易日')
    lines.append('每格一天，开盘为 0%，每 5 分钟取收盘价。右上角为开盘至收盘涨跌幅。')
    lines.append('虚线依次为决议、发布会。' if kind=='FOMC' else '盘前公布，图中不含隔夜跳空。')
    if closed: lines.append('休市 '+', '.join(closed))
    if missing: lines.append('行情缺失 '+', '.join(missing))
    png=None
    if rows:
        try: png=draw(kind,event,rows)
        except Exception as exc:
            print('Chart failure:',type(exc).__name__)
            lines.append('制图失败，仅发送文字。')
    return '\n'.join(lines),png

def deliver(text,png,kind,event,hook,fallback):
    deliver_files(text,[(f'QQQ_{kind}_{event}.png',png)],hook,fallback)

def deliver_files(text,files,hook,fallback):
    boundary=uuid.uuid4().hex
    payload=json.dumps({'content':text,'allowed_mentions':{'parse':[]}},ensure_ascii=False)
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
          f'Content-Type: application/json\r\n\r\n{payload}\r\n').encode()
    for i,(name,png) in enumerate(files):
        body+=(f'--{boundary}\r\nContent-Disposition: form-data; name="files[{i}]"; filename="{name}"\r\n'
               'Content-Type: image/png\r\n\r\n').encode()+png+b'\r\n'
    body+=f'--{boundary}--\r\n'.encode()
    try:
        request=Request(hook,data=body,headers={'Content-Type':f'multipart/form-data; boundary={boundary}',
                                              'User-Agent':'DiscordBot (https://github.com/wz924451-lgtm/spx-qqq-calendar, 1.0)'})
        with urlopen(request,timeout=25) as response:
            if response.status//100!=2: raise RuntimeError()
    except Exception:
        fallback(text+'\n图片上传未确认，请查看文字提醒。')

def test(cal):
    d=date(2027,1,13)
    assert len(history('CPI',d))==11
    assert ('CPI',d) in list(due(d-timedelta(days=1),'macro-am',cal))
    assert ('CPI',d) in list(due(d,'macro-am',cal))
    assert ('FOMC',date(2027,1,27)) in list(due(date(2027,1,27),'macro-pm',cal))
    assert ('PCE',date(2027,1,28)) in list(due(date(2027,1,27),'macro-am',cal))
    assert len(read(SEED))>=44
