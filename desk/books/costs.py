"""Per-contract cost table for simulated fills.
UNVERIFIED: https://www.schwab.com/pricing returned an authorization error when fetched, so the
brief's starting values are kept: $0.65 per contract commission; $0.60 per contract exchange/index
fee on SPX/SPXW, none on XSP; NDX/NDXP $0.75 and RUT/RUTW $0.18 per contract."""

COMMISSION_PER_CONTRACT = 0.65
INDEX_FEE_PER_CONTRACT = {"SPX": 0.60, "SPXW": 0.60, "XSP": 0.0,
                           "NDX": 0.75, "NDXP": 0.75, "RUT": 0.18, "RUTW": 0.18}


def commission(root: str, contracts: int, legs: int) -> float:
    per = COMMISSION_PER_CONTRACT + INDEX_FEE_PER_CONTRACT.get(root.upper(), 0.0)
    return round(contracts * legs * per, 2)
