import pandas as pd,numpy as np,sys,warnings; warnings.filterwarnings("ignore")
MD=sys.argv[1]+"/md/"
d=pd.read_csv(MD+"GSPC_long.csv",index_col=0,parse_dates=True)
tr=pd.concat([d.High-d.Low,(d.High-d.Close.shift()).abs(),(d.Low-d.Close.shift()).abs()],axis=1).max(axis=1)
a=pd.Series(np.nan,index=d.index); a.iloc[14]=tr.iloc[1:15].mean()
for i in range(15,len(tr)): a.iloc[i]=(a.iloc[i-1]*13+tr.iloc[i])/14
d["base"]=d.Close.shift(); d["atr"]=a.shift()
h=pd.read_csv(MD+"GSPC_60m_2y.csv",index_col=0); h.index=pd.to_datetime(h.index,utc=True).tz_convert("America/New_York")
h["day"]=h.index.normalize().tz_localize(None)
W=10.0
rows=[];ctrl=[]
for day,g in h.groupby("day"):
    if day not in d.index or np.isnan(d.loc[day,"atr"]): continue
    b,at,cl=d.loc[day,"base"],d.loc[day,"atr"],d.loc[day,"Close"]
    g=g.sort_index()
    for side in ("R","S"):
        lvl=b+at if side=="R" else b-at
        for i,(ts,bar) in enumerate(g.iterrows()):
            hit=bar.High>=lvl if side=="R" else bar.Low<=lvl
            if hit:
                rest=g.iloc[i:]
                adv=((rest.High.max()-lvl) if side=="R" else (lvl-rest.Low.min()))/at
                fin=((cl-lvl) if side=="R" else (lvl-cl))/at   # >0 = closed beyond the level (fade failed)
                rows.append(dict(day=day,side=side,hour=ts.hour+ts.minute/60,early=i<=1,adv=adv,fin=fin,
                                 back_to_base=((cl<b) if side=="R" else (cl>b)),atr=at,
                                 pay={m:min(W,max(0,(cl-(lvl+m*at)) if side=="R" else ((lvl-m*at)-cl))) for m in (0,0.1,0.2,0.3,0.5)}))
                break
    # control: every day, at the 10:30 bar close, sell an ATM call and ATM put
    if len(g)>1:
        p=g.Close.iloc[1]
        ctrl.append(dict(day=day,up=(cl-p)/at,pay_c={m:min(W,max(0,cl-(p+m*at))) for m in (0,0.1,0.2,0.3,0.5)},pay_p={m:min(W,max(0,(p-m*at)-cl)) for m in (0,0.1,0.2,0.3,0.5)}))
r=pd.DataFrame(rows); c=pd.DataFrame(ctrl)
n=d.loc[h.day.min():].shape[0]
print(f"days {len(c)} ({c.day.min().date()}..{c.day.max().date()})")
for side in "RS":
    x=r[r.side==side]; e=x[x.early]
    print(f"\n{side}8 touched: {len(x)} days ({len(x)/len(c):.0%}); in first 2 hours: {len(e)} ({len(e)/len(c):.0%})")
    for lab,y in (("any time",x),("first 2h",e)):
        print(f"  [{lab}] closed back inside the level: {(y.fin<0).mean():.0%} | closed back past base: {y.back_to_base.mean():.0%} | median further run past level {y.adv.median():.2f} ATR, 75th pct {y.adv.quantile(.75):.2f}, 90th {y.adv.quantile(.9):.2f}")
        for m in (0,0.1,0.2,0.3,0.5):
            pay=y.pay.apply(lambda q:q[m])
            print(f"     short strike at level{'+' if side=='R' else '-'}{m} ATR: expires ITM {(pay>0).mean():.0%}, avg payout {pay.mean():.2f} pts of {W:.0f}-wide (fair credit ≈ ${pay.mean()*100:.0f})")
print("\nControl: every day at 10:30 bar close, no level filter")
for m in (0,0.1,0.2,0.3,0.5):
    pc=c.pay_c.apply(lambda q:q[m]); pp=c.pay_p.apply(lambda q:q[m])
    print(f"   call +{m} ATR: ITM {(pc>0).mean():.0%} avg {pc.mean():.2f} | put -{m} ATR: ITM {(pp>0).mean():.0%} avg {pp.mean():.2f}")
r.to_pickle(MD+"../levels/fade.pkl")
