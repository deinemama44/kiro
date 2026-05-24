"""Fetch real Bitget OHLCV data for backtesting (with proper paging)."""
import ccxt
import pandas as pd
import time
from pathlib import Path

OUTDIR = Path("/projects/sandbox/analysis/data")
OUTDIR.mkdir(exist_ok=True)

ex = ccxt.bitget({"options": {"defaultType": "swap"}, "enableRateLimit": True})
ex.load_markets()

SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "XRP/USDT:USDT", "DOGE/USDT:USDT", "AVAX/USDT:USDT",
    "LINK/USDT:USDT", "ADA/USDT:USDT", "DOT/USDT:USDT",
    "NEAR/USDT:USDT", "SUI/USDT:USDT", "PEPE/USDT:USDT",
]

# 5m for trading, 1h for MTF & correlation
PLAN = {"5m": 60, "1h": 60}  # days

def fetch_all(symbol, tf, days):
    tf_ms = ex.parse_timeframe(tf) * 1000
    end_ms = ex.milliseconds()
    since = end_ms - days * 24 * 60 * 60 * 1000
    all_rows = []
    seen_last = -1
    while since < end_ms:
        try:
            batch = ex.fetch_ohlcv(symbol, tf, since=since, limit=500)
        except Exception as e:
            print(f"  err {symbol} {tf}: {e}")
            time.sleep(1)
            continue
        if not batch:
            break
        # Avoid infinite loop if exchange returns same data
        if batch[-1][0] == seen_last:
            break
        seen_last = batch[-1][0]
        all_rows.extend(batch)
        since = batch[-1][0] + tf_ms
        time.sleep(0.15)
    # Deduplicate
    seen = set()
    out = []
    for r in all_rows:
        if r[0] in seen:
            continue
        seen.add(r[0])
        out.append(r)
    return sorted(out, key=lambda r: r[0])

for sym in SYMBOLS:
    sym_safe = sym.replace("/", "_").replace(":", "_")
    for tf, days in PLAN.items():
        out = OUTDIR / f"{sym_safe}__{tf}.csv"
        # Force re-fetch
        rows = fetch_all(sym, tf, days)
        if not rows:
            print(f"  empty {sym} {tf}")
            continue
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        df["dt"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        df.to_csv(out, index=False)
        span_days = (df["ts"].iloc[-1] - df["ts"].iloc[0]) / 1000 / 86400
        print(f"  {sym} {tf}: {len(df)} rows, span={span_days:.1f}d")

print("DONE")
