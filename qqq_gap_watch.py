#!/usr/bin/env python3
"""QQQ opening-gap research alerts, integrated with SPX calendar. No execution."""
import argparse, gzip, io, json, os, re, math, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, date
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import pandas as pd
import exchange_calendars as xc
import macro_events as macro

NY=ZoneInfo("America/New_York")
BJ=ZoneInfo("Asia/Shanghai")
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
SEC_UA="QQQGapResearch https://github.com/wz924451-lgtm/spx-qqq-calendar"
SEC_TICKERS={"NVDA":1045810,"MU":723125,"AMD":2488,"AVGO":1730168,"MSFT":789019,
             "META":1326801,"AMZN":1018724,"AAPL":320193,"GOOGL":1652044,"TSLA":1318605,"QCOM":804328,"ORCL":1341439,"TXN":97476}
WINDOWS=(0,5,15,30,45)  # 0 = 09:25 premarket, not a regular-session open
GAP_MIN=.7
BLS_URL="https://www.bls.gov/schedule/{y}/{m}_sched_list.htm"
BEA_URL="https://apps.bea.gov/API/signup/release_dates.json"
CENSUS_URL="https://www.census.gov/economic-indicators/calendar-listview-{y}.html"
ISM_URL="https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar/"
# Official ISM 2027 calendar checked 2026-12-24; includes January and July exceptions.
ISM_2027=((5,7),(1,3),(1,3),(1,5),(3,5),(1,3),(1,6),(2,4),(1,3),(1,5),(1,3),(1,3))
KEYWORDS={
 "经济数据":r"payroll|\bnfp\b|inflation|consumer price|producer price|\bcpi\b|\bpce\b|\bgdp\b|jobless|unemployment|\bpmi\b|retail sales|job openings|\bjolts\b|ism manufacturing|consumer confidence",
 "利率/债券":r"treasury|bond yield|fed rate|federal reserve|powell|warsh|rate cut|rate hike|fomc|hawkish|dovish",
 "财报/AI":r"earnings|quarterly results|revenue|forecast|guidance|profit|\beps\b|ai spending|data.cent(er|re)|chip demand",
 "重要事件":r"tariff|trade war|export curbs|export controls|sanction|iran|china|ceasefire|strike|ipo|antitrust|opec|oil price|merger|acquisition|shutdown",
}
def get(url, timeout=9, ua=UA):
    req=Request(url,headers={"User-Agent":ua,"Accept":"application/json,text/html,*/*","Accept-Encoding":"gzip"})
    with urlopen(req,timeout=timeout) as r: b=r.read()
    if b[:2]==b"\x1f\x8b": b=gzip.decompress(b)
    return b

def get_json(url,**kw): return json.loads(get(url,**kw))
def safe_text(s,limit=200):
    return re.sub(r"[\r\n\t]+"," ",str(s)).replace("@","＠").replace("<","‹").replace(">","›")[:limit]
def safe_url(url):
    a=urlsplit(str(url))
    return str(url) if a.scheme=="https" and a.netloc and not any(c in str(url) for c in '<> \r\n') else ""
def stamp(x): return pd.Timestamp(x).tz_convert(NY)
def pct(a,b): return (a/b-1)*100
def valid_price(x): return pd.notna(x) and math.isfinite(float(x)) and float(x)>0
def session(today):
    cal=xc.get_calendar("XNYS",start=str(today-timedelta(days=15)),end=str(today+timedelta(days=15)))
    idx=pd.Timestamp(today)
    if not cal.is_session(idx): return None
    prev=cal.previous_session(idx)
    return stamp(cal.session_open(idx)),stamp(cal.session_close(idx)),prev.date(),stamp(cal.session_close(prev))

# Alternate free endpoint; both hosts are Yahoo, not independent feeds.
YAHOO_HOSTS=("query1.finance.yahoo.com","query2.finance.yahoo.com")

def data_error(e):
    code=getattr(e,"code",None)
    return f"HTTP {code}" if isinstance(code,int) else type(e).__name__

def chart_on_host(sym,interval,span,prepost,host):
    url=f"https://{host}/v8/finance/chart/{quote(sym)}?range={span}&interval={interval}&includePrePost={str(prepost).lower()}"
    # Same minimal user-agent that the working shares-only watcher uses.
    j=get_json(url,timeout=7,ua="Mozilla/5.0")["chart"]
    if j.get("error") or not j.get("result"): raise ValueError("Yahoo chart unavailable")
    x=j["result"][0]
    if x.get("meta",{}).get("symbol")!=sym: raise ValueError("symbol mismatch")
    df=pd.DataFrame(x["indicators"]["quote"][0],index=pd.to_datetime(x["timestamp"],unit="s",utc=True).tz_convert(NY))
    if df.empty: raise ValueError("empty chart")
    return df[["open","high","low","close"]].sort_index()

def chart(sym,interval,span,prepost=False,host=None):
    last=None
    for h in ((host,) if host else YAHOO_HOSTS):
        try:return chart_on_host(sym,interval,span,prepost,h)
        except Exception as e:
            last=e
            print(f"{sym} {interval} {h}: {data_error(e)}",flush=True)
    raise last

def market(sym,op,prev_day,cut,host=None):
    daily=chart(sym,"1d","10d",host=host)
    pp=daily[daily.index.date==prev_day]
    if len(pp)!=1 or not valid_price(pp.close.iloc[0]): raise ValueError(sym+" prior close missing")
    prior=round(float(pp.close.iloc[0]),2)
    bars=chart(sym,"1m","5d",host=host)
    expected=pd.date_range(op,cut-pd.Timedelta(minutes=1),freq="min")
    # Require exact current-session completed minutes. Never use stale yesterday data.
    bars=bars[~bars.index.duplicated(keep=False)].reindex(expected)
    if bars.empty or not bars.map(valid_price).all().all(): raise ValueError(sym+" incomplete current session")
    # Compare official daily opening print to regular 09:30 minute open, if published.
    today=daily[daily.index.date==op.date()]
    opening=round(float(bars.open.iloc[0]),2)
    if len(today)==1 and valid_price(today.open.iloc[0]) and abs(pct(opening,float(today.open.iloc[0])))>.15:
        raise ValueError(sym+" daily/minute open mismatch")
    return snapshot(prior,opening,bars)

def premarket(sym,op,prev,cut,host=None):
    daily=chart(sym,"1d","10d",host=host)
    pp=daily[daily.index.date==prev]
    if len(pp)!=1 or not valid_price(pp.close.iloc[0]): raise ValueError(sym+" prior close missing")
    prior=round(float(pp.close.iloc[0]),2)
    bars=chart(sym,"1m","5d",prepost=True,host=host)
    bars=bars[(bars.index.date==op.date()) & (bars.index<cut) & (bars.index>=op.normalize()+pd.Timedelta(hours=4))]
    bars=bars[~bars.index.duplicated(keep=False)].dropna(subset=["close"])
    if bars.empty or not valid_price(bars.close.iloc[-1]) or cut-bars.index[-1]>pd.Timedelta(minutes=3):
        raise ValueError(sym+" premarket price missing or stale")
    price=float(bars.close.iloc[-1])
    return dict(prior=prior,last=price,gap=pct(price,prior),at=bars.index[-1]+pd.Timedelta(minutes=1))

