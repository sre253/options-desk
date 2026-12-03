import json,re,sys,collections
S=sys.argv[1]
rows=[]
for c in ["rc_options_premium","2k_challenge_alerts"]:
    base=f"{S}/export-aug-data/export-aug/{c}"
    date={}
    for l in open(base+"/messages.jsonl"):
        m=json.loads(l)
        if m.get("photo"): date[m["photo"]]=(m["date"],m["id"],m.get("text",""))
    for l in open(base+"/ocr.jsonl"):
        d=json.loads(l); t=d["text"]
        if "Base Level" not in t and "Base level" not in t: continue
        mt=re.search(r'^\s*([A-Z0-9!]{2,10}\S*)\s+Base Level[:\s]*([\d.,]+)',t)
        sym=mt.group(1) if mt else None
        bl=float(mt.group(2).replace(",","")) if mt else None
        lv={}
        # tolerant OCR: R/S then digit (5->S,R also 'RE','RQ')
        for k,v in re.findall(r'\b([RS5][1-8QE])\s*:\s*([\d.,]+)',t):
            k=k.replace("5","S",1) if k[0]=="5" else k
            k=k.replace("Q","2").replace("E","6")
            try: lv[k]=float(v.replace(",",""))
            except: pass
        for k in ["PDH","PDL","SR","SS"]:
            mm=re.search(r'\b'+k+r'\s*:\s*([\d.,]+)',t)
            if mm:
                try: lv[k]=float(mm.group(1).replace(",",""))
                except: pass
        dt,mid,cap=date.get(d["path"],(None,None,""))
        rows.append(dict(ch=c,path=d["path"],date=dt,sym=sym,base=bl,**lv))
json.dump(rows,open(f"{S}/levels/tables.json","w"))
print(len(rows))
print(collections.Counter(r["sym"] for r in rows).most_common(30))
