import json,re,sys,pandas as pd,numpy as np
S=sys.argv[1]; A="/Users/srinum/Documents/Personal_Projects/rc-archive/"
b=pd.read_csv(S+"/spy_1m_2026.csv"); b["t"]=pd.to_datetime(b.t,utc=True).dt.tz_convert("America/New_York"); b=b.set_index("t")
b["d"]=b.index.date
D=[];days=sorted(set(b.d))
for i,d in enumerate(days):
    g=b[b.d==d].between_time("09:30","15:59"); pm=b[b.d==d].between_time("04:00","09:25")
    if len(g)<300 or i==0: continue
    pg=b[b.d==days[i-1]].between_time("09:30","15:59")
    if len(pg)<300: continue
    o=g.o.iloc[0]; p10=g[g.index.time<=pd.Timestamp("09:39").time()].c.iloc[-1]; p11=g[g.index.time<=pd.Timestamp("10:59").time()].c.iloc[-1]
    pmlast=pm.c.iloc[-1] if len(pm) else o
    st="above" if pmlast>pg.h.max() else ("below" if pmlast<pg.l.min() else "inside")
    D.append(dict(d=d,first=p10-o,next=p11-p10,state=st))
D=pd.DataFrame(D).set_index("d")
print("days",len(D),"| first 10 min reverses by 11:00:",f"{(np.sign(D['first'])!=np.sign(D['next'])).mean():.0%}")
for st,lab,cond in [("above","premarket above prior-day high (= 'bull trap'): lower at 11:00 than 9:40",lambda x:x<0),("below","premarket below prior-day low (= 'bear trap'): higher at 11:00",lambda x:x>0)]:
    g=D[D.state==st]; print(f"  {lab}: {cond(g.next).mean():.0%} of {len(g)} days")
H=json.load(open(A+"channels_full_history.json")); calls={}
for ch in ["rc","2k"]:
    for x in H[ch]:
        t=x.get("text") or ""
        if not x["date"].startswith("2026"): continue
        if re.search(r"\bspx\b|\bspy\b|all indices|\bes\b",t,re.I) and re.search(r"(bull|bear)\s*trap",t,re.I):
            ts=pd.Timestamp(x["date"]).tz_convert("America/New_York")
            if ts.hour*60+ts.minute>=9*60+30 or ts.hour<6: continue   # only BEFORE the open = real predictions
            k="bull" if re.search(r"bull\s*trap",t,re.I) and not re.search(r"bear\s*trap",t,re.I) else ("bear" if not re.search(r"bull\s*trap",t,re.I) else "both")
            calls.setdefault(ts.date(),(k,ts.strftime("%H:%M"),t[:80].replace("\n"," ")))
ok=n=0
for d,(k,tm,t) in sorted(calls.items()):
    if d not in D.index or k=="both": print("  skip",d,k,t); continue
    r=D.loc[d]; right=(r.next<0) if k=="bull" else (r.next>0); n+=1; ok+=right
    print(f"  {d} {tm} {k}-trap | premarket {r.state} | 9:30-9:40 {r['first']*10:+.0f} | 9:40-11:00 {r.next*10:+.0f} SPX pts -> {'right' if right else 'wrong'} | {t}")
print(f"pre-open trap calls right: {ok}/{n}")