def market_retry(sym,op,prev,cut,pre=False):
    last=None
    for i in range(3):
        for host in YAHOO_HOSTS:
            try:
                # Rebuild the entire snapshot on one endpoint. A partial/stale
                # response never passes just because its HTTP request succeeded.
                result=(premarket if pre else market)(sym,op,prev,cut,host=host)
                print(f"{sym} snapshot verified via {host}, cutoff {cut:%H:%M} ET",flush=True)
                return result
            except Exception as e:
                last=e
                print(f"{sym} snapshot rejected via {host}: {data_error(e)}",flush=True)
        if i<2:time.sleep(5)
    raise last

def snapshot(prior,opening,bars):
    first=bars.iloc[:5];last=float(bars.close.iloc[-1]);gap=pct(opening,prior)
    return dict(prior=prior,opening=opening,gap=gap,last=last,change=pct(last,opening),
                day=pct(last,prior),hi=float(first.high.max()),lo=float(first.low.min()),
                high=float(bars.high.max()),low=float(bars.low.min()))

def gap_band(gap):
    if abs(gap)<GAP_MIN-1e-9: return None
    return "大缺口 >1%" if abs(gap)>1+1e-9 else "中等缺口 0.7%–1%"

def previous_position(prev,prior):
    """Only previous completed sessions; same raw Yahoo OHLC basis as gap."""
    d=chart("QQQ","1d","2y")
    d=d[d.index.date<=prev].dropna(subset=["high","close"])
    if len(d)<252 or d.index[-1].date()!=prev or abs(float(d.close.iloc[-1])-prior)>.03:
        raise ValueError("position history missing or mismatched")
    return {n:pct(prior,float(d.high.tail(n).round(2).max())) for n in (20,60,252)}

def position_line(pos,gap):
    if pos is None:return "高位背景：历史日线不足，不判定位置。"
    line="昨收距历史最高价（仅前一交易日及以前）："+ "｜".join(f"{n}日 {pos[n]:+.2f}%" for n in (20,60,252))
    if gap>0:
        line+="。近3年高开≥0.7%且昨收距60日高点≤1%：砸盘3/21，其他31/112；不能仅凭高位做空。"
        if gap>1+1e-9 and pos[20]>=-1:
            line+=" ⚠️ 大幅高开且距20日高点≤1%：历史砸盘4/10、强融涨0/10；小样本风险标签，不是独立做空信号。"
    return line

def direction(q,s,mins):
    if not gap_band(q["gap"]): return None
    high=q["gap"]>0
    hit=q["low"]<=q["prior"] if high else q["high"]>=q["prior"]
    extended=q["high"]>=q["opening"]*1.01 if high else q["low"]<=q["opening"]*.99
    if hit:return "目标已触及前收盘（0%），回补研究已完成，不追反转；警惕二次波动。"
    if extended:return "顺势目标已触及开盘价再涨/跌1%，不追涨杀跌；仍可能反转，全天是否不回补尚未知。"
    if s is None:return "SOXX行情不完整，方向未确认；不得把新闻当作入场信号。"
    up=q["change"]>0 and s["change"]>0
    down=q["change"]<0 and s["change"]<0
    up_break=up and q["last"]>q["hi"] and s["last"]>s["hi"]
    down_break=down and q["last"]<q["lo"] and s["last"]<s["lo"]
    if mins==5:
        return "开盘5分钟区间已形成，观察回补与顺势扩张两种方向；等后续完成的5分钟K线双突破，不盲猜。"
    if up_break or down_break:
        label=("做多融涨" if high else "做多回补") if up_break else ("做空回补" if high else "做空延续")
        if mins==45:return f"{label}方向共振（10:15快照）；已到观察截止，不追新仓。已有仓位仅按事先设定风险退出。"
        return f"{label}候选：QQQ/SOXX同向突破各自开盘5分钟区间，且均处于各自开盘价同侧。仅研究候选，先查价差、事件与风险。"
    if mins==45:
        return "10:15未形成双突破确认，放弃新方向观察；不因缺口未补而硬等，不追新仓。"
    if up or down:
        label=("高开延续偏多" if high else "低开回补偏多") if up else ("高开回补偏空" if high else "低开延续偏空")
        return f"QQQ/SOXX同向（{label}），尚未双突破各自开盘区间；仅观察，不猜方向。"
    return "QQQ/SOXX分化或横盘：方向不明确，等待确认。"

def directional_history(gap,mins):
    # Same cohort for both outcomes; no endpoint hit before cutoff; complete QQQ/SOXX.
    # Entries (up N, fill, extension, down N, fill, extension).
    vals={15:(18,1,7,20,12,3),30:(33,3,13,25,13,1),45:(33,2,12,22,11,0)} if gap>0 else {15:(27,14,3,12,2,8),30:(25,14,1,18,1,11),45:(24,10,1,13,1,9)}
    if mins not in vals:return ""
    a,b,c,d,e,f=vals[mins]
    return f"历史{mins}分钟条件统计（两种目标均未触及、双标的有效）：向上双突破{a}次，后来回补{b}次、顺势扩张1%且未回补{c}次；向下双突破{d}次，后来回补{e}次、顺势扩张{f}次。其余可能横盘/其他路径。样本内描述，非交易胜率。"

def optional_context(op,prev,cut,prior,pre=False):
    def safe(sym):
        try:return market_retry(sym,op,prev,cut,pre=pre)
        except Exception:print(sym+" auxiliary data unavailable");return None
    def pos():
        try:return previous_position(prev,prior)
        except Exception:print("QQQ previous position unavailable");return None
    with ThreadPoolExecutor(max_workers=3) as p:
        a=p.submit(safe,"SOXX");b=p.submit(safe,"SPY");c=p.submit(pos)
        return a.result(),b.result(),c.result()

