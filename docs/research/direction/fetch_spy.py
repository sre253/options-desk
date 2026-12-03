# Fetch SPY 1-min bars Jan 2 - Dec 2 2026 via the desk's own Alpaca client. Never prints credentials.
import csv, sys, time
from desk.config import Settings
from desk.broker.alpaca import AlpacaClient
c = AlpacaClient(Settings())
out = open("/tmp/spy_1m_2026.csv", "w", newline=""); w = csv.writer(out); w.writerow(["t","o","h","l","c"])
tok = None; n = 0; feed = sys.argv[1] if len(sys.argv) > 1 else "sip"
while True:
    p = {"timeframe": "1Min", "start": "2026-01-02T00:00:00Z", "end": "2026-12-02T22:00:00Z",
         "limit": 10000, "adjustment": "split", "feed": feed}
    if tok: p["page_token"] = tok
    d = c._data("/v2/stocks/SPY/bars", p)
    if d is None: print("request failed after", n, "bars"); break
    for b in d.get("bars") or []: w.writerow([b["t"], b["o"], b["h"], b["l"], b["c"]]); n += 1
    tok = d.get("next_page_token")
    if not tok: break
    time.sleep(0.35)
out.close(); print("bars", n, "feed", feed)
