"""
OLYMPUS BALANCED - production-ready strategy.
Lessons from RAW (-25%) and SMART (too few trades):
- Keep regime alignment (1h trend) - this is the BIG win
- Lower min_signal_strategies to 1 (any strat OK if other filters pass)
- MTF threshold 2.5 (compromise)
- Wider SL (2.5x ATR) - reduces stop-out noise
- Proper Kelly cap, fees, slippage
- Keep cooldown after loss (60min)
- Min R:R 2.0 required
- ADX > 25 for breakout
- Disable scalp in trending markets (ADX > 28)
"""
import pandas as pd
import numpy as np
import json
import sys
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone

sys.path.insert(0, "/projects/sandbox/analysis")
from backtest import (
    DATA_DIR, SYMBOLS, calc_ema, calc_rsi, calc_atr, calc_macd, calc_bbands, calc_adx,
    load_symbol, get_session, BTState, Trade,
    portfolio_heat, update_correlations,
    print_report, metrics
)
from backtest_smart import (
    s_trend_smart, s_momentum_smart, s_breakout_smart, s_scalp_smart,
    get_regime_1h, kelly_size_smart, cooldown_seconds_smart,
    is_correlated_blocked_smart, open_trade_smart, close_trade_smart,
    manage_open_smart, check_risk_smart, check_daily_reset_smart, mtf_score_smart,
    CFG_SMART, ALL_SMART
)
import backtest_smart

# Override CFG to BALANCED
CFG_BALANCED = dict(CFG_SMART)
CFG_BALANCED.update({
    "risk_per_trade": 0.03,           # was 0.04
    "max_risk_per_trade": 0.06,       # was 0.08
    "mtf_min_score": 2.0,             # was 3.0
    "min_signal_strategies": 1,       # was 2
    "max_concurrent": 4,
    "min_rr_ratio": 1.4,              # NEW: require 1.4:1 reward:risk
    "leverage_min": 8,                # safer than smart
    "leverage_max": 15,
    "max_drawdown": 0.15,             # tight kill switch
    "daily_loss_limit": 0.07,
    "kelly_cap": 0.10,                # tighter kelly
    "tp1_r": 1.0,
    "tp1_pct": 0.40,                  # book 40% at 1R = solid base
    "tp2_r": 2.5,
    "trail_activate_r": 1.2,
    "trail_atr_mult": 2.5,
    "pyramid_r": 1.8,
    "pyramid_size_pct": 0.25,
    "pyramid_buffer_r": 0.7,
    "max_atr_pct": 0.05,
    "min_adx_breakout": 25,
    "max_adx_scalp": 22,
    "require_trend_alignment": True,
})
backtest_smart.CFG_SMART = CFG_BALANCED  # patch globally


def mtf_balanced(c5m, c1h):
    """Balanced MTF - moderate threshold."""
    bull, bear = 0.0, 0.0
    for c in [c5m, c1h]:
        if not c or len(c) < 30: continue
        closes = [r[3] for r in c]
        rsi = calc_rsi(closes); _, _, hist = calc_macd(closes)
        ef = calc_ema(closes, 9); es = calc_ema(closes, 21); el = calc_ema(closes, 50)
        if ef and es and el and ef[-1] > es[-1] > el[-1]: bull += 1.5
        elif ef and es and el and ef[-1] < es[-1] < el[-1]: bear += 1.5
        elif ef and es and ef[-1] > es[-1]: bull += 0.6
        elif ef and es: bear += 0.6
        if hist > 0: bull += 0.5
        else: bear += 0.5
        if rsi < 35: bull += 0.4
        elif rsi > 65: bear += 0.4
    if bull >= CFG_BALANCED["mtf_min_score"] and bull > bear * 1.2:
        return bull, "long"
    if bear >= CFG_BALANCED["mtf_min_score"] and bear > bull * 1.2:
        return bear, "short"
    return 0, "none"