def economic(today,now):
    result=[]; errs=[]
    # Official BLS monthly calendar. Use exact date, not approximated first Fridays.
    try:
        url=BLS_URL.format(y=today.year,m=today.strftime("%m"))
        tabs=pd.read_html(io.StringIO(get(url).decode("utf-8",errors="replace")),flavor="lxml")
        t=next(t for t in tabs if {"Date","Time","Release"}<=set(t.columns))
        for _,r in t.iterrows():
            a=pd.to_datetime(r["Date"],errors="coerce")
            if pd.isna(a) or a.date()!=today: continue
            title=str(r["Release"])
            cat=next((zh for en,zh in [("Employment Situation","非农就业"),("Consumer Price Index","CPI通胀"),("Producer Price Index","PPI通胀"),("Job Openings","JOLTS职位空缺"),("Employment Cost Index","就业成本"),("Real Earnings","实际工资")] if en.lower() in title.lower()),None)
            if not cat: continue
            result.append((str(r["Time"])+" ET "+cat,url))
    except Exception: errs.append("BLS日历未取到")
    try:
        a=get_json(BEA_URL)
        if not isinstance(a,dict) or "Gross Domestic Product" not in a: raise ValueError("BEA schema")
        for name,v in a.items():
            tag=next((zh for en,zh in [("Gross Domestic Product","GDP"),("Personal Income and Outlays","PCE通胀/个人收支"),("International Trade","贸易数据")] if en.lower() in name.lower()),None)
            if not tag: continue
            for t in v.get("release_dates",[]):
                ts=pd.Timestamp(t).tz_convert(NY)
                if ts.date()==today: result.append((f"{ts:%H:%M} ET {tag}", "https://www.bea.gov/news/schedule"))
    except Exception: errs.append("BEA日历未取到")
    try:
        url=CENSUS_URL.format(y=today.year)
        tabs=pd.read_html(io.StringIO(get(url).decode("utf-8",errors="replace")),flavor="lxml")
        table=next(t for t in tabs if t.shape[1]>=4 and any("Retail" in str(x) for x in t.iloc[:,0]))
        for _,r in table.iterrows():
            a=pd.to_datetime(r.iloc[1],errors="coerce")
            if pd.isna(a) or a.date()!=today: continue
            name=str(r.iloc[0])
            tag=next((zh for en,zh in [("Advance Monthly Sales for Retail","零售销售"),("Advance Report on Durable Goods","耐用品订单"),("New Residential Construction","新屋开工"),("New Residential Sales","新屋销售")] if en.lower() in name.lower()),None)
            if tag:result.append((str(r.iloc[2])+" ET "+tag,url))
    except Exception: errs.append("Census日历未取到")
    if today.year==2027:
        for n,label in zip(ISM_2027[today.month-1],("ISM制造业PMI","ISM服务业PMI")):
            if today.day==n:result.append(("10:00 ET "+label+"（官方2027日期快照）",ISM_URL))
    elif today.year>2027:
        errs.append("ISM日历快照需更新")
    # Existing official snapshot is fallback only; don't conflate today's events with released results.
    for key,dates in macro.DATES.items():
        if today not in dates: continue
        if key=="FOMC": result.append(("14:00 ET FOMC决议 / 14:30记者会（日期快照）","https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"))
        elif "BLS日历未取到" in errs:
            result.append(("08:30 ET "+macro.LABELS[key]+"（日期快照待官方核对）","https://www.bls.gov/schedule/"))
    if today.weekday()==3: result.append(("周四通常08:30初请失业金（节假日可能调整，核对）","https://www.dol.gov/ui/data.pdf"))
    return list(dict.fromkeys(result)),errs

def sec_one(item,begin,asof):
    ticker,cik=item
    try:
        j=get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json",ua=SEC_UA,timeout=8)
        f=j["filings"]["recent"]; hits=[]
        for i,at in enumerate(f["acceptanceDateTime"]):
            if f["form"][i] not in ("8-K","8-K/A") or "2.02" not in str(f["items"][i]): continue
            ts=pd.Timestamp(at).tz_convert(NY)
            if begin<=ts<=asof:
                accession=f["accessionNumber"][i].replace("-","")
                path=f["primaryDocument"][i]
                u=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{path}"
                hits.append((f"{ticker} {ts:%m/%d %H:%M} ET 已提交业绩相关8-K",u))
        return hits,True
    except Exception: return [],False

def earnings(begin,asof):
    # SEC filings are actual disclosures, not a complete future earnings calendar.
    with ThreadPoolExecutor(max_workers=3) as p:
        rs=list(p.map(lambda item: sec_one(item,begin,asof),SEC_TICKERS.items()))
    return [x for h,_ in rs for x in h],sum(ok for _,ok in rs)

def scheduled_earnings(today):
    # Public Nasdaq calendar is best-effort; explicitly report outage instead of inventing results.
    try:
        u="https://api.nasdaq.com/api/calendar/earnings?date="+today.isoformat()
        j=get_json(u,timeout=6)
        data=j.get("data")
        if not isinstance(data,dict) or not isinstance(data.get("rows"),list):
            raise ValueError("Nasdaq earnings unavailable")
        rows=[]
        for r in data["rows"]:
            sym=str(r.get("symbol","")).upper()
            if sym not in SEC_TICKERS: continue
            t=str(r.get("time","")).lower()
            tod={"time-pre-market":"盘前","time-after-hours":"盘后","bmo":"盘前","amc":"盘后"}.get(t,"时间未定")
            rows.append(f"{sym} {tod}（计划，以公司公告核实）")
        return list(dict.fromkeys(rows)),True
    except Exception:
        return [],False

def news_one(symbol,begin,asof):
    try:
        url="https://query1.finance.yahoo.com/v1/finance/search?"+urlencode(dict(q=symbol,quotesCount=0,newsCount=12))
        j=get_json(url)
        if "news" not in j: raise ValueError("news schema")
        out=[]
        for n in j["news"]:
            ts=datetime.fromtimestamp(int(n.get("providerPublishTime",0)),NY)
            if not begin<=ts<=asof: continue
            title=safe_text(n.get("title",""),180); u=safe_url(n.get("link",""))
            if not title or not u: continue
            tags=[k for k,pat in KEYWORDS.items() if re.search(pat,title,re.I)]
            if not tags: continue
            out.append((ts,tags[0],title,safe_text(n.get("publisher",""),40),u))
        return out,True
    except Exception: return [],False

def related_news(begin,asof):
    # Market/semiconductor headlines and the principal tech weights; no external text interpreted as instructions.
    names=("QQQ","SOXX","NVDA","MU","MSFT","META","AMZN","AAPL","AMD","AVGO","GOOGL","TSLA","ORCL","TXN","TSM","QCOM")
    with ThreadPoolExecutor(max_workers=4) as p:
        rs=list(p.map(lambda sym: news_one(sym,begin,asof),names))
    seen=set(); lines=[]
    items=sorted((x for h,_ in rs for x in h),reverse=True)
    # Prefer category diversity; cap messages to avoid noise. News headlines remain evidence, not certainty.
    for tag in KEYWORDS:
        for row in items:
            if row[1]==tag and row[2].lower() not in seen:
                lines.append(row);seen.add(row[2].lower());break
    for row in items:
        if len(lines)>=5:break
        if row[2].lower() not in seen:lines.append(row);seen.add(row[2].lower())
    return lines,sum(ok for _,ok in rs),len(names)

