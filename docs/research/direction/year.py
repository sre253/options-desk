import json,re,sys,pandas as pd,numpy as np
S=sys.argv[1]; A="/Users/srinum/Documents/Personal_Projects/rc-archive/"
b=pd.read_csv(S+"/spy_1m_2026.csv"); b["t"]=pd.to_datetime(b.t,utc=True).dt.tz_convert("America/New_York")
b=b.set_index("t"); b=b.between_time("09:30","15:59"); b["d"]=b.index.date
spx=pd.read_csv(A+"md/GSPC_long.csv",index_col=0,parse_dates=True)
# SPX/SPY ratio per day from closes
spyc=b.groupby("d").c.last()
ratio={d:(spx.Close.get(pd.Timestamp(d),np.nan)/v) for d,v in spyc.items()}
rs=pd.Series(ratio).ffill().bfill()
H=json.load(open(A+"channels_full_history.json"))
pat=re.compile(r'sell\s+(spxw?|spy)?\s*\$?(\d{3,5}(?:\.\d)?)\s*([cp])\b.{0,15}?buy\s*(?:spxw?|spy)?\s*\$?(\d{3,5}(?:\.\d)?)\s*([cp])',re.I|re.S)
calls=[];seen={}
for ch in ["rc","2k"]:
    for m in H[ch]:
        if not m["date"].startswith("2026"): continue
        t=m.get("text") or ""
        for g in pat.finditer(t):
            k1=float(g.group(2)); ty=g.group(3).upper(); k2=float(g.group(4))
            u=(g.group(1) or "").upper()
            if not u: u="SPX" if k1>2000 else ("SPY" if 400<k1<1000 and re.search(r'\bspy\b',t,re.I) else "")
            u="SPX" if u.startswith("SPX") else u
            if u not in("SPX","SPY"): continue
            if (ty=="C" and k2<=k1) or (ty=="P" and k2>=k1): continue
            ts=pd.Timestamp(m["date"]).tz_convert("America/New_York")
            key=(u,k1,k2,ty,ts.date())
            if key in seen and abs((ts-seen[key]).total_seconds())<3600: continue
            seen[key]=ts
            calls.append(dict(ts=ts,u=u,type=ty,short=k1,long=k2,ch=ch))
C=pd.DataFrame(calls).sort_values("ts")
print("2026 SPX/SPY credit-spread alerts parsed:",len(C),"| by channel",C.ch.value_counts().to_dict())
rows=[]
days=set(b.d)
for _,r in C.iterrows():
    t=r.ts; d=t.date()
    if d not in days: continue
    mins=t.hour*60+t.minute
    if not(9*60+35<=mins<=15*60+45): continue
    dm=b[b.d==d]; k=rs.get(d,10.0) if r.u=="SPX" else 1.0
    k=k if r.u=="SPX" else 1.0
    sc=rs.get(d,10.0)  # express everything in SPX points
    past=dm[dm.index<t.floor("min")]
    if len(past)<3: continue
    p0=past.c.iloc[-1]; dirn=-1 if r.type=="C" else 1
    def mv(x): return (x-p0)*dirn*sc
    fut=dm[dm.index>=t.floor("min")]
    def fwd(n):
        f=fut[fut.index<t.floor("min")+pd.Timedelta(minutes=n)]
        return mv(f.c.iloc[-1]) if len(f) else np.nan
    def back(n):
        q=dm[dm.index<t.floor("min")-pd.Timedelta(minutes=n)]
        return mv(p0*2-(q.c.iloc[-1] if len(q) else dm.o.iloc[0]))  # signed prior move
    first=None
    fav=(fut.h-p0)*sc if dirn==1 else (p0-fut.l)*sc
    adv=(p0-fut.l)*sc if dirn==1 else (fut.h-p0)*sc
    fi=np.argmax(fav.values>=10) if (fav>=10).any() else None
    ai=np.argmax(adv.values>=10) if (adv>=10).any() else None
    if fi is None and ai is None: first="neither"
    elif ai is None or (fi is not None and fi<ai): first="fav"
    elif fi is None or ai<fi: first="adv"
    else: first="both"
    f60=fut.iloc[:60]
    mfe=((f60.h.max()-p0) if dirn==1 else (p0-f60.l.min()))*sc
    mae=((p0-f60.l.min()) if dirn==1 else (f60.h.max()-p0))*sc
    hi,lo=past.h.max(),past.l.min(); pos=(p0-lo)/(hi-lo) if hi>lo else .5
    rows.append(dict(ts=t,month=t.strftime("%m"),type=r.type,dayopen=mv(p0*2-dm.o.iloc[0]),pre30=back(30),
        pos=pos if dirn==-1 else 1-pos,f5=fwd(5),f15=fwd(15),f30=fwd(30),f60=fwd(60),fclose=mv(dm.c.iloc[-1]),mfe=mfe,mae=mae,first=first))