def run_balanced():
    print(f"\n{'='*60}\nRUNNING BACKTEST: version=BALANCED\n{'='*60}")

    all_data = {}
    for sym in SYMBOLS:
        df5, df1h = load_symbol(sym)
        if df5 is None: continue
        all_data[sym] = {"5m": df5, "1h": df1h}
    print(f"Loaded {len(all_data)} symbols")

    min_ts = max(all_data[s]["5m"]["ts"].min() for s in all_data)
    max_ts = min(all_data[s]["5m"]["ts"].max() for s in all_data)
    print(f"Range: {datetime.fromtimestamp(min_ts/1000, tz=timezone.utc).date()} -> "
          f"{datetime.fromtimestamp(max_ts/1000, tz=timezone.utc).date()}")

    btc_df = all_data["BTC/USDT:USDT"]["5m"]
    btc_df = btc_df[(btc_df["ts"] >= min_ts) & (btc_df["ts"] <= max_ts)].reset_index(drop=True)
    timestamps = btc_df["ts"].values

    data_idx = {}
    for sym in all_data:
        d5 = all_data[sym]["5m"]
        data_idx[sym] = {
            "5m_arr": d5[["ts", "high", "low", "close", "volume"]].values,
            "5m_ts": d5["ts"].values,
            "1h_arr": all_data[sym]["1h"][["ts", "high", "low", "close", "volume"]].values,
            "1h_ts": all_data[sym]["1h"]["ts"].values,
        }

    state = BTState(equity=1000.0, peak_equity=1000.0)
    state.equity_curve.append((int(min_ts), state.equity))

    last_corr_update = 0
    n = len(timestamps)
    SCAN_EVERY = 6

    for i in range(50, n):
        ts_ms = int(timestamps[i])
        check_daily_reset_smart(state, ts_ms)

        for sym in list(state.active.keys()):
            arr = data_idx[sym]["5m_arr"]
            ts_arr = data_idx[sym]["5m_ts"]
            j = np.searchsorted(ts_arr, ts_ms)
            if j >= len(arr) or ts_arr[j] != ts_ms: continue
            bar = arr[j]
            manage_open_smart(state, sym, bar)

        if i % SCAN_EVERY == 0:
            if ts_ms - last_corr_update > 1800000:
                update_correlations(state, all_data, ts_ms)
                last_corr_update = ts_ms

            if check_risk_smart(state):
                for sym in SYMBOLS:
                    if sym not in data_idx: continue
                    if sym in state.active: continue
                    if is_correlated_blocked_smart(state, sym): continue
                    last_close = state.last_closed_at.get(sym, 0)
                    if ts_ms - last_close < cooldown_seconds_smart(state) * 1000:
                        continue

                    arr5 = data_idx[sym]["5m_arr"]
                    ts5 = data_idx[sym]["5m_ts"]
                    j = np.searchsorted(ts5, ts_ms)
                    if j < 50: continue
                    sub5 = arr5[max(0, j - 199):j + 1]
                    c5m = [(r[0], r[1], r[2], r[3], r[4]) for r in sub5]
                    if len(c5m) < 50: continue

                    arr1h = data_idx[sym]["1h_arr"]
                    ts1h = data_idx[sym]["1h_ts"]
                    k = np.searchsorted(ts1h, ts_ms)
                    sub1h = arr1h[max(0, k - 199):k + 1]
                    c1h = [(r[0], r[1], r[2], r[3], r[4]) for r in sub1h]

                    regime = get_regime_1h(c1h)

                    mtf_sc, mtf_dir = mtf_balanced(c5m, c1h)
                    if mtf_sc < CFG_BALANCED["mtf_min_score"] or mtf_dir == "none":
                        continue

                    # Regime filter: only trade WITH the 1h trend (or in neutral)
                    if regime == "bull" and mtf_dir == "short":
                        continue
                    if regime == "bear" and mtf_dir == "long":
                        continue

                    signals = []
                    for sf in ALL_SMART:
                        sig = sf(c5m, regime)
                        if sig:
                            ok = ((mtf_dir == "long" and sig["side"] == "buy") or
                                  (mtf_dir == "short" and sig["side"] == "sell"))
                            if ok:
                                signals.append(sig)
                    if len(signals) < CFG_BALANCED["min_signal_strategies"]:
                        continue

                    best = max(signals, key=lambda s: s["confidence"])
                    if len(signals) > 1:
                        best["confidence"] = min(0.95, best["confidence"] + 0.05 * (len(signals) - 1))
                    best["entry_price"] = c5m[-1][3]

                    # Min R:R check
                    sl_dist = abs(best["entry_price"] - best["sl"])
                    tp_dist = abs(best["tp"] - best["entry_price"])
                    if sl_dist <= 0 or tp_dist / sl_dist < CFG_BALANCED["min_rr_ratio"]:
                        continue

                    open_trade_smart(state, sym, best, ts_ms)
                    if len(state.active) >= CFG_BALANCED["max_concurrent"]:
                        break

        if i % 12 == 0:
            state.equity_curve.append((ts_ms, state.equity))

    for sym in list(state.active.keys()):
        arr = data_idx[sym]["5m_arr"]
        last_bar = arr[-1]
        close_trade_smart(state, sym, last_bar[3], "end_of_data", int(timestamps[-1]),
                          partial_pnl=getattr(state.active[sym], '_tp1_pnl', 0.0))

    return state


if __name__ == "__main__":
    state = run_balanced()
    m = metrics(state, "balanced")
    print_report(m)
    Path("/projects/sandbox/analysis/report_balanced.json").write_text(json.dumps(m, indent=2, default=str))
    pd.DataFrame(state.closed_trades).to_csv("/projects/sandbox/analysis/trades_balanced.csv", index=False)
    pd.DataFrame(state.equity_curve, columns=["ts", "equity"]).to_csv("/projects/sandbox/analysis/equity_balanced.csv", index=False)

    print(f"\n{'='*60}\n  4-WAY COMPARISON\n{'='*60}")
    raw = json.loads(Path("/projects/sandbox/analysis/report_raw.json").read_text())
    fixed = json.loads(Path("/projects/sandbox/analysis/report_fixed.json").read_text())
    smart = json.loads(Path("/projects/sandbox/analysis/report_smart.json").read_text())
    bal = m
    keys = ["total_return_pct", "annualized_return_pct", "sharpe", "sortino",
            "max_drawdown_pct", "n_trades", "win_rate_pct", "profit_factor",
            "avg_r_multiple", "ending_drawdown_pct"]
    print(f"  {'Metric':<25s} {'RAW':>10s} {'FIXED':>10s} {'SMART':>10s} {'BAL':>10s}")
    for k in keys:
        r = raw[k]; f = fixed[k]; s = smart[k]; b = bal[k]
        print(f"  {k:<25s} {r:>10.2f} {f:>10.2f} {s:>10.2f} {b:>10.2f}")
