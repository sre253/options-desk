import pandas as pd, numpy as np, sys
A="/Users/srinum/Documents/Personal_Projects/rc-archive/md/"
m=pd.read_csv(A+"GSPC_5m.csv",index_col=0); m.index=pd.to_datetime(m.index,utc=True)
m=m[["Open","High","Low","Close"]]
m["d"]=m.index.tz_convert("America/New_York").date
s=pd.read_csv("/Users/srinum/Documents/Personal_Projects/options-desk/docs/research/r8s8/matched_spreads.csv")
s=s[s.u=="SPX"].copy(); s["t"]=pd.to_datetime(s.ts,utc=True)
s=s[(s.t>=m.index[0])&(s.t<=m.index[-1])]
rows=[]
for _,r in s.iterrows():
    t=r.t; day=t.tz_convert("America/New_York").date()
    dm=m[m.d==day]
    if len(dm)==0: continue
    lt=t.tz_convert("America/New_York"); mins=lt.hour*60+lt.minute
    if not (9*60+35<=mins<15*60+50): continue
    past=dm[dm.index<=t-pd.Timedelta(minutes=5)]   # bars fully closed before alert
    if len(past)<2: continue
    p0=past.Close.iloc[-1]; dirn=-1 if r.type=="C" else 1
    def back(k):
        b=dm[dm.index<=t-pd.Timedelta(minutes=5+k)]
        return (p0-(b.Close.iloc[-1] if len(b) else dm.Open.iloc[0]))*dirn
    fut=dm[dm.index>t-pd.Timedelta(minutes=5)]
    def fwd(k):
        f=fut[fut.index<=t+pd.Timedelta(minutes=k)]
        return (f.Close.iloc[-1]-p0)*dirn if len(f) else np.nan
    f60=fut[fut.index<=t+pd.Timedelta(minutes=60)]
    up=(f60.High.max()-p0); dn=(p0-f60.Low.min())
    mfe,mae=(up,dn) if dirn==1 else (dn,up)
    # first to hit +10 or -10 pts
    first=None
    for _,b in fut.iterrows():
        fav=(b.High-p0) if dirn==1 else (p0-b.Low); adv=(p0-b.Low) if dirn==1 else (b.High-p0)
        if fav>=10 and adv>=10: first="both"; break
        if fav>=10: first="fav"; break
        if adv>=10: first="adv"; break
    hi,lo=past.High.max(),past.Low.min(); pos=(p0-lo)/(hi-lo) if hi>lo else .5
    rows.append(dict(t=t,type=r.type,mins=mins,atr=r.atr,pre30=back(30),pre60=back(60),dayopen=(p0-dm.Open.iloc[0])*dirn,
        pos=pos if dirn==-1 else 1-pos,f5=fwd(5),f15=fwd(15),f30=fwd(30),f60=fwd(60),fclose=(dm.Close.iloc[-1]-p0)*dirn,mfe=mfe,mae=mae,first=first))
R=pd.DataFrame(rows); R.to_csv("dir_rows.csv",index=False)
print("n calls",len(R), "bear calls",(R.type=="C").sum(),"bull puts",(R.type=="P").sum())
print("\nWhat price did BEFORE the call (signed: + = already moving his way, - = he is fading):")
for c in ["pre30","pre60","dayopen"]: print(f"  {c}: median {R[c].median():+.1f} pts, share fading {(R[c]<0).mean():.0%}")
print(f"  position in day's range so far (1 = at the extreme he is fading: high for bear calls): median {R.pos.median():.2f}; share in top/bottom 25%: {(R.pos>=.75).mean():.0%}")
print("\nAfter the call (signed: + = his direction):")
for c in ["f5","f15","f30","f60","fclose"]: print(f"  {c}: right {(R[c]>0).mean():.0%}, median {R[c].median():+.1f} pts, mean {R[c].mean():+.1f}")
print(f"\n  within 60 min: median best move his way {R.mfe.median():.1f} pts, median worst move against {R.mae.median():.1f} pts")
print("  which came first, 10 pts his way or 10 against:", R["first"].value_counts(normalize=True).round(2).to_dict())
# baseline: same for random times in the same days, random direction
rng=np.random.default_rng(0); B=[]
days=sorted(set(m.d))
for _ in range(3000):
    d=days[rng.integers(len(days))]; dm=m[m.d==d]
    if len(dm)<70: continue
    i=rng.integers(1,len(dm)-13); p0=dm.Close.iloc[i]; dirn=rng.choice([-1,1])
    f=dm.iloc[i+1:i+13]; up=f.High.max()-p0; dn=p0-f.Low.min()
    first=None
    for _,b in dm.iloc[i+1:].iterrows():
        fav=(b.High-p0) if dirn==1 else (p0-b.Low); adv=(p0-b.Low) if dirn==1 else (b.High-p0)
        if fav>=10 and adv>=10: first="both";break
        if fav>=10: first="fav";break
        if adv>=10: first="adv";break
    B.append(dict(f60=(f.Close.iloc[-1]-p0)*dirn,mfe=up if dirn==1 else dn,first=first))
B=pd.DataFrame(B)
print("\nBaseline (random times, coin-flip direction):")
print(f"  f60 right {(B.f60>0).mean():.0%}; median best move within 60m {B.mfe.median():.1f} pts")
print("  first 10 pts:",B["first"].value_counts(normalize=True).round(2).to_dict())
# fade-the-last-30-min rule
