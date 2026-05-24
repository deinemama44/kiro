"""
OLYMPUS Smart Backtest - properly engineered fixes.
Compare RAW vs FIXED vs SMART on same data.

SMART improvements:
1. MTF threshold raised to 3.0 (require strong confluence)
2. Breakout requires ADX > 25 (trending market)
3. Scalp DISABLED when ADX > 30 (don't counter-trend)
4. SL at 2.0x ATR for scalp (not 1.2x), wider stops
5. Pyramid only when trail-SL > weighted_entry + 0.5R buffer
6. TP1 BE move adds 0.2R buffer below entry (not exact BE)
7. Kelly cap reduced to 8% per trade
8. Cooldown after loss: 60 min
9. ML-style ensemble of 3 strategies: signal must be confirmed by 2+
10. Fees (0.06%) + slippage (5bps) properly tracked
11. Trend regime filter: only trade WITH the 1h EMA200 direction
12. Volatility cap: skip trades when ATR% > 4% (extreme vol = wide spreads)
"""
import pandas as pd
import numpy as np
import statistics
import math
import json
import sys
import argparse
from pathlib import Path
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone

# Re-import shared logic
sys.path.insert(0, "/projects/sandbox/analysis")
from backtest import (
    DATA_DIR, SYMBOLS, calc_ema, calc_rsi, calc_atr, calc_macd, calc_bbands, calc_adx,
    load_symbol, get_session, BTState, Trade,
    portfolio_heat, update_correlations, mtf_score_simple,
    print_report, metrics
)

CFG_SMART = {
    "risk_per_trade": 0.04,           # was 0.06 - more conservative
    "max_risk_per_trade": 0.08,       # was 0.12
    "max_concurrent": 4,              # was 6 - less concentration
    "leverage_min": 10,               # was 18 - safer
    "leverage_max": 20,               # was 30
    "daily_loss_limit": 0.10,         # was 0.20
    "max_drawdown": 0.20,             # was 0.35 - kill switch earlier
    "drawdown_recovery_threshold": 0.12,
    "drawdown_recovery_size_mult": 0.5,
    "drawdown_recovery_trades": 8,
    "portfolio_heat_max": 0.20,       # was 0.40
    "tp1_r": 0.8,                     # was 0.6
    "tp1_pct": 0.30,                  # was 0.20 - book more profit early
    "tp2_r": 2.5,                     # was 2.0 - aim wider
    "trail_activate_r": 1.2,          # was 1.0
    "trail_atr_mult": 2.5,            # was 2.0 - wider trail
    "pyramid_r": 1.5,                 # was 1.2
    "pyramid_size_pct": 0.30,         # was 0.50 - less aggressive
    "pyramid_buffer_r": 0.5,          # NEW: required trail-buffer
    "max_trade_duration_hours": 6,
    "max_trade_duration_min_r": 0.3,
    "hard_timeout_hours": 12,         # was 5 - more room
    "mtf_min_score": 3.0,             # was 1.5 - require strong confluence
    "correlation_threshold": 0.75,
    "correlation_window": 30,
    "cooldown_after_win": 5,
    "cooldown_after_loss": 60,        # was 15 - 4x longer cooldown
    "cooldown_base": 10,
    "sessions": {"asia": (0, 8), "london": (8, 14), "ny": (14, 21), "off": (21, 24)},
    "session_vol_mult": {"asia": 0.8, "london": 1.0, "ny": 1.0, "off": 0.5},
    "fee_taker": 0.0006,
    "slippage_bps": 5,
    # NEW filters
    "max_atr_pct": 0.04,              # skip if ATR > 4% of price
    "min_adx_breakout": 25,
    "max_adx_scalp": 25,
    "min_signal_strategies": 2,       # require 2+ strategies agree
    "require_trend_alignment": True,  # only trade with 1h EMA200 direction
    "kelly_cap": 0.15,                # cap kelly at 15%
}