def band_history(gap):
    high=gap>0; medium=abs(gap)<=1+1e-9
    if high and medium:
        return [
            "近3年中等高开：63天中20天回补（31.7%），18/20在前45分钟出现回补前高点，中位4.5分钟；18个有效SOXX配对全部同向下跌，15/18跌幅更大。",
            "10:15仍未回补、两者均低于各自开盘价：9/20后来回补（45%）；均不低于开盘价：1/26（3.8%）。非农日5次、2次回补。",
            "典型背景：TSLA/TXN、QCOM、TSM、AVGO、ORCL利好后高开回落；零售、PPI/PCE、非农、关税和油价等风险。仅为历史背景，未证明独立预测力。"]
    if high:
        return [
            "近3年大幅高开：70天中14天回补（20%）；11/14在前30分钟出现回补前高点；SOXX同期14/14下跌且跌幅更大。周四7/21，月末最后两交易日4/9。",
            "非农大幅高开6次仅1次补缺口。关注利好财报高开但SOXX领跌、利率/估值担忧、关税变化。"]
    if medium:
        return [
            "近3年中等低开：30天中13天回补（43.3%）；12/13在前45分钟出现回补前低点，中位6分钟；13个有效SOXX配对均同向上涨。",
            "10:15仍未回补且两者均不低于各自开盘价：8/12后来回补；均低于开盘价：1/11。非农日仅1个中等低开样本且未回补，不能推断。"]
    return [
        "近3年大幅低开：70天中15天回补（21.4%）；15/15在前30分钟出现回补前低点；SOXX同期15/15上涨，14/15涨幅更大。",
        "10:15仍未回补且两者价格均不高于各自开盘价：历史0/27后来补缺口；非农大幅低开6次0次补缺口。样本小，不能保证。"]

def extension_history(gap):
    medium=abs(gap)<=1+1e-9
    if gap>0:
        return ("高开0.7%–1%：全天不回补且盘中再涨0.5% 31/63、再涨1% 11/63。" if medium else "高开>1%：全天不回补且盘中再涨0.5% 39/70、再涨1% 15/70。")+" 26个强融涨日SOXX全部同步上涨，23次涨幅更大；23/26上涨目标前低点在45分钟内。"
    return ("低开0.7%–1%：全天不回补且盘中再跌0.5% 14/30、再跌1% 9/30。" if medium else "低开>1%：全天不回补且盘中再跌0.5% 37/70、再跌1% 23/70。")

def premarket_message(today,cut,q,s,spy=None,pos=None):
    high=q["gap"]>0
    title="盘前高开：砸盘或融涨观察" if high else "盘前低开：回补或延续观察"
    lines=[f"**QQQ / SOXX 盘前预警｜{today}｜{title}｜{gap_band(q['gap'])}**",
           f"目标快照 美东 {cut:%H:%M} / 北京 {cut.tz_convert(BJ):%m/%d %H:%M}（不是正式开盘）",
           f"QQQ 盘前 {q['gap']:+.2f}%｜参考成交价 {q['last']:.2f}（{q['at']:%H:%M} ET分钟结束）｜昨收 {q['prior']:.2f}"]
    if s:
        lines.append(f"SOXX 盘前 {s['gap']:+.2f}%｜参考成交价 {s['last']:.2f}（{s['at']:%H:%M} ET分钟结束）｜昨收 {s['prior']:.2f}")
    else:lines.append("SOXX盘前行情缺失，不能判断共振。")
    if spy:lines.append(f"SPY 盘前 {spy['gap']:+.2f}%｜参考 {spy['last']:.2f}（{spy['at']:%H:%M} ET），辅助观察")
    lines.append(position_line(pos,q["gap"]))
    lines+=band_history(q["gap"])
    lines.append(extension_history(q["gap"]))
    lines.append("以上统计来自09:30正式开盘缺口，而非盘前预测。盘前涨跌可改变，不是进场信号；09:35、09:45、10:00、10:15复核实际开盘和SOXX。若实际缺口未达0.7%，不触发开盘监控。")
    lines.append("经济数据/财报/关税只作背景；0DTE时间损耗、价差及跳空延续风险，待正式开盘确认。GitHub或免费行情可能延时，迟于开盘的盘前任务不发DC。")
    return "\n".join(lines)

def core_message(today,cut,mins,q,s,delayed=False,spy=None,pos=None):
    high=q["gap"]>0
    title="高开：砸盘 / 融涨" if high else "低开：拉升回补 / 下跌延续"
    lines=[f"**QQQ / SOXX 跳空监控｜{today}｜{title}｜{gap_band(q['gap'])}**",
           f"快照 美东 {cut:%H:%M} / 北京 {cut.tz_convert(BJ):%m/%d %H:%M}（已完成K线）",
           f"QQQ 缺口 {q['gap']:+.2f}%｜昨收 {q['prior']:.2f}｜开盘 {q['opening']:.2f}｜现参考 {q['last']:.2f}（较开盘 {q['change']:+.2f}%）",
           f"QQQ开盘5分区间 {q['lo']:.2f}–{q['hi']:.2f}｜回补目标0% = {q['prior']:.2f}"]
    if s:
        lines.append(f"SOXX 缺口 {s['gap']:+.2f}%｜昨收 {s['prior']:.2f}｜开盘 {s['opening']:.2f}｜现参考 {s['last']:.2f}（较开盘 {s['change']:+.2f}%）")
        lines.append(f"SOXX开盘5分区间 {s['lo']:.2f}–{s['hi']:.2f}")
    else: lines.append("SOXX行情缺失，未核实共振。")
    if spy:lines.append(f"SPY 辅助观察：缺口 {spy['gap']:+.2f}%｜较开盘 {spy['change']:+.2f}%（不作为必需共振条件）")
    lines.append(position_line(pos,q["gap"]))
    lines.append("**方向观察**｜"+("任务/行情延迟，本条仅复盘，不作为实时方向提示。" if delayed else direction(q,s,mins)))
    if mins in (5,45):
        lines+=band_history(q["gap"])
        lines.append(extension_history(q["gap"]))
    hist=directional_history(q["gap"],mins)
    if hist:lines.append(hist)
    if high:
        lines.append(f"风险参考：开盘区间上沿 {q['hi']:.2f} 为反转无效观察位；突破不回落勿硬做空；融涨失效观察位为开盘区间下沿。")
    else:
        lines.append(f"风险参考：开盘区间下沿 {q['lo']:.2f} 为反转无效观察位；跌破不收回勿硬做多；下跌延续失效观察位为开盘区间上沿。")
    lines.append("样本期2023/12/26–2026/12/23，回补=盘中触及昨收，前高/前低为事后识别。10:15结束新方向入场观察；目标已触及不追；关注下一公布时间。")
    lines.append("⚠️ 仅标的价格研究（不是期权胜率，也不是订单）；0DTE时间损耗、宽价差、滑点和跳空扩大风险，先查实时报价。")
    return "\n".join(lines)

