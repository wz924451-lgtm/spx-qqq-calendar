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
WINDOWS=(0,5,15,45)  # 0 = 09:25 premarket, not a regular-session open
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

def chart(sym,interval,span,prepost=False):
    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}?range={span}&interval={interval}&includePrePost={str(prepost).lower()}"
    j=get_json(url)["chart"]
    if j.get("error") or not j.get("result"): raise ValueError("Yahoo chart unavailable")
    x=j["result"][0]
    if x.get("meta",{}).get("symbol")!=sym: raise ValueError("symbol mismatch")
    df=pd.DataFrame(x["indicators"]["quote"][0],index=pd.to_datetime(x["timestamp"],unit="s",utc=True).tz_convert(NY))
    return df[["open","high","low","close"]].sort_index()

def market(sym,op,prev_day,cut):
    daily=chart(sym,"1d","10d")
    pp=daily[daily.index.date==prev_day]
    if len(pp)!=1 or not valid_price(pp.close.iloc[0]): raise ValueError(sym+" prior close missing")
    prior=round(float(pp.close.iloc[0]),2)
    bars=chart(sym,"1m","5d")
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

def premarket(sym,op,prev,cut):
    daily=chart(sym,"1d","10d")
    pp=daily[daily.index.date==prev]
    if len(pp)!=1 or not valid_price(pp.close.iloc[0]): raise ValueError(sym+" prior close missing")
    prior=round(float(pp.close.iloc[0]),2)
    bars=chart(sym,"1m","5d",prepost=True)
    bars=bars[(bars.index.date==op.date()) & (bars.index<cut) & (bars.index>=op.normalize()+pd.Timedelta(hours=4))]
    bars=bars[~bars.index.duplicated(keep=False)].dropna(subset=["close"])
    if bars.empty or not valid_price(bars.close.iloc[-1]) or cut-bars.index[-1]>pd.Timedelta(minutes=3):
        raise ValueError(sym+" premarket price missing or stale")
    price=float(bars.close.iloc[-1])
    return dict(prior=prior,last=price,gap=pct(price,prior),at=bars.index[-1]+pd.Timedelta(minutes=1))

def market_retry(sym,op,prev,cut,pre=False):
    last=None
    for i in range(3):
        try: return (premarket if pre else market)(sym,op,prev,cut)
        except Exception as e:
            last=e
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

def direction(q,s,mins):
    if not gap_band(q["gap"]): return None
    sign=-1 if q["gap"]>0 else 1
    hit=q["low"]<=q["prior"] if sign<0 else q["high"]>=q["prior"]
    if hit: return "目标已触及前收盘（0%），不追反转；警惕二次波动。"
    if s is None: return "SOXX行情不完整，方向未确认；不得把新闻当作入场信号。"
    q_move=q["change"]*sign>0; s_move=s["change"]*sign>0
    q_break=q["last"]<q["lo"] if sign<0 else q["last"]>q["hi"]
    s_break=s["last"]<s["lo"] if sign<0 else s["last"]>s["hi"]
    label="做空回补" if sign<0 else "做多回补"
    if mins==5:
        return f"开盘5分钟区间已形成，观察{label}；等后续已收完的5分钟K线和SOXX同向确认，不在首根K线盲猜。"
    if q_break and s_break and q_move and s_move:
        if mins==45: return f"{label}方向共振（10:15快照）；已到观察截止，不追新仓。若已有观察仓，按事先设定风险退出。"
        return f"{label}候选：QQQ与SOXX当前已收完的5分钟K线均突破各自开盘区间，且相对开盘同向。仅是研究信号，先查价差、事件和风险。"
    if mins==45:
        if not q_move and not s_move: return "10:15两者均未向回补方向走弱/走强：放弃反转观察（拟议时间止损，非已验证期权收益）。"
        return "10:15仍未形成双标的共振，结束新入场观察；不因缺口未补而硬等。"
    if q_break and q_move and s_move: return f"QQQ已突破开盘区间，SOXX同向但尚未突破它自己的区间：仅观察{label}，未完全确认。"
    if q_move and s_move: return f"QQQ/SOXX同向但未双突破开盘区间：等待{label}确认。"
    return "两者未同向确认：不做反转方向判断，防止顺势继续扩张缺口。"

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

def premarket_message(today,cut,q,s):
    high=q["gap"]>0
    title="盘前高开风险：留意砸盘" if high else "盘前低开风险：留意反弹"
    lines=[f"**QQQ / SOXX 盘前预警｜{today}｜{title}｜{gap_band(q['gap'])}**",
           f"目标快照 美东 {cut:%H:%M} / 北京 {cut.tz_convert(BJ):%m/%d %H:%M}（不是正式开盘）",
           f"QQQ 盘前 {q['gap']:+.2f}%｜参考成交价 {q['last']:.2f}（{q['at']:%H:%M} ET分钟结束）｜昨收 {q['prior']:.2f}"]
    if s:
        lines.append(f"SOXX 盘前 {s['gap']:+.2f}%｜参考成交价 {s['last']:.2f}（{s['at']:%H:%M} ET分钟结束）｜昨收 {s['prior']:.2f}")
    else:lines.append("SOXX盘前行情缺失，不能判断共振。")
    lines+=band_history(q["gap"])
    lines.append("以上统计来自09:30正式开盘缺口，而非盘前预测。盘前涨跌可改变，不是进场信号；09:35、09:45、10:15复核实际开盘和SOXX。若实际缺口未达0.7%，不触发开盘监控。")
    lines.append("经济数据/财报/关税只作背景；0DTE时间损耗、价差及跳空延续风险，待正式开盘确认。GitHub或免费行情可能延时，迟于开盘的盘前任务不发DC。")
    return "\n".join(lines)

