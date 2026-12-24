"""QQQ daily candles around calendar events. Only previous five event years."""
import io,json
from datetime import date,timedelta
from urllib.request import Request,urlopen
import pandas as pd

NAMES={'sep11':'9·11 纪念日','christmas':'圣诞节','thanksgiving':'感恩节',
       'independence':'独立日','new_year':'元旦','july':'7 月首个交易日',
       'santa':'圣诞行情首日','black_friday':'黑色星期五'}
GROUP={'thanksgiving_eve':'thanksgiving','thank_pair':'thanksgiving',
       'christmas_eve':'christmas','post_christmas':'christmas',
       'new_year_first':'new_year','new_year_eve':'new_year',
       'independence_eve':'independence','nas_july':'july'}

def anchor(key,y,days):
    if key in EXTRA: return date(y,6,19) if key=='juneteenth' else closures(y)[key]
    if key=='july': return min(d for d in days if d.year==y and d.month==7)
    if key=='santa': return sorted(d for d in days if d.year==y and d.month==12)[-5]
    if key in ('thanksgiving','black_friday'):
        start=date(y,11,1)
        return start+timedelta(days=(3-start.weekday())%7+21+int(key=='black_friday'))
    return date(y,*{'sep11':(9,11),'christmas':(12,25),'new_year':(1,1),
                     'independence':(7,4)}[key])

def events(today,scope,cal,windows,pre):
    if scope not in ('all','holiday','noon'): return []
    out=set()
    for w in pre:
        if today==w['last_date'] or (scope!='noon' and today==w['first_date']):
            out.add((w['holiday'],w['holiday_date'].year + int(w['holiday']=='new_year' and w['holiday_date'].month==12)))
    if scope!='noon':
        for w in pre:
            after=next((d for d in sorted(cal.date) if d>w['holiday_date']),None)
            if after==today:
                out.add((w['holiday'],w['holiday_date'].year))
        for k,b,start,end in windows:
            if today in (b,start):
                key=GROUP.get(k,k)
                out.add((key,start.year+int(k=='new_year_eve')))
        sep=date(today.year,9,11)
        if today.month==9 and today==max(d for d in cal.date if d<sep):
            out.add(('sep11',today.year))
    return sorted(out)

def quotes(raw):
    obj=json.loads(raw)['chart']['result'][0]
    if obj['meta']['symbol']!='QQQ': raise ValueError('symbol')
    ds=pd.to_datetime(obj['timestamp'],unit='s',utc=True).tz_convert('America/New_York')
    return pd.DataFrame(obj['indicators']['quote'][0],index=ds.date)[['open','high','low','close']]

def fetch():
    for host in ('query1','query2'):
        try:
            url=f'https://{host}.finance.yahoo.com/v8/finance/chart/QQQ?interval=1d&range=10y'
            with urlopen(Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=12) as r:
                x=quotes(r.read())
            if len(x)>1200: return x
        except Exception as exc: print('daily data:',type(exc).__name__)
    raise RuntimeError('QQQ daily data unavailable')

def window(days,center):
    left=[d for d in days if d<center][-3:]
    right=[d for d in days if d>center][:3]
    if len(left)!=3 or len(right)!=3: raise ValueError('calendar coverage')
    return left+[center if center in days else None]+right