def context_message(today,asof,previous_close):
    begin=previous_close
    with ThreadPoolExecutor(max_workers=4) as p:
        cal=p.submit(economic,today,asof)
        er=p.submit(earnings,begin,asof)
        ne=p.submit(related_news,begin,asof)
        es=p.submit(scheduled_earnings,today)
        events,errors=cal.result();reports,sec_ok=er.result();headlines,news_ok,news_n=ne.result();scheduled,earn_ok=es.result()
    lines=["**当天催化因素核对｜经济数据 / 科技财报 / 突发消息**"]
    if events:
        lines += [f"• {safe_text(t,140)} [官方日历]({u})" for t,u in events[:10]]
    else: lines.append("• 主要BLS/BEA/Census/ISM/FOMC日历未检出匹配；不代表全天没有数据。")
    if errors:lines.append("日历缺项："+ "、".join(errors))
    if scheduled: lines.append("• Nasdaq今日主要权重财报计划："+"、".join(scheduled))
    elif earn_ok: lines.append("• Nasdaq当日财报计划未匹配监控名单；不代表全市场无财报。")
    else: lines.append("• Nasdaq财报日历接口未返回，已披露业绩及新闻核对如下。")
    lines.append(f"• SEC业绩披露核对 {sec_ok}/{len(SEC_TICKERS)} 家（实际8-K，不是完整未来财报日历）")
    for t,u in reports[:5]: lines.append(f"  {t} [SEC]({u})")
    if not reports:lines.append("  未检出前一交易日收盘至快照期间匹配的业绩8-K（不代表没有财报）。")
    lines.append(f"• 新闻源 {news_ok}/{news_n}，仅显示前一交易日收盘之后、快照之前发布的标题；请点开核实，标题不等于因果。")
    for ts,tag,title,publisher,u in headlines:
        lines.append(f"  {ts:%m/%d %H:%M} ET｜{tag}｜{publisher}｜[{title}]({u})")
    if not headlines:lines.append("  未检出重要新闻或接口不可用。")
    if events: lines.append("数据日：若通胀/就业结果或政策措辞使利率预期上行，关注高开后半导体转弱；若利空兑现且半导体回强，关注低开反弹。但先核对实际数值和市场反应。")
    if reports or scheduled: lines.append("财报日：EPS并非全部，指引、估值及AI投入成本更关键。财报利好不代表高开后必涨，弱势共振才是反转观察条件。")
    lines.append("未确认的未来财报请核对[财报日历](https://www.nasdaq.com/market-activity/earnings)。数据超/低预期、财报指引、利率或风向变化可能引发反转或延续，只有实际价格共振才标记方向候选。")
    return "\n".join(lines)

def split_message(message):
    chunks=[];part=""
    for line in message.splitlines():
        if len(line)>1700: line=line[:1700]
        if len(part)+len(line)+1>1800:
            chunks.append(part);part=""
        part+=("\n" if part else "")+line
    if part:chunks.append(part)
    return chunks

def deliver(message,notify):
    # Never print / expose webhook. Keep all sent chunks below Discord's limit.
    hook=os.getenv("DISCORD_WEBHOOK","").strip()
    for part in split_message(message):
        print(part)
        if not notify or not hook: continue
        try:
            req=Request(hook,data=json.dumps({"content":part,"allowed_mentions":{"parse":[]}},ensure_ascii=False).encode(),headers={"Content-Type":"application/json","User-Agent":"QQQGapResearch/1.0"},method="POST")
            with urlopen(req,timeout=15) as r:
                if not 200<=r.status<300: raise ValueError("Discord HTTP")
        except Exception: raise RuntimeError("Discord通知失败，检查原仓库Webhook/频道；不重复发送。") from None

def self_test():
    op=pd.Timestamp("2026-12-23 09:30",tz=NY); cut=op+pd.Timedelta(minutes=15)
    def mock(opening,first_hi,first_lo,last):
        return dict(prior=100.,opening=opening,gap=pct(opening,100.),last=last,change=pct(last,opening),day=pct(last,100.),hi=first_hi,lo=first_lo,high=max(first_hi,last),low=min(first_lo,last))
    q=mock(102,102.5,101.7,101.4); s=mock(103,103.4,102.6,102.2)
    assert "做空回补候选" in direction(q,s,15)
    assert "观察" in direction(q,s,5)
    assert "共振" in direction(q,s,45) and "不追新仓" in direction(q,s,45)
    assert "目标已触及" in direction(mock(102,102.5,101.7,99.9),s,15)
    assert "做多回补候选" in direction(mock(98,98.3,97.5,98.7),mock(97,97.3,96.5,97.7),15)
    assert gap_band(1)=="中等缺口 0.7%–1%" and gap_band(-1)==gap_band(1)
    assert gap_band(.7) and gap_band(-.7) and gap_band(.6999) is None and gap_band(-.6999) is None
    assert direction(mock(100.69,100.9,100.5,100.4),s,15) is None
    assert "做空回补候选" in direction(mock(100.8,101.,100.6,100.4),s,15)
    assert "做多回补候选" in direction(mock(99.2,99.4,99.,99.6),mock(97,97.3,96.5,97.7),15)
    assert "31.7%" in band_history(.8)[0] and "43.3%" in band_history(-.8)[0]
    pre=dict(prior=100.,last=100.8,gap=.8,at=op-pd.Timedelta(minutes=5))
    msg=premarket_message(op.date(),pre["at"],pre,None)
    assert "不是正式开盘" in msg and "31.7%" in msg and "不能判断共振" in msg
    assert "行情不完整" in direction(q,None,15)
    assert "放弃" in direction(mock(98,98.3,97.5,97.9),mock(97,97.3,96.5,96.8),45)
    bull=mock(102,102.2,101.8,102.5); bs=mock(103,103.2,102.8,103.5)
    assert "做多融涨候选" in direction(bull,bs,15)
    assert "做多融涨候选" in direction(bull,bs,30)
    assert "不追新仓" in direction(bull,bs,45)
    assert "顺势目标已触及" in direction(mock(102,102.2,101.8,103.2),bs,15)
    assert "做空延续候选" in direction(mock(98,98.2,97.8,97.5),mock(97,97.2,96.8,96.5),15)
    assert "高位" in position_line(None,1.2)
    assert "4/10" in position_line({20:-.5,60:-1.,252:-2.},1.2)
    assert "回补12次" in directional_history(1.2,15)
    assert "仅复盘" in core_message(op.date(),cut,15,q,s,True)
    assert session(date(2026,12,25)) is None
    assert session(date(2026,12,24))[1].hour==13
    assert session(date(2027,3,15))[0].hour==9
    assert all(len(x)<=1800 for x in split_message(("a"*1500+"\n")*5))
    print("QQQ/SOXX gap-watch self-test passed (synthetic, no Discord send)")


# Event-only strategy: prior VIX close, verified event date and observed opening gap.
# Backtest 2017–2026 through Dec 24; intraday samples exclude incomplete bar windows.
CORE_MACRO=("非农就业","CPI","PPI","PCE","GDP","FOMC")
CORE_CHIPS=("NVDA","AMD","AVGO","MU")

def previous_vix(prev):
    try:
        d=chart("^VIX","1d","10d")
        x=d[d.index.date==prev]
        if len(x)==1 and valid_price(x.close.iloc[0]):
            return round(float(x.close.iloc[0]),2),"Yahoo ^VIX"
    except Exception:
        pass
    try:
        url="https://fred.stlouisfed.org/graph/fredgraph.csv?"+urlencode(dict(id="VIXCLS",cosd=prev.isoformat(),coed=prev.isoformat()))
        d=pd.read_csv(io.BytesIO(get(url,timeout=8)))
        x=d.loc[pd.to_datetime(d.iloc[:,0],errors="coerce").dt.date==prev,"VIXCLS"]
        v=pd.to_numeric(x,errors="coerce")
        if len(v)==1 and valid_price(v.iloc[0]):return round(float(v.iloc[0]),2),"FRED VIXCLS"
    except Exception:
        pass
    return None,"前一交易日VIX缺失"