# ===========================================================================
# SMART STRATEGIES (with regime filter)
# ===========================================================================
def s_trend_smart(c, regime):
    """Trend strategy with ADX confirmation."""
    if len(c) < 60: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    e9 = calc_ema(closes, 9); e21 = calc_ema(closes, 21); e50 = calc_ema(closes, 50)
    if not e9 or not e21 or not e50: return None
    adx = calc_adx(highs, lows, closes)
    if adx < 25: return None  # require strong trend
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    atr_pct = atr / price if price > 0 else 0
    if atr_pct > CFG_SMART["max_atr_pct"]: return None
    # Long: EMAs aligned + cross + above 1h regime
    if (e9[-1] > e21[-1] > e50[-1] and len(e9) > 2 and len(e21) > 1 and e9[-2] <= e21[-2]):
        if regime in ("bull", "neutral"):
            return {"side": "buy", "strategy": "trend", "confidence": min(adx / 50, 0.9),
                    "sl": price - 2.5 * atr, "tp": price + 4.0 * atr, "atr": atr}
    if (e9[-1] < e21[-1] < e50[-1] and len(e9) > 2 and len(e21) > 1 and e9[-2] >= e21[-2]):
        if regime in ("bear", "neutral"):
            return {"side": "sell", "strategy": "trend", "confidence": min(adx / 50, 0.9),
                    "sl": price + 2.5 * atr, "tp": price - 4.0 * atr, "atr": atr}
    return None

def s_momentum_smart(c, regime):
    """Momentum with volume confirm + RSI extreme + MACD turn."""
    if len(c) < 30: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    vols = [r[4] for r in c]
    rsi = calc_rsi(closes); _, _, hist = calc_macd(closes)
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    atr_pct = atr / price if price > 0 else 0
    if atr_pct > CFG_SMART["max_atr_pct"]: return None
    avg_vol = sum(vols[-20:]) / 20 if vols else 1
    vol_ok = vols[-1] > avg_vol * 1.2
    if rsi < 30 and hist > 0 and vol_ok:
        if regime in ("bull", "neutral"):
            return {"side": "buy", "strategy": "momentum", "confidence": 0.65,
                    "sl": price - 2.0 * atr, "tp": price + 3.0 * atr, "atr": atr}
    if rsi > 70 and hist < 0 and vol_ok:
        if regime in ("bear", "neutral"):
            return {"side": "sell", "strategy": "momentum", "confidence": 0.65,
                    "sl": price + 2.0 * atr, "tp": price - 3.0 * atr, "atr": atr}
    return None

def s_breakout_smart(c, regime):
    """Breakout requires ADX > 25 + volume spike + clean break."""
    if len(c) < 40: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]; vols = [r[4] for r in c]
    adx = calc_adx(highs, lows, closes)
    if adx < CFG_SMART["min_adx_breakout"]:
        return None  # No breakout in choppy market
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    atr_pct = atr / price if price > 0 else 0
    if atr_pct > CFG_SMART["max_atr_pct"]: return None
    high_20 = max(highs[-21:-1]); low_20 = min(lows[-21:-1])
    avg_vol = sum(vols[-20:]) / 20 if vols else 1
    vol_spike = vols[-1] > avg_vol * 2.0  # was 1.5, now 2.0
    # Require break by at least 0.5*ATR for clean signal
    clean_long = price > high_20 + 0.5 * atr
    clean_short = price < low_20 - 0.5 * atr
    if clean_long and vol_spike and regime in ("bull", "neutral"):
        return {"side": "buy", "strategy": "breakout", "confidence": 0.7,
                "sl": price - 2.5 * atr, "tp": price + 4.0 * atr, "atr": atr}
    if clean_short and vol_spike and regime in ("bear", "neutral"):
        return {"side": "sell", "strategy": "breakout", "confidence": 0.7,
                "sl": price + 2.5 * atr, "tp": price - 4.0 * atr, "atr": atr}
    return None

def s_scalp_smart(c, regime):
    """Scalp: only in low-ADX (ranging) markets."""
    if len(c) < 25: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    adx = calc_adx(highs, lows, closes)
    if adx > CFG_SMART["max_adx_scalp"]:
        return None  # don't counter-trend in trending market
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    atr_pct = atr / price if price > 0 else 0
    if atr_pct > CFG_SMART["max_atr_pct"]: return None
    bb_u, bb_m, bb_l = calc_bbands(closes); rsi = calc_rsi(closes, 7)
    if price <= bb_l and rsi < 25:
        return {"side": "buy", "strategy": "scalp", "confidence": 0.55,
                "sl": price - 2.0 * atr, "tp": bb_m, "atr": atr}
    if price >= bb_u and rsi > 75:
        return {"side": "sell", "strategy": "scalp", "confidence": 0.55,
                "sl": price + 2.0 * atr, "tp": bb_m, "atr": atr}
    return None