def draw(key,year,days,prices):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    from matplotlib import font_manager
    font=next((f.name for f in font_manager.fontManager.ttflist if f.name.startswith('Noto Sans CJK')),None)
    if not font: raise RuntimeError('Noto CJK not installed')
    plt.rcParams['font.family']=[font,'DejaVu Sans']
    fig,axes=plt.subplots(5,1,figsize=(8,13.2),facecolor='#f4f7fb')
    fig.subplots_adjust(top=.894,bottom=.05,left=.135,right=.965,hspace=.49)
    ink='#142c46'; gold='#915600'; muted='#455e79'
    fig.text(.045,.958,'QQQ   /   '+NAMES[key]+'    ·    日 K',fontsize=21,weight='bold',color=ink)
    fig.text(.045,.929,f'{year-5}–{year-1}    |    前后各 3 个交易日    |    美元    |    绿涨红跌，金色为事件日',fontsize=11,color=muted)
    missing=[]
    for ax,y in zip(axes,range(year-1,year-6,-1)):
        center=anchor(key,y,days)
        dates=window(days,center)
        ax.set_xlim(-.53,6.53)
        ax.axvspan(2.52,3.48,color='#ffedbd',zorder=0)
        ax.set_axisbelow(True)
        ax.grid(axis='y',color='#e8edf3')
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0,labelsize=10,colors=muted)
        ax.set_xticks(range(7),[(d or center).strftime('%m/%d') for d in dates])
        ax.get_xticklabels()[3].set_color(gold)
        ax.set_title(str(y)+' 年',loc='left',weight='bold',fontsize=13,color=ink)
        ax.set_title(f'{center:%m/%d}  '+('开市' if dates[3] else '休市'),loc='right',fontsize=11,color=gold)
        for i,d in enumerate(dates):
            if d is None:
                ax.text(i,.5,'休市',transform=ax.get_xaxis_transform(),ha='center',va='center',color=gold,fontsize=12)
                continue
            if d not in prices.index or prices.loc[d].isna().any():
                missing.append(str(d))
                ax.text(i,.5,'缺数据',ha='center',transform=ax.get_xaxis_transform())
                continue
            o,h,l,c=prices.loc[d]
            color='#00856c' if c>=o else '#cf4051'
            ax.vlines(i,l,h,color=color,lw=1.6)
            ax.add_patch(Rectangle((i-.21,min(o,c)),.42,abs(c-o),fc=color,ec=color,lw=1.2))
            ax.hlines(c,i-.21,i+.21,color=color,lw=1.3)
        ax.margins(y=.12)
        ax.yaxis.set_major_locator(plt.MaxNLocator(4))
    fig.text(.045,.012,'QQQ  ·  Yahoo Finance     /     美东交易日     /     各年份价格刻度独立',fontsize=10,color=muted)
    buf=io.BytesIO()
    fig.savefig(buf,dpi=150)
    plt.close(fig)
    return buf.getvalue(),missing

def test(days):
    assert window(days,date(2022,9,11))[3] is None
    assert window(days,date(2026,9,11))[3]==date(2026,9,11)
    assert window(days,date(2025,12,25))[4]==date(2025,12,26)
    assert anchor('thanksgiving',2025,days)==date(2025,11,27)

EXTRA={'mlk':'马丁路德金纪念日','presidents':'总统日','good_friday':'耶稣受难日',
       'memorial':'阵亡将士纪念日','juneteenth':'六月节','labor':'劳动节'}

def closures(y):
    from dateutil.easter import easter
    def monday(m,n):
        first=date(y,m,1)
        return first+timedelta(days=(-first.weekday())%7+7*(n-1))
    out={'mlk':monday(1,3),'presidents':monday(2,3),
         'good_friday':easter(y)-timedelta(days=2),
         'memorial':monday(6,1)-timedelta(days=7),'labor':monday(9,1)}
    if y>=2022:
        june=date(y,6,19)
        out['juneteenth']=june+timedelta(days={5:-1,6:1}.get(june.weekday(),0))
    return out

NAMES.update(EXTRA)

def stats(key,year,days,prices):
    import bisect
    rates=[]
    for y in range(year-10,year):
        d=anchor(key,y,days)
        if key=='juneteenth' and y<2022: continue
        if key=='new_year' and d.weekday()==5: continue
        i=bisect.bisect_left(days,d)
        if i<2 or i>=len(days) or days[i]==d: continue
        sample=prices.close.reindex(days[i-2:i+1])
        if sample.isna().any(): continue
        a,b,c=sample
        rates.append((y,int(b>a),int(c>b)))
    def line(sample):
        n=len(sample)
        if not n: return '无完整样本'
        def rate(i):
            up=sum(r[i] for r in sample)
            return f'{up/n:.0%}({up}/{n})'
        return f'{sample[0][0]}–{sample[-1][0]} 节前 {rate(1)} · 节后 {rate(2)}'
    return 'QQQ 收盘较前收上涨｜'+NAMES[key]+'\n'+line(rates)+'\n近5年 '+line([r for r in rates if r[0]>=year-5])

def check_extra(cal):
    planned=['2027-01-18','2027-02-15','2027-03-26','2027-05-31','2027-06-18','2027-09-06']
    assert sorted(map(str,closures(2027).values()))==planned
    assert set(cal.date).isdisjoint(closures(2027).values())
    assert 'juneteenth' not in closures(2021)

# QQQ noon open to regular close, percent. 2017-23 Maxim37 1m, 2026 QQQ regular-session bars.
NOON={'mlk': (8, 4, 0.13585), 'presidents': (8, 6, 0.12721), 'good_friday': (8, 5, -0.00085), 'memorial': (8, 4, 0.03809), 'juneteenth': (3, 2, 0.01653), 'labor': (8, 6, -0.04496)}
def noon_stats(k,y):
    if y<=2026: return '午盘验证样本截至2026年，历史预览不引用未来数据。'
    n,up,avg=NOON[k]
    years='2022–23、2026' if k=='juneteenth' else '2017–23、2026'
    return f'节前12点至收盘上涨 {up/n:.1%}（{up}/{n}），平均 {avg:+.3f}%（{years}）'