def event_inputs(today,cut,prev,previous_close):
    # Dates are from official calendars; scheduled releases are not claims of actual results.
    with ThreadPoolExecutor(max_workers=3) as pool:
        cal=pool.submit(economic,today,cut)
        vix=pool.submit(previous_vix,prev)
        reports=pool.submit(earnings,previous_close,cut)
        events,errors=cal.result();v,source=vix.result();filings,sec_ok=reports.result()
    macros=[x for x in events if any(k in x[0] for k in CORE_MACRO)]
    # D1 only: actual earnings-related Item 2.02 after prior session close and before snapshot.
    chips=[x for x in filings if x[0].split()[0] in CORE_CHIPS]
    return dict(events=events,macros=macros,chips=chips,filings=filings,errors=errors,sec_ok=sec_ok,vix=v,vix_source=source)

def event_tier(gap,vix,has_event):
    if not has_event or vix is None:return 0
    a=abs(gap)
    if vix>25 and a>=1:return 5
    if vix>=20 and a>=1:return 4
    if vix>=20 and a>=.7:return 3
    if vix>25:return 3
    return 1

def pending_macro(macros,cut):
    later=[]
    for label,_ in macros:
        m=re.search(r"\b(\d{1,2}):(\d{2})\s*(AM|PM)?",label,re.I)
        if not m:
            later.append(label);continue
        h=int(m[1]);mi=int(m[2]);ap=(m[3] or "").upper()
        if ap:h=h%12+(12 if ap=="PM" else 0)
        if not (0<=h<=23 and 0<=mi<=59):
            later.append(label);continue
        if (cut.hour,cut.minute)<=(h,mi):later.append(label)
    return later

def deep_otm_candidate(tier,stage,q,s,pending,delayed):
    # Optional research alert only: a five-star event, early completed snapshot,
    # SOXX available, directional breakout still unconfirmed and neither opening
    # gap-fill nor extension target already reached. Not an option-price signal.
    if tier!=5 or stage not in (5,15,30) or s is None or pending or delayed:return False
    observation=direction(q,s,stage) or ""
    if not observation or "目标已触及" in observation or "候选" in observation:return False
    return True

def strategy_message(today,cut,stage,q,s,spy,ctx,delayed=False):
    pre=stage==0; v=ctx["vix"]
    core=ctx["macros"]+ctx["chips"]
    tier=event_tier(q["gap"],v,bool(core))
    stars="★"*tier if tier else "无评级"
    later=pending_macro(ctx["macros"],cut)
    event="；".join(safe_text(t,55) for t,_ in core[:3]) or "无已核实核心事件"
    if len(core)>3:event+=" 等"
    vix=f"{v:.2f}" if v is not None else "缺失"
    lead=f"**{stars} QQQ｜北京 {cut.tz_convert(BJ):%m/%d %H:%M}（{'盘前' if pre else str(stage)+'分'}）**"
    info=f"{event}｜昨VIX {vix}｜{'盘前' if pre else '开盘'} {q['gap']:+.2f}%"
    action="**观望**"; detail=""
    if delayed:
        action="**仅复盘：行情/任务延迟**"
    elif pre:
        action="**盘前预警：等正式开盘**"
        if tier<3:detail="波动条件不足；不提示入场。"
        elif later:detail="数据还没公布，等实际结果。"
        else:detail="9:45/10:00确认方向，先核对数据结果。"
    elif stage==45:
        action="**结束观察，不追新仓**"
        if (q["gap"]>0 and q["low"]<=q["prior"]) or (q["gap"]<0 and q["high"]>=q["prior"]):detail="已触昨收回补位。"
    elif tier<4 or later:
        detail="条件不足。" if not later else "数据还没到公布时间。"
    else:
        observation=direction(q,s,stage) or ""
        if observation.startswith("做多") and "候选" in observation:
            action="**单买 CALL 候选（偏多）**"
            target=q["opening"]*1.01 if q["gap"]>0 else q["prior"]
            detail=f"双破高｜目标观察 {target:.2f}｜失效：QQQ跌回{safenum(q['hi'])}或SOXX跌回{safenum(s['hi'])}。"
        elif observation.startswith("做空") and "候选" in observation:
            action="**单买 PUT 候选（偏空）**"
            target=q["prior"] if q["gap"]>0 else q["opening"]*.99
            detail=f"双破低｜目标观察 {target:.2f}｜失效：QQQ涨回{safenum(q['lo'])}或SOXX涨回{safenum(s['lo'])}。"
        elif deep_otm_candidate(tier,stage,q,s,later,delayed):
            action="**深度虚值双买备选（未验证）**"
            detail=f"方向未确认；参考±1%：{q['last']*.99:.2f}/{q['last']*1.01:.2f}。先看两腿报价，勿盲买。"
        elif "目标已触及" in observation:
            action="**目标已达，不追单**"
            detail="已触回补或顺势1%目标。"
        elif s is None:
            detail="SOXX行情缺失，不确认方向。"
        elif stage==5:
            detail="等9:45/10:00双突破。"
        else:
            detail="QQQ/SOXX未同步突破，继续等待。"
    prices=f"QQQ {q['last']:.2f}"
    if s:prices+=f"｜SOXX {s['last']:.2f}"
    if not pre:
        prices+=f"｜QQQ开盘区间 {q['lo']:.2f}–{q['hi']:.2f}"
        if s:prices+=f"｜SOXX {s['lo']:.2f}–{s['hi']:.2f}"
    lines=[lead,action,info,prices]
    if detail:lines.append(detail)
    # Only one relevant backtest fact; price movement is not option win rate.
    if pre and tier==5:
        lines.append("回测：十年35/43天振幅≥2%（81%）。")
    elif pre and tier==4:
        lines.append("回测：十年15/31天振幅≥2%（48%）。")
    elif pre and tier==3:
        lines.append("三星仅观察，不套用五星概率。")
    elif "深度虚值双买" in action:
        hits={5:"27/42（64%）",15:"23/42（55%）",30:"21/42（50%）"}
        lines.append(f"回测：从该时点起60分钟任一方向≥1%：{hits[stage]}；非期权胜率。")
    elif "单买" in action and tier==5 and stage in (15,30):
        n={15:"48/126（38%）",30:"58/167（35%）"}
        lines.append(f"回测：全部VIX>25日双突破，先走同向1%且未先反向0.5%：{n[stage]}。")
    elif "单买" in action and tier==4:
        lines.append("回测：四星日振幅≥2%为15/31（48%），非方向胜率。")
    if core and pre:
        lines.append(f"[事件来源]({core[0][1]})｜公布数值与预期需核对。")
    if ctx["errors"] or ctx["sec_ok"]<len(SEC_TICKERS):
        lines.append("部分事件源缺失，勿据此认定无其他事件。")
    if "候选" in action or "备选" in action:
        lines.append("仅观察，非下单信号；0DTE可能全损。")
    return "\n".join(lines)