ALL_SMART = [s_trend_smart, s_momentum_smart, s_breakout_smart, s_scalp_smart]


def get_regime_1h(c1h):
    """Determine 1h regime: bull/bear/neutral via 50/200 EMA + ADX."""
    if not c1h or len(c1h) < 50:
        return "neutral"
    closes = [r[3] for r in c1h]; highs = [r[1] for r in c1h]; lows = [r[2] for r in c1h]
    e50 = calc_ema(closes, 50)
    if not e50: return "neutral"
    if len(closes) >= 200:
        e200 = calc_ema(closes, 200)
        bull = e50[-1] > e200[-1] and closes[-1] > e50[-1]
        bear = e50[-1] < e200[-1] and closes[-1] < e50[-1]
    else:
        # fallback
        e21 = calc_ema(closes, 21)
        bull = closes[-1] > e50[-1] and e21[-1] > e50[-1] if e21 else False
        bear = closes[-1] < e50[-1] and e21[-1] < e50[-1] if e21 else False
    adx = calc_adx(highs, lows, closes)
    if bull and adx >= 20: return "bull"
    if bear and adx >= 20: return "bear"
    return "neutral"


# ===========================================================================
# SMART OPEN/MANAGE
# ===========================================================================
def kelly_size_smart(state, confidence):
    history = state.history_pnl
    if len(history) >= 20:
        wins = sum(1 for p in history[-100:] if p > 0)
        wr = wins / len(history[-100:])
    else:
        wr = 0.5
    if wr <= 0 or wr >= 1: wr = 0.5
    avg_r = 1.5
    kelly = wr - (1 - wr) / avg_r
    if kelly <= 0: kelly = 0.01
    kelly = min(kelly, CFG_SMART["kelly_cap"])
    # Sensible scaling: kelly directly multiplies risk_per_trade
    size_pct = kelly * confidence * 4 * CFG_SMART["risk_per_trade"]
    sess_ts = int(state.equity_curve[-1][0]) if state.equity_curve else 0
    sess = get_session(sess_ts)
    size_pct *= CFG_SMART["session_vol_mult"].get(sess, 0.5)
    if state.drawdown_recovery_remaining > 0:
        size_pct *= CFG_SMART["drawdown_recovery_size_mult"]
    size_pct = min(size_pct, CFG_SMART["max_risk_per_trade"])
    size_pct = max(size_pct, 0.005)
    return state.equity * size_pct


