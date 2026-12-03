import json,pandas as pd,numpy as np,sys,warnings; warnings.filterwarnings("ignore")
S=sys.argv[1]
t=pd.DataFrame(json.load(open(S+"/levels/trades_matched.json"))); t=t[t.exp<="2026-12-01"]; t=t[t.credit<=t.width*100]
u=t.sort_values("ts").drop_duplicates(["u","short","long","type","exp"]).copy()
u["call"]=u.type=="C"
u["ext"]=np.where(u.call,u[["z_px","z_hi"]].max(axis=1),-u[["z_px","z_lo"]].min(axis=1))
u["at8"]=u.ext>=0.9; u["win"]=u.pnl_exp>0
u["fav"]=np.where(u.call,u.close_exp<u.px,u.close_exp>u.px)
def summ(g):
    w=g.pnl_exp>0
    return pd.Series(dict(n=len(g),win_exp=round(w.mean(),2),touched=round(g.touched.mean(),2),avg_pnl=round(g.pnl_exp.mean()),total=round(g.pnl_exp.sum()),worst=g.pnl_exp.min()))
print("unique",len(u)); print("ALL",summ(u).to_dict())
u["bucket"]=pd.cut(u.ext,[-9,0,0.5,0.9,1.2,9],labels=["<0","0-0.5","0.5-0.9","0.9-1.2 R8/S8",">1.2"])
for k in ["bucket","u","rth"]: print(u.groupby(k).apply(summ).to_string())
print(u.groupby(u.ts.str[:7]).apply(summ).to_string())
print("faded direction right (entry->expiry):",round(u.fav.mean(),2),"at8:",round(u[u.at8].fav.mean(),2),"not at8:",round(u[~u.at8].fav.mean(),2))
spx=u[u.u=="SPX"]; print("SPX: at8 share",round(spx.at8.mean(),2)); print(spx.groupby("at8").apply(summ).to_string())
m=u[u.text.str.contains(r'\b[RS]8\b',case=False)]
print("text mentions R8/S8:",len(m)); print(m[["ts","u","type","short","long","credit","px","R8","S8","ext","otm_atr","close_exp","pnl_exp"]].to_string())
u.to_pickle(S+"/levels/u.pkl")