def safenum(v):
    return f"{v:.2f}"

def event_self_test():
    assert event_tier(1.0,25.01,True)==5
    assert event_tier(-1.0,25,True)==4
    assert event_tier(1.2,20,True)==4
    assert event_tier(.7,20,True)==3
    assert event_tier(.2,26,True)==3
    assert event_tier(1.2,19.9,True)==1
    assert event_tier(2,40,False)==0
    assert event_tier(2,None,True)==0
    ct=pd.Timestamp("2026-12-23 09:45",tz=NY)
    assert pending_macro([("14:00 ET FOMC决议","x")],ct)
    assert not pending_macro([("08:30 AM ET CPI通胀","x")],ct)
    assert pending_macro([("10:00 AM ET CPI通胀","x")],ct)
    q=dict(prior=100,opening=101.2,gap=1.2,last=101.1,change=-.1,low=100.9,high=101.4,hi=101.4,lo=101.0)
    ctx=dict(vix=25.5,vix_source="test",macros=[("08:30 ET CPI通胀","https://www.bls.gov/")],chips=[],errors=[],sec_ok=len(SEC_TICKERS))
    msg=strategy_message(ct.date(),ct,15,q,None,None,ctx)
    assert "★★★★★" in msg and "SOXX行情缺失" in msg and len(msg)<350
    bull=dict(prior=100,opening=101.2,gap=1.2,last=101.7,change=.494,low=100.9,high=101.8,hi=101.4,lo=101.0)
    bear=dict(prior=100,opening=101.2,gap=1.2,last=100.7,change=-.494,low=100.6,high=101.4,hi=101.4,lo=101.0)
    low_bull=dict(prior=100,opening=98.8,gap=-1.2,last=99.3,change=.506,low=98.6,high=99.4,hi=99.0,lo=98.6)
    low_bear=dict(prior=100,opening=98.8,gap=-1.2,last=98.3,change=-.506,low=98.2,high=99.0,hi=99.0,lo=98.6)
    for example,label,other in [(bull,"CALL","PUT"),(bear,"PUT","CALL"),(low_bull,"CALL","PUT"),(low_bear,"PUT","CALL")]:
        m=strategy_message(ct.date(),ct,15,example,example,None,ctx)
        assert f"单买 {label} 候选" in m and f"单买 {other} 候选" not in m
        assert "双买" not in m and "失效" in m and len(m)<350
    assert "单买 CALL 候选" not in strategy_message(ct.date(),ct,15,bull,None,None,ctx)
    assert "单买 PUT 候选" not in strategy_message(ct.date(),ct,15,bear,bear,None,ctx,True)
    assert "单买 PUT 候选" not in strategy_message(ct.date(),ct,45,bear,bear,None,ctx)
    assert "单买 CALL 候选" not in strategy_message(ct.date(),ct,5,bull,bull,None,ctx)
    assert "深度虚值双买" in strategy_message(ct.date(),ct,5,q,q,None,ctx)
    assert "深度虚值双买" in strategy_message(ct.date(),ct,15,q,q,None,ctx)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,bull,bull,None,ctx)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,q,None,None,ctx)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,q,q,None,ctx,True)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,45,q,q,None,ctx)
    reached=dict(q,low=99.9)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,reached,q,None,ctx)
    assert "目标已达" in strategy_message(ct.date(),ct,15,reached,q,None,ctx)
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,q,q,None,dict(ctx,vix=24))
    ctx["macros"]=[("14:00 ET FOMC决议","https://www.federalreserve.gov/")]
    msg=strategy_message(ct.date(),ct,15,q,None,None,ctx)
    assert "数据还没到公布时间" in msg and "单买" not in msg
    assert "深度虚值双买" not in strategy_message(ct.date(),ct,15,q,q,None,ctx)
    assert "结束观察" in strategy_message(ct.date(),ct,45,q,None,None,ctx)
    print("Concise Event/VIX self-test passed (synthetic, no Discord send)")

def run_stage(stage,notify=False,requested_date=None,force_context=False):
    """Evaluate one completed window. False indicates unavailable/late data."""
    if notify and (requested_date or force_context):
        raise SystemExit("Preview must not send Discord")
    now=pd.Timestamp.now(tz=NY); today=requested_date or now.date()
    info=session(today)
    if info is None:print("Exchange closed; no gap notification");return True
    op,close,prev,previous_close=info
    pre=stage==0
    cut=op-pd.Timedelta(minutes=5) if pre else op+pd.Timedelta(minutes=stage)
    if cut>close or now<cut:print("Not yet a completed observation window");return False
    if pre and notify and now>=op:
        print("Premarket schedule late: after open, no DC");return False
    delayed=(not pre and now>cut+pd.Timedelta(minutes=15))
    if delayed and notify:
        print("Late scheduled job; no Discord");return False
    try:q=market_retry("QQQ",op,prev,cut,pre=pre)
    except Exception as e:
        print("QQQ market data missing or stale; skip alert",type(e).__name__);return False
    ctx=event_inputs(today,cut,prev,previous_close)
    core=bool(ctx["macros"] or ctx["chips"])
    tier=event_tier(q["gap"],ctx["vix"],core)
    print(f"Event-only gate: core={core}, prev_VIX={ctx['vix']}, gap={q['gap']:+.2f}%, tier={tier}")
    # Event-only: no generic gap alert. A low-tier scheduled core event is an
    # informational premarket alert only. Previous calendar jobs remain untouched.
    eligible=core and (tier>=3 or pre)
    if not eligible and not force_context:
        print("No qualifying event strategy alert; existing calendar unaffected");return True
    s,spy,_=optional_context(op,prev,cut,q["prior"],pre=pre)
    delayed=delayed or (not pre and pd.Timestamp.now(tz=NY)>cut+pd.Timedelta(minutes=15))
    timely=(pd.Timestamp.now(tz=NY)<op if pre else not delayed)
    if notify and eligible and not timely:
        print("Data processing completed past alert deadline; no Discord");return False
    deliver(strategy_message(today,cut,stage,q,s,spy,ctx,delayed),notify and eligible and timely)
    # Long news coverage is available only in manual preview logs; no duplicate DC.
    if force_context:
        deliver(context_message(today,cut,previous_close),False)
    return True

def watch_plan(op,close):
    """Plan the same five observation windows, anchored to NYSE session open."""
    plan=[]
    for stage in WINDOWS:
        cut=op-pd.Timedelta(minutes=5) if stage==0 else op+pd.Timedelta(minutes=stage)
        due=cut if stage==0 else cut+pd.Timedelta(minutes=2)
        deadline=op if stage==0 else cut+pd.Timedelta(minutes=15)
        if due<=close:plan.append((stage,due,deadline))
    return plan

