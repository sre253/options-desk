import json,re,sys,pandas as pd,numpy as np
S=sys.argv[1]; MD=S+"/md/"
FILE={"SPX":"GSPC","SPXW":"GSPC","RUT":"RUT","QQQ":"QQQ","SPY":"SPY","IWM":"IWM"}
def rma_atr(d,n=14):
    tr=pd.concat([d.High-d.Low,(d.High-d.Close.shift()).abs(),(d.Low-d.Close.shift()).abs()],axis=1).max(axis=1)
    a=pd.Series(np.nan,index=d.index); a.iloc[n]=tr.iloc[1:n+1].mean()
    for i in range(n+1,len(tr)): a.iloc[i]=(a.iloc[i-1]*(n-1)+tr.iloc[i])/n
    return a
D={};I={}
for u,f in FILE.items():
    d=pd.read_csv(MD+f+"_long.csv",index_col=0,parse_dates=True); d["ATR"]=rma_atr(d); D[u]=d
    h=pd.read_csv(MD+f+"_60m.csv",index_col=0); h.index=pd.to_datetime(h.index,utc=True)
    m=pd.read_csv(MD+f+"_5m.csv",index_col=0); m.index=pd.to_datetime(m.index,utc=True)
    I[u]=(h,m)
pat=re.compile(r'sell\s+(spxw?|spy|qqq|iwm|rut)\s*(\d{3,5}(?:\.\d)?)\s*([cp])\b.{0,12}?buy\s*(?:spxw?|spy|qqq|iwm|rut)?\s*(\d{3,5}(?:\.\d)?)\s*([cp])',re.I|re.S)
cr=re.compile(r'collect\s*\$?\s*(\d+(?:\.\d+)?)(?:\s*(?:to|-)\s*\$?(\d+(?:\.\d+)?))?',re.I)
ex=re.compile(r'for\s+(today|tomorrow|tmrw|\d{1,2}/\d{1,2}|mon\w*|tue\w*|wed\w*|thu\w*|fri\w*)',re.I)
days=D["SPX"].index
def next_td(t):
    nx=days[days>t]; return nx[0] if len(nx) else None
trades=[];seen=set()
for ch in ["rc_options_premium","2k_challenge_alerts"]:
  for l in open(f"{S}/export-aug-data/export-aug/{ch}/messages.jsonl"):
    m=json.loads(l); t=m.get("text") or ""
    for g in pat.finditer(t):
        u=g.group(1).upper(); u="SPX" if u=="SPXW" else u
        k1,ty,k2=float(g.group(2)),g.group(3).upper(),float(g.group(4))
        tail=t[g.end():g.end()+120]; c=cr.search(tail); e=ex.search(t[g.start():g.end()+160])
        if not c: continue
        credit=float(c.group(1))
        if c.group(2): credit=(credit+float(c.group(2)))/2
        if credit<25: credit*=100
        ts=pd.Timestamp(m["date"]).tz_convert("America/New_York")
        cal=pd.Timestamp(ts.date())
        sess=cal if (ts.hour*60+ts.minute)<16*60 else next_td(cal)
        if sess is not None and sess not in days: sess=next_td(sess)
        es=(e.group(1).lower() if e else "today")
        if es=="today": expd=sess
        elif es in("tomorrow","tmrw"): expd=next_td(cal)
        elif "/" in es:
            mo,dd=map(int,es.split("/")); expd=pd.Timestamp(2026,mo,dd)
        else:
            wd=["mon","tue","wed","thu","fri"].index(es[:3]); x=sess
            while x is not None and x.weekday()!=wd: x=next_td(x)
            expd=x
        key=(u,k1,k2,ty,credit,str(expd)[:10],str(cal)[:10])
        if key in seen: continue
        seen.add(key)
        trades.append(dict(ch=ch[:2],id=m["id"],ts=str(ts),u=u,short=k1,long=k2,type=ty,credit=credit,exp=str(expd)[:10] if expd is not None else None,sess=str(sess)[:10] if sess is not None else None,text=t[:200]))
out=[]
for tr in trades:
    u=tr["u"]; d=D[u]
    if not tr["sess"] or not tr["exp"]: continue
    sess=pd.Timestamp(tr["sess"]); expd=pd.Timestamp(tr["exp"])
    if expd not in d.index or sess not in d.index: continue
    prev=d[d.index<sess].iloc[-1]; base=prev.Close; atr=prev.ATR
    ts=pd.Timestamp(tr["ts"]).tz_convert("UTC")
    h,mm=I[u]
    rth=ts.tz_convert("America/New_York"); inrth=(pd.Timestamp(tr["sess"]).date()==rth.date()) and (9*60+30<=rth.hour*60+rth.minute<16*60)
    src=mm if ts>=mm.index[0] else h
    sday=src[(src.index.tz_convert("America/New_York").normalize().tz_localize(None)==sess)]
    if inrth:
        sofar=sday[sday.index<=ts]
        if len(sofar)==0: continue
        px=sofar.Close.iloc[-1]; hi=sofar.High.max(); lo=sofar.Low.min()
    else:
        px=sday.Open.iloc[0] if len(sday) else d.loc[sess].Open; hi=lo=px  # overnight: use next open
    width=abs(tr["long"]-tr["short"]); call=tr["type"]=="C"
    if (call and tr["long"]<tr["short"]) or ((not call) and tr["long"]>tr["short"]): continue  # not a credit spread
    cl=d.loc[expd].Close
    intr=max(0,cl-tr["short"]) if call else max(0,tr["short"]-cl)
    pnl=tr["credit"]-100*min(width,intr)
    # breach of short strike between entry and expiry (hourly/5m highs)
    w=src[(src.index>ts)&(src.index.tz_convert("America/New_York").normalize().tz_localize(None)<=expd)]
    dayhi=d.loc[sess:expd].High.max(); daylo=d.loc[sess:expd].Low.min()
    touched=(w.High.max()>=tr["short"]) if call else (w.Low.min()<=tr["short"])
    R8=base+atr; S8=base-atr
    tr.update(base=round(base,2),atr=round(atr,2),R8=round(R8,2),S8=round(S8,2),px=round(px,2),rth=bool(inrth),
              z_px=round((px-base)/atr,2),z_hi=round((hi-base)/atr,2),z_lo=round((lo-base)/atr,2),
              z_short=round((tr["short"]-base)/atr,2),otm_atr=round(((tr["short"]-px) if call else (px-tr["short"]))/atr,2),
              width=width,close_exp=round(cl,2),pnl_exp=round(pnl,0),maxloss=100*width-tr["credit"],touched=bool(touched),
              ret_on_risk=round(tr["credit"]/(100*width-tr["credit"]),3) if 100*width>tr["credit"] else None)
    out.append(tr)
json.dump(out,open(S+"/levels/trades_matched.json","w"),indent=0)
print("parsed",len(trades),"matched",len(out))