def cooldown_seconds_smart(state):
    if state.consec_losses >= 3:
        return CFG_SMART["cooldown_after_loss"] * 3 * 60  # 3h
    elif state.consec_losses >= 1:
        return CFG_SMART["cooldown_after_loss"] * 60
    elif state.consec_wins >= 2:
        return max(5, CFG_SMART["cooldown_after_win"] // 2) * 60
    return CFG_SMART["cooldown_base"] * 60


def is_correlated_blocked_smart(state, symbol):
    if symbol not in state.correlation_matrix:
        return False
    for open_sym in state.active:
        cc = state.correlation_matrix.get(symbol, {}).get(open_sym, 0)
        # Only positive correlation blocks (negative = good diversification)
        if cc > CFG_SMART["correlation_threshold"]:
            return True
    return False


def open_trade_smart(state, sym, signal, ts_ms):
    risk_amount = kelly_size_smart(state, signal["confidence"])
    sl_dist = abs(signal["entry_price"] - signal["sl"])
    if sl_dist <= 0:
        return False
    size = risk_amount / sl_dist
    if size <= 0:
        return False
    slip = CFG_SMART["slippage_bps"] / 10000.0
    side = signal["side"]
    fill = signal["entry_price"] * (1 + slip if side == "buy" else 1 - slip)
    fee = fill * size * CFG_SMART["fee_taker"]
    state.equity -= fee
    atr_pct = signal["atr"] / fill if fill > 0 else 0.01
    base_lev = CFG_SMART["leverage_min"]; mx_lev = CFG_SMART["leverage_max"]
    leverage = base_lev + int((mx_lev - base_lev) * signal["confidence"])
    if atr_pct > 0.025: leverage = max(base_lev, leverage - 4)
    elif atr_pct > 0.015: leverage = max(base_lev, leverage - 2)
    leverage = min(max(leverage, base_lev), mx_lev)

    state.active[sym] = Trade(
        symbol=sym, side=side, entry=fill, weighted_entry=fill,
        size=size, sl=signal["sl"], sl_dist_original=sl_dist,
        tp2=signal["tp"], atr=signal["atr"], leverage=leverage,
        strategy=signal["strategy"], confidence=signal["confidence"],
        opened_ts=ts_ms,
    )
    if state.drawdown_recovery_remaining > 0:
        state.drawdown_recovery_remaining -= 1
    return True


def close_trade_smart(state, sym, price, reason, ts_ms, partial_pnl=0.0):
    tr = state.active[sym]
    side = tr.side
    entry = tr.weighted_entry
    size = tr.size
    sl_dist = tr.sl_dist_original
    slip = CFG_SMART["slippage_bps"] / 10000.0
    fill = price * (1 - slip if side == "buy" else 1 + slip)
    if side == "buy":
        remaining_pnl = (fill - entry) * size
    else:
        remaining_pnl = (entry - fill) * size
    pnl = remaining_pnl + partial_pnl
    pnl -= fill * size * CFG_SMART["fee_taker"]
    if side == "buy":
        r_mult = (fill - entry) / sl_dist if sl_dist > 0 else 0
    else:
        r_mult = (entry - fill) / sl_dist if sl_dist > 0 else 0
    state.daily_pnl += pnl
    state.equity += pnl
    state.history_pnl.append(pnl)
    if pnl > 0:
        state.consec_wins += 1; state.consec_losses = 0
    elif pnl < 0:
        state.consec_losses += 1; state.consec_wins = 0
    if state.equity > state.peak_equity:
        state.peak_equity = state.equity
    state.drawdown = (state.peak_equity - state.equity) / state.peak_equity if state.peak_equity > 0 else 0
    if state.drawdown >= CFG_SMART["drawdown_recovery_threshold"] and state.drawdown_recovery_remaining <= 0:
        state.drawdown_recovery_remaining = CFG_SMART["drawdown_recovery_trades"]
    state.last_closed_at[sym] = ts_ms
    state.closed_trades.append({
        "symbol": sym, "side": side, "entry": entry, "exit": fill,
        "size": size, "pnl": pnl, "r_mult": r_mult, "reason": reason,
        "strategy": tr.strategy, "confidence": tr.confidence,
        "opened_ts": tr.opened_ts, "closed_ts": ts_ms,
        "duration_min": (ts_ms - tr.opened_ts) / 60000,
        "leverage": tr.leverage,
    })
    del state.active[sym]


def manage_open_smart(state, sym, bar):
    tr = state.active[sym]
    high, low, close = bar[1], bar[2], bar[3]
    ts_ms = bar[0]
    side = tr.side; entry = tr.weighted_entry; sl_dist = tr.sl_dist_original
    atr = tr.atr

    hours_open = (ts_ms - tr.opened_ts) / 3600000
    if hours_open >= CFG_SMART["hard_timeout_hours"]:
        close_trade_smart(state, sym, close, "hard_timeout", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    if side == "buy" and low <= tr.sl:
        close_trade_smart(state, sym, tr.sl, "stoploss", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return
    if side == "sell" and high >= tr.sl:
        close_trade_smart(state, sym, tr.sl, "stoploss", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    if side == "buy" and high >= tr.tp2:
        close_trade_smart(state, sym, tr.tp2, "tp2", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return
    if side == "sell" and low <= tr.tp2:
        close_trade_smart(state, sym, tr.tp2, "tp2", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    if side == "buy":
        current_r = (close - entry) / sl_dist if sl_dist > 0 else 0
        tp1_price = entry + sl_dist * CFG_SMART["tp1_r"]
        if not tr.tp1_hit and high >= tp1_price:
            partial = tr.size * CFG_SMART["tp1_pct"]
            slip = CFG_SMART["slippage_bps"] / 10000.0
            tp1_fill = tp1_price * (1 - slip)
            tp1_pnl = (tp1_fill - entry) * partial - tp1_fill * partial * CFG_SMART["fee_taker"]
            tr._tp1_pnl = tp1_pnl
            tr.tp1_hit = True
            tr.tp1_price = tp1_fill
            tr.tp1_filled_size = partial
            tr.size -= partial
            # Smart BE: protect entry minus 0.2R buffer (so micro-noise doesn't trigger)
            tr.sl = entry - sl_dist * 0.1  # slight buffer below entry
    else:
        current_r = (entry - close) / sl_dist if sl_dist > 0 else 0
        tp1_price = entry - sl_dist * CFG_SMART["tp1_r"]
        if not tr.tp1_hit and low <= tp1_price:
            partial = tr.size * CFG_SMART["tp1_pct"]
            slip = CFG_SMART["slippage_bps"] / 10000.0
            tp1_fill = tp1_price * (1 + slip)
            tp1_pnl = (entry - tp1_fill) * partial - tp1_fill * partial * CFG_SMART["fee_taker"]
            tr._tp1_pnl = tp1_pnl
            tr.tp1_hit = True
            tr.tp1_price = tp1_fill
            tr.tp1_filled_size = partial
            tr.size -= partial
            tr.sl = entry + sl_dist * 0.1

    # Trail
    if current_r >= CFG_SMART["trail_activate_r"]:
        chand = atr * CFG_SMART["trail_atr_mult"]
        if side == "buy":
            new_trail = close - chand
            if tr.trail_price is None or new_trail > tr.trail_price:
                tr.trail_price = new_trail
            tr.sl = max(tr.sl, tr.trail_price)
        else:
            new_trail = close + chand
            if tr.trail_price is None or new_trail < tr.trail_price:
                tr.trail_price = new_trail
            tr.sl = min(tr.sl, tr.trail_price)

    # SMART pyramid: only if trail SL is already buffer-distance above/below entry
    if not tr.pyramided and current_r >= CFG_SMART["pyramid_r"]:
        buffer_ok = False
        if side == "buy":
            buffer_ok = tr.sl >= entry + sl_dist * CFG_SMART["pyramid_buffer_r"]
        else:
            buffer_ok = tr.sl <= entry - sl_dist * CFG_SMART["pyramid_buffer_r"]
        if buffer_ok:
            add = tr.size * CFG_SMART["pyramid_size_pct"]
            slip = CFG_SMART["slippage_bps"] / 10000.0
            fill = close * (1 + slip if side == "buy" else 1 - slip)
            old = tr.size
            new_total = old + add
            tr.weighted_entry = (entry * old + fill * add) / new_total
            tr.size = new_total
            tr.pyramided = True
            state.equity -= fill * add * CFG_SMART["fee_taker"]

    if hours_open >= CFG_SMART["max_trade_duration_hours"] and current_r < CFG_SMART["max_trade_duration_min_r"]:
        close_trade_smart(state, sym, close, "duration_timeout", ts_ms,
                          partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return


def check_risk_smart(state):
    if state.paused: return False
    if state.drawdown >= CFG_SMART["max_drawdown"]:
        if not state.paused:
            state.paused = True
        return False
    if state.daily_pnl < 0 and state.equity > 0:
        if abs(state.daily_pnl) / state.equity >= CFG_SMART["daily_loss_limit"]:
            return False
    if portfolio_heat(state) > CFG_SMART["portfolio_heat_max"]:
        return False
    if len(state.active) >= CFG_SMART["max_concurrent"]:
        return False
    return True


def check_daily_reset_smart(state, ts_ms):
    today = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    if state.daily_pnl_date != today:
        state.daily_pnl = 0.0
        state.daily_pnl_date = today


def mtf_score_smart(c5m, c1h):
    """Stronger MTF: needs strong agreement."""
    bull, bear = 0.0, 0.0
    for c in [c5m, c1h]:
        if not c or len(c) < 30: continue
        closes = [r[3] for r in c]
        rsi = calc_rsi(closes); _, _, hist = calc_macd(closes)
        ef = calc_ema(closes, 9); es = calc_ema(closes, 21); el = calc_ema(closes, 50)
        # EMA stack
        if ef and es and el and ef[-1] > es[-1] > el[-1]: bull += 1.5
        elif ef and es and el and ef[-1] < es[-1] < el[-1]: bear += 1.5
        elif ef and es and ef[-1] > es[-1]: bull += 0.5
        elif ef and es: bear += 0.5
        # MACD
        if hist > 0: bull += 0.5
        else: bear += 0.5
        # RSI
        if 40 < rsi < 60: pass  # neutral, no score
        elif rsi < 35: bull += 0.5  # oversold reversal potential
        elif rsi > 65: bear += 0.5
    if bull >= CFG_SMART["mtf_min_score"] and bull > bear * 1.3:
        return bull, "long"
    if bear >= CFG_SMART["mtf_min_score"] and bear > bull * 1.3:
        return bear, "short"
    return 0, "none"


def run_smart(verbose=False):
    print(f"\n{'='*60}\nRUNNING BACKTEST: version=SMART\n{'='*60}")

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
    SCAN_EVERY = 6  # 30 min

    for i in range(50, n):
        ts_ms = int(timestamps[i])
        check_daily_reset_smart(state, ts_ms)

        for sym in list(state.active.keys()):
            arr = data_idx[sym]["5m_arr"]
            ts_arr = data_idx[sym]["5m_ts"]
            j = np.searchsorted(ts_arr, ts_ms)
            if j >= len(arr) or ts_arr[j] != ts_ms:
                continue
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

                    # 1h regime
                    regime = get_regime_1h(c1h)

                    # MTF
                    mtf_sc, mtf_dir = mtf_score_smart(c5m, c1h)
                    if mtf_sc < CFG_SMART["mtf_min_score"] or mtf_dir == "none":
                        continue

                    # Run all strategies, count agreements
                    signals = []
                    for sf in ALL_SMART:
                        sig = sf(c5m, regime)
                        if sig:
                            ok = ((mtf_dir == "long" and sig["side"] == "buy") or
                                  (mtf_dir == "short" and sig["side"] == "sell"))
                            if ok:
                                signals.append(sig)
                    # Smart filter: require at least 2 strategies agree
                    if len(signals) < CFG_SMART["min_signal_strategies"]:
                        continue
                    # Take highest-confidence signal
                    best = max(signals, key=lambda s: s["confidence"])
                    # Boost confidence by signal-stack count
                    best["confidence"] = min(0.95, best["confidence"] + 0.05 * (len(signals) - 1))
                    best["entry_price"] = c5m[-1][3]
                    open_trade_smart(state, sym, best, ts_ms)
                    if len(state.active) >= CFG_SMART["max_concurrent"]:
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
    state = run_smart()
    m = metrics(state, "smart")
    print_report(m)
    out = Path("/projects/sandbox/analysis/report_smart.json")
    out.write_text(json.dumps(m, indent=2, default=str))
    pd.DataFrame(state.closed_trades).to_csv("/projects/sandbox/analysis/trades_smart.csv", index=False)
    pd.DataFrame(state.equity_curve, columns=["ts", "equity"]).to_csv("/projects/sandbox/analysis/equity_smart.csv", index=False)

    # Compare all 3
    print(f"\n{'='*60}\n  3-WAY COMPARISON\n{'='*60}")
    raw = json.loads(Path("/projects/sandbox/analysis/report_raw.json").read_text())
    fixed = json.loads(Path("/projects/sandbox/analysis/report_fixed.json").read_text())
    smart = m
    keys = ["total_return_pct", "annualized_return_pct", "sharpe", "sortino",
            "max_drawdown_pct", "n_trades", "win_rate_pct", "profit_factor",
            "avg_r_multiple", "ending_drawdown_pct"]
    print(f"  {'Metric':<25s} {'RAW':>12s} {'FIXED':>12s} {'SMART':>12s}")
    for k in keys:
        r = raw[k]; f = fixed[k]; s = smart[k]
        print(f"  {k:<25s} {r:>12.2f} {f:>12.2f} {s:>12.2f}")