R=pd.DataFrame(rows); R.to_csv(S+"/year_rows.csv",index=False)
print("in regular hours with price data:",len(R),"| bear calls",(R.type=="C").sum(),"bull puts",(R.type=="P").sum())
print("\nBEFORE the call (+ = price already going his way, - = he is fading):")
print(f"  vs day's open: median {R.dayopen.median():+.1f} SPX pts, fading the day {(R.dayopen<0).mean():.0%}")
print(f"  last 30 min: median {R.pre30.median():+.1f}, fading {(R.pre30<0).mean():.0%}")
print(f"  spot in day's range (1 = at the extreme he fades): median {R.pos.median():.2f}, in outer quarter {(R.pos>=.75).mean():.0%}")
print("\nAFTER the call (+ = his direction):")
for c in ["f5","f15","f30","f60","fclose"]:
    x=R[c].dropna(); se=np.sqrt(.25/len(x))
    print(f"  {c:6s} right {(x>0).mean():.0%} (±{2*se:.0%}), median {x.median():+.1f} pts, mean {x.mean():+.1f}")
print(f"  within 60 min: median best move his way {R.mfe.median():.1f}, median worst against {R.mae.median():.1f}")
print("  first to 10 SPX pts:",R["first"].value_counts(normalize=True).round(2).to_dict())
print("\nBy month (right at 5m / 30m / close, n):")
for mo,g in R.groupby("month"):
    print(f"  {mo}: {(g.f5>0).mean():.0%} / {(g.f30>0).mean():.0%} / {(g.fclose>0).mean():.0%}   n={len(g)}  bear calls {(g.type=='C').mean():.0%}")
print("\nSplit by whether he faded the day's move:")
for lab,g in [("fading the day",R[R.dayopen<0]),("with the day",R[R.dayopen>=0])]:
    print(f"  {lab}: n={len(g)}, right 30m {(g.f30>0).mean():.0%}, right close {(g.fclose>0).mean():.0%}, median to close {g.fclose.median():+.1f}")
# baseline random
rng=np.random.default_rng(1); B=[]; dl=sorted(days)
for _ in range(4000):
    d=dl[rng.integers(len(dl))]; dm=b[b.d==d]
    if len(dm)<300: continue
    i=rng.integers(5,len(dm)-30); p0=dm.c.iloc[i]; dirn=rng.choice([-1,1]); sc=rs.get(d,10.0)
    fut=dm.iloc[i+1:]
    fav=((fut.h-p0) if dirn==1 else (p0-fut.l))*sc; adv=((p0-fut.l) if dirn==1 else (fut.h-p0))*sc
    fi=np.argmax(fav.values>=10) if (fav>=10).any() else None; ai=np.argmax(adv.values>=10) if (adv>=10).any() else None
    first="neither" if fi is None and ai is None else ("fav" if ai is None or (fi is not None and fi<ai) else ("adv" if fi is None or ai<fi else "both"))
    B.append(dict(f5=(fut.c.iloc[4]-p0)*dirn,f30=(fut.c.iloc[29]-p0)*dirn,fclose=(dm.c.iloc[-1]-p0)*dirn,mfe=fav.iloc[:60].max(),first=first))
B=pd.DataFrame(B)
print(f"\nBaseline, random times + coin-flip side: right 5m {(B.f5>0).mean():.0%}, 30m {(B.f30>0).mean():.0%}, close {(B.fclose>0).mean():.0%}; median best move in 60m {B.mfe.median():.1f}")
print("  first to 10 pts:",B["first"].value_counts(normalize=True).round(2).to_dict())
# mechanical fade-the-day rule at HIS times
R["fade_rule_right_close"]=np.nan
