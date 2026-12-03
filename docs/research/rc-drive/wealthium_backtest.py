import pandas as pd, numpy as np, sys
W=sys.argv[1]
TICK={"NQ":0.25,"ES":0.25,"RTY":0.1}; TV={"NQ":5.0,"ES":12.5,"RTY":5.0}; COMM=4.5
# name, sym, rs, re, ts, te, confirm, maxent, be_trig, be_off, target, sl, side, skip weekdays(0=Mon)
P=[("NQ Evening","NQ","20:00","20:30","22:00","23:30",True,2,10,5,20,100,"both",[]),
   ("NQ Europe (long)","NQ","02:05","02:10","02:10","03:00",False,1,40,10,10,120,"long",[]),
   ("ES Europe (long)","ES","02:05","02:10","02:10","02:30",False,1,40,10,5,82,"long",[]),
   ("NQ Early (no Tue)","NQ","09:30","09:35","09:35","10:30",False,5,40,10,15,240,"both",[1]),
   ("NQ Later (no Thu)","NQ","09:45","10:45","10:45","16:00",False,1,40,10,18,155,"both",[3]),
   ("ES Early (no Mon)","ES","09:30","09:35","09:35","11:00",False,1,15,5,5,40,"both",[0]),
   ("ES Later long (no Mon/Wed)","ES","09:30","11:00","11:00","14:00",False,1,15,5,40,40,"long",[0,2]),
   ("RTY long","RTY","09:30","09:35","09:35","11:00",False,3,15,5,5,50,"long",[])]
def t(s): return pd.Timestamp("2000-01-01 "+s).time()
def run(df,p,mode):
    name,sym,rs,re_,ts,te,conf,maxe,bet,beo,tg,sl,side,skip=p; tk=TICK[sym]; res=[]
    for day,g in df.groupby(df.index.date):
        if pd.Timestamp(day).weekday() in skip or pd.Timestamp(day).weekday()>4: continue
        tt=g.index.time
        r=g[(tt>=t(rs))&(tt<t(re_))]; tr=g[(tt>=t(ts))&(tt<t(te))]
        if len(r)==0 or len(tr)==0: continue
        hi,lo=r.High.max(),r.Low.min(); n=0; pos=None; armed=True
        rows=list(tr.itertuples())
        for i,b in enumerate(rows):
            if pos is None:
                if n>=maxe: break
                d=None
                if conf:
                    if b.Close>hi and side!="short": d=1
                    elif b.Close<lo and side!="long": d=-1
                    if d and i+1<len(rows): pos=dict(d=d,e=rows[i+1].Open,s=None); n+=1; entrybar_c=True; continue
                    d=None; continue
                if b.High>hi+tk*0.5 and side!="short": d=1; e=max(hi+tk,b.Open)
                elif b.Low<lo-tk*0.5 and side!="long": d=-1; e=min(lo-tk,b.Open)
                if not d: continue
                pos=dict(d=d,e=e); n+=1; entrybar=True
            else: entrybar=False
            if conf: entrybar=False
            d,e=pos["d"],pos["e"]
            stop=pos.get("stop",e-d*sl*tk); tgt=e+d*tg*tk
            fav=(b.High-e)*d if d==1 else (e-b.Low); adv=(e-b.Low) if d==1 else (b.High-e)
            hitT=fav>=tg*tk-1e-9; hitS=(b.Low<=stop) if d==1 else (b.High>=stop)
            if entrybar and not (b.Open>hi if d==1 else b.Open<lo):
                hitS=(b.Close<=stop) if d==1 else (b.Close>=stop)
                if hitS: hitT=False
            if hitT and hitS: win = (mode=="opt")
            elif hitT: win=True
            elif hitS: win=False
            else:
                if fav>=bet*tk: pos["stop"]=e+d*beo*tk
                if i==len(rows)-1:
                    res.append(dict(day=day,pnl=(b.Close-e)*d/tk*TV[sym]-COMM,kind="time")); pos=None
                continue
            if win: res.append(dict(day=day,pnl=tg*TV[sym]-COMM,kind="tgt"))
            else: res.append(dict(day=day,pnl=(stop-e)*d/tk*TV[sym]-TV[sym]-COMM,kind="stop"))
            pos=None
        else:
            pass
    return pd.DataFrame(res)
for iv in ["1m","5m"]:
    print(f"\n### {iv} bars")
    print(f"{'strategy':28s} {'days':>4s} {'trades':>6s} {'win%':>5s} {'need%':>5s} {'avgW':>6s} {'avgL':>7s} {'net$ (cons/opt)':>16s} {'worst':>7s}")
    for p in P:
        df=pd.read_csv(f"{W}/{p[1]}_{iv}.csv",index_col=0,parse_dates=True); df.index=pd.to_datetime(df.index,utc=True).tz_convert("America/New_York")
        out=[]
        for mode in ["cons","opt"]:
            out.append(run(df,p,mode))
        c,o=out
        if len(c)==0: print(p[0],"no trades"); continue
        w=c[c.pnl>0]; l=c[c.pnl<=0]
        need=(p[11]*TV[p[1]]+COMM)/((p[10]+p[11])*TV[p[1]])*100
        print(f"{p[0]:28s} {c.day.nunique():4d} {len(c):6d} {len(w)/len(c)*100:5.0f} {need:5.0f} {w.pnl.mean() if len(w) else 0:6.0f} {l.pnl.mean() if len(l) else 0:7.0f} {c.pnl.sum():8.0f}/{o.pnl.sum():<7.0f} {c.pnl.min():7.0f}")
        c.assign(strategy=p[0]).to_csv(f"{W}/res_{iv}_{p[0].split()[0]}_{p[0].split()[1]}.csv",index=False)