def watch_session(op,close,runner,clock=None,sleep_fn=None):
    """One bounded process: wait for each checkpoint, never replay an old stage.

    A failed/stale window does not prevent the remaining timely windows.
    If a newer observation window is already due, skip any older one.
    """
    clock=clock or (lambda:pd.Timestamp.now(tz=NY))
    sleep_fn=sleep_fn or time.sleep
    plan=watch_plan(op,close)
    errors=[]
    print(f"Opening event watcher ready {clock():%Y-%m-%d %H:%M:%S %Z}; stages "+" / ".join(f"{due:%H:%M}" for _,due,_ in plan),flush=True)
    for i,(stage,due,deadline) in enumerate(plan):
        while clock()<due:
            sleep_fn(min(30,max(0,(due-clock()).total_seconds())))
        now=clock()
        superseded=i+1<len(plan) and now>=plan[i+1][1]
        expired=now>=deadline if stage==0 else now>deadline
        if now.date()!=op.date() or superseded or expired:
            reason="superseded" if superseded else "late"
            print(f"Stage {stage:02d} missed ({reason}), due {due:%H:%M} ET, now {now:%H:%M:%S} ET; no DC",flush=True)
            errors.append(stage)
            continue
        print(f"Stage {stage:02d} start {now:%H:%M:%S} ET",flush=True)
        try:
            if not runner(stage):errors.append(stage)
        except Exception as exc:
            # A Discord timeout has ambiguous delivery. Never retry the stage
            # (including a partial multi-chunk send); continue the next one.
            print(f"Stage {stage:02d} failed: {type(exc).__name__}; no repeat",flush=True)
            errors.append(stage)
    print(f"Opening event watcher finished; missed/failed stages: {errors or 'none'}",flush=True)
    return not errors

def watch_self_test():
    op=pd.Timestamp("2026-12-29 09:30",tz=NY); close=op+pd.Timedelta(hours=6,minutes=30)
    assert [due.strftime("%H:%M") for _,due,_ in watch_plan(op,close)]==["09:25","09:37","09:47","10:02","10:17"]
    def check(start,expected,success,fail_stage=None):
        now=pd.Timestamp(f"2026-12-29 {start}",tz=NY)
        calls=[]
        def clock():return now
        def pause(seconds):
            nonlocal now
            now+=pd.Timedelta(seconds=seconds)
        def runner(stage):
            calls.append(stage)
            if stage==fail_stage:raise RuntimeError("synthetic failed stage")
            return True
        assert watch_session(op,close,runner,clock,pause)==success
        assert calls==expected
    check("08:51",[0,5,15,30,45],True)  # 46-minute GitHub queue delay
    check("09:48",[15,30,45],False)      # stale/superseded stages not replayed
    check("10:31",[],False)             # every window expired
    check("08:05",[0,5,15,30,45],False,5) # no repeated send; remaining stages run
    assert [due.strftime("%H:%M") for _,due,_ in watch_plan(op,op+pd.Timedelta(hours=3,minutes=30))]==["09:25","09:37","09:47","10:02","10:17"]
    summer=pd.Timestamp("2027-07-06 09:30",tz=NY)
    assert watch_plan(summer,summer+pd.Timedelta(hours=6,minutes=30))[0][1].strftime("%H:%M %Z")=="09:25 EDT"
    print("Early opening watcher self-test passed (synthetic clocks, no Discord send)")

def fallback_self_test():
    from unittest.mock import patch
    from urllib.error import HTTPError
    op=pd.Timestamp("2026-12-29 09:30",tz=NY)
    prev=date(2026,12,28)
    cut=op+pd.Timedelta(minutes=5)
    d=pd.DataFrame({k:[100.] for k in ("open","high","low","close")},index=pd.DatetimeIndex([op-pd.Timedelta(days=1)]))
    bars=pd.DataFrame({k:[101.]*5 for k in ("open","high","low","close")},index=pd.date_range(op,periods=5,freq="min"))
    calls=[]
    def fake_chart(sym,interval,span,prepost,host):
        calls.append((host,interval))
        if interval=="1d":return d
        return bars.iloc[:-1] if host==YAHOO_HOSTS[0] else bars
    with patch(__name__+".chart_on_host",side_effect=fake_chart):
        q=market_retry("QQQ",op,prev,cut)
        assert abs(q["gap"]-1)<1e-9 and q["last"]==101
    assert calls==[(YAHOO_HOSTS[0],"1d"),(YAHOO_HOSTS[0],"1m"),(YAHOO_HOSTS[1],"1d"),(YAHOO_HOSTS[1],"1m")]
    def fail_primary(sym,interval,span,prepost,host):
        if host==YAHOO_HOSTS[0]:raise HTTPError("https://"+host,503,"test",{},None)
        return d if interval=="1d" else bars
    with patch(__name__+".chart_on_host",side_effect=fail_primary):
        assert market_retry("QQQ",op,prev,cut)["last"]==101
    with patch(__name__+".chart_on_host",return_value=d),patch(__name__+".time.sleep"):
        try:market_retry("QQQ",op,prev,cut)
        except ValueError:pass
        else:raise AssertionError("stale source must be rejected")
    # Premarket cut must also reject stale minutes and use the alternate host.
    pcut=op-pd.Timedelta(minutes=5)
    good=bars.copy();good.index=pd.date_range(pcut-pd.Timedelta(minutes=5),periods=5,freq="min")
    def fake_pre(sym,interval,span,prepost,host):
        if interval=="1d":return d
        assert prepost
        return good.iloc[:1] if host==YAHOO_HOSTS[0] else good
    with patch(__name__+".chart_on_host",side_effect=fake_pre):
        assert premarket("SOXX",op,prev,pcut,host=YAHOO_HOSTS[1])["at"]==pcut
        assert market_retry("SOXX",op,prev,pcut,pre=True)["at"]==pcut
    print("Yahoo alternate endpoint self-test passed (HTTP failure, incomplete bars, stale premarket; no Discord)")

def main():
    a=argparse.ArgumentParser()
    a.add_argument("--stage",type=int,choices=WINDOWS,default=5)
    a.add_argument("--self-test",action="store_true")
    a.add_argument("--watch",action="store_true",help="wait for all five current-session checkpoints")
    a.add_argument("--notify",action="store_true")
    a.add_argument("--date",type=date.fromisoformat,help="historical preview, never notify")
    a.add_argument("--force-context",action="store_true",help="preview sources on a non-gap date; no notification")
    args=a.parse_args()
    if args.self_test:self_test();event_self_test();watch_self_test();fallback_self_test();return
    if args.watch:
        if args.date or args.force_context:raise SystemExit("Live watcher cannot run historical/force-context preview")
        info=session(pd.Timestamp.now(tz=NY).date())
        if info is None:print("Exchange closed; no gap notification");return
        op,close,_,_=info
        if not watch_session(op,close,lambda stage:run_stage(stage,args.notify)):
            raise SystemExit(1)
    else:
        run_stage(args.stage,args.notify,args.date,args.force_context)

if __name__=="__main__":main()