def core_message(today,cut,mins,q,s,delayed=False):
    high=q["gap"]>0
    title="🔴 高开回补｜偏空观察" if high else "🟢 低开回补｜偏多观察"
    lines=[f"**QQQ / SOXX 跳空监控｜{today}｜{title}｜{gap_band(q['gap'])}**",
           f"快照 美东 {cut:%H:%M} / 北京 {cut.tz_convert(BJ):%m/%d %H:%M}（已完成K线）",
           f"QQQ 缺口 {q['gap']:+.2f}%｜昨收 {q['prior']:.2f}｜开盘 {q['opening']:.2f}｜现参考 {q['last']:.2f}（较开盘 {q['change']:+.2f}%）",
           f"QQQ开盘5分区间 {q['lo']:.2f}–{q['hi']:.2f}｜回补目标0% = {q['prior']:.2f}"]
    if s:
        lines.append(f"SOXX 缺口 {s['gap']:+.2f}%｜昨收 {s['prior']:.2f}｜开盘 {s['opening']:.2f}｜现参考 {s['last']:.2f}（较开盘 {s['change']:+.2f}%）")
        lines.append(f"SOXX开盘5分区间 {s['lo']:.2f}–{s['hi']:.2f}")
    else: lines.append("SOXX行情缺失，未核实共振。")
    lines.append("**方向观察**｜"+("任务/行情延迟，本条仅复盘，不作为实时方向提示。" if delayed else direction(q,s,mins)))
    lines+=band_history(q["gap"])
    if high:
        lines.append(f"风险参考：开盘区间上沿 {q['hi']:.2f} 为反转无效观察位；突破不回落勿硬做空。")
    else:
        lines.append(f"风险参考：开盘区间下沿 {q['lo']:.2f} 为反转无效观察位；跌破不收回勿硬做多。")
    lines.append("样本期2023/12/26–2026/12/23，回补=盘中触及昨收，前高/前低为事后识别。10:15结束新反转入场观察；目标已触及不追；关注下一公布时间。")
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
    assert "仅复盘" in core_message(op.date(),cut,15,q,s,True)
    assert session(date(2026,12,25)) is None
    assert session(date(2026,12,24))[1].hour==13
    assert session(date(2027,3,15))[0].hour==9
    assert all(len(x)<=1800 for x in split_message(("a"*1500+"\n")*5))
    print("QQQ/SOXX gap-watch self-test passed (synthetic, no Discord send)")

def main():
    a=argparse.ArgumentParser()
    a.add_argument("--stage",type=int,choices=WINDOWS,default=5)
    a.add_argument("--self-test",action="store_true")
    a.add_argument("--notify",action="store_true")
    a.add_argument("--date",type=date.fromisoformat,help="historical preview, never notify")
    a.add_argument("--force-context",action="store_true",help="preview sources on a non-gap date; no notification")
    args=a.parse_args()
    if args.self_test: self_test();return
    now=pd.Timestamp.now(tz=NY); today=args.date or now.date()
    info=session(today)
    if info is None:print("Exchange closed; no gap notification");return
    op,close,prev,previous_close=info
    pre=args.stage==0
    cut=op-pd.Timedelta(minutes=5) if pre else op+pd.Timedelta(minutes=args.stage)
    if cut>close or now<cut:print("Not yet a completed observation window");return
    if args.notify and (args.date or args.force_context):raise SystemExit("Preview must not send Discord")
    if pre:
        if args.notify and now>=op:print("Premarket schedule late: after open, no DC");return
        try:q=market_retry("QQQ",op,prev,cut,pre=True)
        except Exception as e:print("QQQ premarket data missing or stale; skip alert",type(e).__name__);return
        if not gap_band(q["gap"]):
            print(f"QQQ premarket {q['gap']:+.2f}% below threshold; no DC")
            if args.force_context:print(context_message(today,cut,previous_close))
            return
        try:s=market_retry("SOXX",op,prev,cut,pre=True)
        except Exception as e:print("SOXX premarket data incomplete",type(e).__name__);s=None
        notify=args.notify and pd.Timestamp.now(tz=NY)<op
        deliver(premarket_message(today,cut,q,s),notify)
        ctx=context_message(today,cut,previous_close)
        deliver(ctx,notify and pd.Timestamp.now(tz=NY)<op)
        return
    # Avoid old scheduled jobs waking hours later: logs only.
    delayed=now>cut+pd.Timedelta(minutes=15)
    try: q=market_retry("QQQ",op,prev,cut)
    except Exception as e:
        print("QQQ market data missing or stale; skip alert",type(e).__name__);return
    if direction(q,None,args.stage) is None:
        print(f"QQQ gap {q['gap']:+.2f}%: below threshold; no Discord alert")
        if args.force_context:print(context_message(today,cut,previous_close))
        return
    try:s=market_retry("SOXX",op,prev,cut)
    except Exception as e:print("SOXX data incomplete",type(e).__name__);s=None
    # Only scheduled, timely, live date runs send. An old preview never sends.
    delayed=delayed or pd.Timestamp.now(tz=NY)>cut+pd.Timedelta(minutes=15)
    deliver(core_message(today,cut,args.stage,q,s,delayed),args.notify and not delayed)
    if args.stage in (5,45) or args.force_context:
        ctx=context_message(today,cut,previous_close)
        deliver(ctx,args.notify and not delayed and pd.Timestamp.now(tz=NY)<=cut+pd.Timedelta(minutes=15))

if __name__=="__main__":main()
