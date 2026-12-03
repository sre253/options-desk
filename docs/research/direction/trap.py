import pandas as pd, numpy as np, json, re
A="/Users/srinum/Documents/Personal_Projects/rc-archive/"
m=pd.read_csv(A+"md/GSPC_5m.csv",index_col=0); m.index=pd.to_datetime(m.index,utc=True).tz_convert("America/New_York")
m["d"]=m.index.date
dl=pd.read_csv(A+"md/GSPC_long.csv",index_col=0,parse_dates=True)
D=[]
for d,g in m.groupby("d"):
    g=g.between_time("09:30","15:55")
    if len(g)<70: continue
    o=g.Open.iloc[0]
    p10=g.Close.iloc[1]   # 9:40
    p90=g[g.index.time<=pd.Timestamp("11:00").time()].Close.iloc[-1]
    prev=dl[dl.index<pd.Timestamp(d)].iloc[-1]
    D.append(dict(d=d,o=o,first=p10-o,next=p90-p10,gap=o-prev.Close,above_hi=o>prev.High,below_lo=o<prev.Low,rest=g.Close.iloc[-1]-p10))
D=pd.DataFrame(D).set_index("d")
D["reverse"]=np.sign(D["first"])!=np.sign(D["next"])
print("days",len(D)," first 10 min direction reverses by 11:00:",f"{D.reverse.mean():.0%}")
print("open above prior-day high (his 'top overhang'/bull trap):",D.above_hi.sum(),"days; SPX lower at 11:00 than 9:40:",f"{(D[D.above_hi].next<0).mean():.0%}")
print("open below prior-day low (bear trap):",D.below_lo.sum(),"days; higher at 11:00:",f"{(D[D.below_lo].next>0).mean():.0%}")
print("gap up (any):",(D.gap>0).sum(),"days; lower at 11:00 than 9:40:",f"{(D[D.gap>0].next<0).mean():.0%}", "| gap down:",(D.gap<0).sum(),"higher at 11:00:",f"{(D[D.gap<0].next>0).mean():.0%}")
# his trap calls
h=json.load(open(A+"channels_full_history.json"))
calls={}
for ch in ["rc","2k","optiont1"]:
    for x in h[ch]:
        t=x.get("text") or ""
        if x["date"]<"2026-09-08": continue
        if re.search(r"spx|spy|all indices|es\b|indices",t,re.I) and re.search(r"(bull|bear)\s*trap",t,re.I):
            ts=pd.Timestamp(x["date"]).tz_convert("America/New_York")
            if ts.hour*60+ts.minute>10*60+15: continue
            k="bull" if re.search(r"bull\s*trap",t,re.I) else "bear"
            calls.setdefault(ts.date(),(k,ts.strftime("%H:%M"),t[:90].replace("\n"," ")))
print("\nHis morning SPX/index trap calls, Sep 8 - Dec 1:")
ok=0;n=0
for d,(k,tm,t) in sorted(calls.items()):
    if d not in D.index: continue
    r=D.loc[d]; right=(r.next<0) if k=="bull" else (r.next>0)
    n+=1; ok+=right
    print(f"  {d} {tm} {k}-trap | open vs prior high: {'above' if r.above_hi else ('below low' if r.below_lo else 'inside')}, gap {r.gap:+.0f} | 9:30-9:40 {r['first']:+.0f} | 9:40-11:00 {r['next']:+.0f} -> {'right' if right else 'wrong'} | {t}")
print(f"  right {ok}/{n}")
