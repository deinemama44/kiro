"""
OLYMPUS Backtest Engine
Faithfully replays the bot's logic on real Bitget data.
Includes the bugs that exist in the live bot (no fees/slippage in PnL etc.)
so the backtest exposes what live trading would actually look like.

Two modes:
  --version raw     : current bot logic (with bugs)
  --version fixed   : with fixes applied (fees, slippage, fixed Kelly, regime ATR labels, etc.)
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

DATA_DIR = Path("/projects/sandbox/analysis/data")
SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "XRP/USDT:USDT", "DOGE/USDT:USDT", "AVAX/USDT:USDT",
    "LINK/USDT:USDT", "ADA/USDT:USDT", "DOT/USDT:USDT",
    "NEAR/USDT:USDT", "SUI/USDT:USDT", "PEPE/USDT:USDT",
]

# ===========================================================================
# CONFIG (mirror of bot CFG)
# ===========================================================================
CFG = {
    "risk_per_trade": 0.06,
    "max_risk_per_trade": 0.12,
    "max_concurrent": 6,
    "leverage_min": 18,
    "leverage_max": 30,
    "daily_loss_limit": 0.20,
    "max_drawdown": 0.35,
    "drawdown_recovery_threshold": 0.25,
    "drawdown_recovery_size_mult": 0.7,
    "drawdown_recovery_trades": 5,
    "portfolio_heat_max": 0.40,
    "tp1_r": 0.6,
    "tp1_pct": 0.20,
    "tp2_r": 2.0,
    "trail_activate_r": 1.0,
    "trail_atr_mult": 2.0,
    "pyramid_r": 1.2,
    "pyramid_size_pct": 0.50,
    "max_trade_duration_hours": 3,
    "max_trade_duration_min_r": 0.3,
    "hard_timeout_hours": 5,
    "ml_confidence_threshold": 0.42,
    "mtf_min_score": 1.5,
    "correlation_threshold": 0.85,
    "correlation_window": 30,
    "cooldown_after_win": 3,
    "cooldown_after_loss": 15,
    "cooldown_base": 5,
    "funding_threshold": 0.001,
    "sessions": {"asia": (0, 8), "london": (8, 14), "ny": (14, 21), "off": (21, 24)},
    "session_vol_mult": {"asia": 0.9, "london": 1.0, "ny": 1.1, "off": 0.7},
    # Realism additions (bot doesn't account for these)
    "fee_taker": 0.0006,    # Bitget USDT-M taker
    "slippage_bps": 5,      # 5 bps avg slippage
}


# ===========================================================================
# INDICATORS (1:1 copy from bot)
# ===========================================================================
def calc_ema(closes, period):
    if len(closes) < period:
        return list(closes)
    ema = [sum(closes[:period]) / period]
    mult = 2 / (period + 1)
    for p in closes[period:]:
        ema.append((p - ema[-1]) * mult + ema[-1])
    return ema

def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    recent = deltas[-period:]
    gains = [d for d in recent if d > 0]
    losses = [-d for d in recent if d < 0]
    avg_gain = sum(gains) / period if gains else 0.001
    avg_loss = sum(losses) / period if losses else 0.001
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def calc_atr(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return abs(highs[-1] - lows[-1]) if highs else 0.0
    trs = []
    for i in range(1, len(closes)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    return sum(trs[-period:]) / period

def calc_macd(closes):
    if len(closes) < 26:
        return 0.0, 0.0, 0.0
    ema12 = calc_ema(closes, 12)
    ema26 = calc_ema(closes, 26)
    ml = min(len(ema12), len(ema26))
    macd_line = [ema12[-ml + i] - ema26[-ml + i] for i in range(ml)]
    if len(macd_line) < 9:
        return macd_line[-1] if macd_line else 0, 0, 0
    sig = calc_ema(macd_line, 9)
    hist = macd_line[-1] - sig[-1] if sig else 0
    return macd_line[-1], sig[-1] if sig else 0, hist

def calc_bbands(closes, period=20, std_mult=2.0):
    if len(closes) < period:
        return closes[-1], closes[-1], closes[-1]
    window = closes[-period:]
    mid = sum(window) / period
    std = statistics.stdev(window) if len(window) > 1 else 0
    return mid + std_mult * std, mid, mid - std_mult * std

def calc_adx(highs, lows, closes, period=14):
    if len(closes) < period + 1:
        return 25.0
    plus_dm, minus_dm, tr_list = [], [], []
    for i in range(1, len(highs)):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        tr_list.append(tr)
    if len(tr_list) < period:
        return 25.0
    atr = sum(tr_list[-period:]) / period
    if atr == 0:
        return 25.0
    plus_di = 100 * sum(plus_dm[-period:]) / period / atr
    minus_di = 100 * sum(minus_dm[-period:]) / period / atr
    denom = plus_di + minus_di + 0.001
    return abs(plus_di - minus_di) / denom * 100


# ===========================================================================
# STRATEGIES (1:1 copy from bot)
# ===========================================================================
def s_trend(c):
    if len(c) < 50:
        return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    e9 = calc_ema(closes, 9); e21 = calc_ema(closes, 21); e50 = calc_ema(closes, 50)
    if not e9 or not e21 or not e50: return None
    adx = calc_adx(highs, lows, closes)
    if adx < 20: return None
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    if (e9[-1] > e21[-1] > e50[-1] and len(e9) > 2 and len(e21) > 1 and e9[-2] <= e21[-2]):
        return {"side": "buy", "strategy": "trend", "confidence": min(adx / 50, 0.9),
                "sl": price - 2.0 * atr, "tp": price + 3.0 * atr, "atr": atr}
    if (e9[-1] < e21[-1] < e50[-1] and len(e9) > 2 and len(e21) > 1 and e9[-2] >= e21[-2]):
        return {"side": "sell", "strategy": "trend", "confidence": min(adx / 50, 0.9),
                "sl": price + 2.0 * atr, "tp": price - 3.0 * atr, "atr": atr}
    return None

def s_momentum(c):
    if len(c) < 30: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    rsi = calc_rsi(closes); _, _, hist = calc_macd(closes)
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    if rsi < 30 and hist > 0:
        return {"side": "buy", "strategy": "momentum", "confidence": 0.6,
                "sl": price - 1.8 * atr, "tp": price + 2.5 * atr, "atr": atr}
    if rsi > 70 and hist < 0:
        return {"side": "sell", "strategy": "momentum", "confidence": 0.6,
                "sl": price + 1.8 * atr, "tp": price - 2.5 * atr, "atr": atr}
    return None

def s_breakout(c):
    if len(c) < 40: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]; vols = [r[4] for r in c]
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    high_20 = max(highs[-21:-1]); low_20 = min(lows[-21:-1])
    avg_vol = sum(vols[-20:]) / 20 if vols else 1
    vol_spike = vols[-1] > avg_vol * 1.5
    if price > high_20 and vol_spike:
        return {"side": "buy", "strategy": "breakout", "confidence": 0.65,
                "sl": price - 2.0 * atr, "tp": price + 3.5 * atr, "atr": atr}
    if price < low_20 and vol_spike:
        return {"side": "sell", "strategy": "breakout", "confidence": 0.65,
                "sl": price + 2.0 * atr, "tp": price - 3.5 * atr, "atr": atr}
    return None

def s_scalp(c):
    if len(c) < 25: return None
    closes = [r[3] for r in c]; highs = [r[1] for r in c]; lows = [r[2] for r in c]
    atr = calc_atr(highs, lows, closes); price = closes[-1]
    bb_u, bb_m, bb_l = calc_bbands(closes); rsi = calc_rsi(closes, 7)
    if price <= bb_l and rsi < 25:
        return {"side": "buy", "strategy": "scalp", "confidence": 0.6,
                "sl": price - 1.2 * atr, "tp": bb_m, "atr": atr}
    if price >= bb_u and rsi > 75:
        return {"side": "sell", "strategy": "scalp", "confidence": 0.6,
                "sl": price + 1.2 * atr, "tp": bb_m, "atr": atr}
    return None

ALL_STRATEGIES = [s_trend, s_momentum, s_breakout, s_scalp]


# ===========================================================================
# DATA LOADER
# ===========================================================================
def load_symbol(sym):
    safe = sym.replace("/", "_").replace(":", "_")
    f5 = DATA_DIR / f"{safe}__5m.csv"
    f1h = DATA_DIR / f"{safe}__1h.csv"
    if not f5.exists() or not f1h.exists():
        return None, None
    df5 = pd.read_csv(f5)
    df1h = pd.read_csv(f1h)
    df5["dt"] = pd.to_datetime(df5["ts"], unit="ms", utc=True)
    df1h["dt"] = pd.to_datetime(df1h["ts"], unit="ms", utc=True)
    return df5, df1h


def get_session(ts_ms):
    hour = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).hour
    for name, (s, e) in CFG["sessions"].items():
        if s <= hour < e:
            return name
    return "off"


# ===========================================================================
# BACKTEST ENGINE
# ===========================================================================
@dataclass
class Trade:
    symbol: str
    side: str
    entry: float
    weighted_entry: float
    size: float
    sl: float
    sl_dist_original: float
    tp2: float
    atr: float
    leverage: int
    strategy: str
    confidence: float
    opened_ts: int
    tp1_hit: bool = False
    tp1_price: float = 0.0
    tp1_filled_size: float = 0.0
    pyramided: bool = False
    trail_active: bool = False
    trail_price: Optional[float] = None


@dataclass
class BTState:
    equity: float = 1000.0
    peak_equity: float = 1000.0
    daily_pnl: float = 0.0
    daily_pnl_date: str = ""
    consec_losses: int = 0
    consec_wins: int = 0
    drawdown: float = 0.0
    drawdown_recovery_remaining: int = 0
    paused: bool = False
    active: Dict[str, Trade] = field(default_factory=dict)
    last_closed_at: Dict[str, int] = field(default_factory=dict)
    closed_trades: List[Dict] = field(default_factory=list)
    equity_curve: List[Tuple[int, float]] = field(default_factory=list)
    history_pnl: List[float] = field(default_factory=list)
    correlation_matrix: Dict[str, Dict[str, float]] = field(default_factory=dict)


def kelly_size(state: BTState, confidence: float, version: str) -> float:
    """Position sizing in USDT."""
    history = state.history_pnl
    if len(history) >= 20:
        wins = sum(1 for p in history[-100:] if p > 0)
        wr = wins / len(history[-100:])
    else:
        wr = 0.5
    if wr <= 0 or wr >= 1:
        wr = 0.5
    avg_r = 1.5
    kelly = wr - (1 - wr) / avg_r
    if kelly <= 0:
        kelly = 0.01
    else:
        kelly = min(kelly, 0.25)

    if version == "raw":
        # Original buggy formula: kelly * confidence * risk / 0.02
        size_pct = kelly * confidence * CFG["risk_per_trade"] / 0.02
    else:
        # Fixed: just use kelly fraction directly, scaled by confidence and risk
        size_pct = kelly * confidence * CFG["risk_per_trade"] * 2.5

    # Session multiplier
    sess = get_session(int(state.equity_curve[-1][0]) if state.equity_curve else 0)
    size_pct *= CFG["session_vol_mult"].get(sess, 0.8)

    if state.drawdown_recovery_remaining > 0:
        size_pct *= CFG["drawdown_recovery_size_mult"]

    size_pct = min(size_pct, CFG["max_risk_per_trade"])
    size_pct = max(size_pct, 0.005)
    return state.equity * size_pct


def cooldown_seconds(state: BTState) -> int:
    if state.consec_losses >= 3:
        return CFG["cooldown_after_loss"] * 2 * 60  # bot uses seconds, we work in seconds
    elif state.consec_losses >= 1:
        return CFG["cooldown_after_loss"] * 60
    elif state.consec_wins >= 2:
        return max(5, CFG["cooldown_after_win"] // 2) * 60
    return CFG["cooldown_base"] * 60


def portfolio_heat(state: BTState) -> float:
    if not state.active:
        return 0.0
    total = 0.0
    for tr in state.active.values():
        total += tr.sl_dist_original * tr.size
    return total / state.peak_equity if state.peak_equity > 0 else 0


def update_correlations(state, all_data, current_idx):
    """Update correlation matrix using last 30 1h bars from current time."""
    rets = {}
    for sym in SYMBOLS:
        df1h = all_data[sym]["1h"]
        end_ts = current_idx
        sub = df1h[df1h["ts"] <= end_ts].tail(CFG["correlation_window"] + 1)
        if len(sub) < 10:
            continue
        c = sub["close"].values
        rets[sym] = np.diff(c) / c[:-1]
    state.correlation_matrix = {}
    syms = list(rets.keys())
    for i, s1 in enumerate(syms):
        state.correlation_matrix[s1] = {}
        for j, s2 in enumerate(syms):
            if i == j:
                state.correlation_matrix[s1][s2] = 1.0
                continue
            r1, r2 = rets[s1], rets[s2]
            ml = min(len(r1), len(r2))
            if ml < 10:
                state.correlation_matrix[s1][s2] = 0.0
                continue
            try:
                cc = float(np.corrcoef(r1[-ml:], r2[-ml:])[0, 1])
                state.correlation_matrix[s1][s2] = cc if not math.isnan(cc) else 0.0
            except Exception:
                state.correlation_matrix[s1][s2] = 0.0


def is_correlated_blocked(state, symbol, version):
    if symbol not in state.correlation_matrix:
        return False
    for open_sym in state.active:
        cc = state.correlation_matrix.get(symbol, {}).get(open_sym, 0)
        if version == "raw":
            # Bug: uses abs() so anti-correlation also blocks
            if abs(cc) > CFG["correlation_threshold"]:
                return True
        else:
            # Fixed: only positive correlation blocks (negative = diversification)
            if cc > CFG["correlation_threshold"]:
                return True
    return False


def mtf_score_simple(c5m, c1h):
    """Simplified MTF using 5m + 1h."""
    bull, bear = 0.0, 0.0
    for c in [c5m, c1h]:
        if not c or len(c) < 30:
            continue
        closes = [r[3] for r in c]
        rsi = calc_rsi(closes)
        _, _, hist = calc_macd(closes)
        ef = calc_ema(closes, 9); es = calc_ema(closes, 21)
        if ef and es and ef[-1] > es[-1]:
            bull += 1
        elif ef and es:
            bear += 1
        if hist > 0: bull += 0.5
        else: bear += 0.5
        if rsi < 35: bull += 0.5
        elif rsi > 65: bear += 0.5
    if bull >= CFG["mtf_min_score"] and bull > bear:
        return bull, "long"
    if bear >= CFG["mtf_min_score"] and bear > bull:
        return bear, "short"
    return 0, "none"


def open_trade(state, sym, signal, ts_ms, version):
    # Calc size
    risk_amount = kelly_size(state, signal["confidence"], version)
    sl_dist = abs(signal["entry_price"] - signal["sl"])
    if sl_dist <= 0:
        return False
    size = risk_amount / sl_dist
    if size <= 0:
        return False

    # Apply slippage on entry (only in fixed version it matters for sizing)
    slip = CFG["slippage_bps"] / 10000.0
    side = signal["side"]
    if side == "buy":
        fill = signal["entry_price"] * (1 + slip)
    else:
        fill = signal["entry_price"] * (1 - slip)

    # Fee on entry (notional * fee)
    if version == "fixed":
        fee = fill * size * CFG["fee_taker"]
        state.equity -= fee

    atr_pct = signal["atr"] / fill if fill > 0 else 0.01
    base_lev = CFG["leverage_min"]; mx_lev = CFG["leverage_max"]
    leverage = base_lev + int((mx_lev - base_lev) * signal["confidence"])
    if atr_pct > 0.02: leverage = max(base_lev, leverage - 3)
    elif atr_pct > 0.015: leverage = max(base_lev, leverage - 1)
    leverage = min(max(leverage, base_lev), mx_lev)

    mult = 1 if side == "buy" else -1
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


def close_trade(state, sym, price, reason, ts_ms, version, partial_pnl=0.0):
    tr = state.active[sym]
    side = tr.side
    entry = tr.weighted_entry
    size = tr.size
    sl_dist = tr.sl_dist_original

    # Slippage on exit
    slip = CFG["slippage_bps"] / 10000.0
    if side == "buy":
        fill = price * (1 - slip)
    else:
        fill = price * (1 + slip)

    if side == "buy":
        remaining_pnl = (fill - entry) * size
    else:
        remaining_pnl = (entry - fill) * size

    pnl = remaining_pnl + partial_pnl

    # Fees on exit (notional * fee)
    if version == "fixed":
        fee = fill * size * CFG["fee_taker"]
        pnl -= fee

    if side == "buy":
        r_mult = (fill - entry) / sl_dist if sl_dist > 0 else 0
    else:
        r_mult = (entry - fill) / sl_dist if sl_dist > 0 else 0

    state.daily_pnl += pnl
    state.equity += pnl
    state.history_pnl.append(pnl)

    if pnl > 0:
        state.consec_wins += 1
        state.consec_losses = 0
    elif pnl < 0:
        state.consec_losses += 1
        state.consec_wins = 0

    if state.equity > state.peak_equity:
        state.peak_equity = state.equity
    state.drawdown = (state.peak_equity - state.equity) / state.peak_equity if state.peak_equity > 0 else 0
    if state.drawdown >= CFG["drawdown_recovery_threshold"] and state.drawdown_recovery_remaining <= 0:
        state.drawdown_recovery_remaining = CFG["drawdown_recovery_trades"]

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


def manage_open(state, sym, bar, version):
    """Manage position with current 5m bar (high, low, close)."""
    tr = state.active[sym]
    high, low, close = bar[1], bar[2], bar[3]
    ts_ms = bar[0]

    side = tr.side; entry = tr.weighted_entry; sl_dist = tr.sl_dist_original
    atr = tr.atr

    # Hard timeout
    hours_open = (ts_ms - tr.opened_ts) / 3600000
    if hours_open >= CFG["hard_timeout_hours"]:
        close_trade(state, sym, close, "hard_timeout", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    # Check SL hit during bar (use low for buy, high for sell)
    if side == "buy" and low <= tr.sl:
        close_trade(state, sym, tr.sl, "stoploss", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return
    if side == "sell" and high >= tr.sl:
        close_trade(state, sym, tr.sl, "stoploss", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    # Check TP2 hit during bar
    if side == "buy" and high >= tr.tp2:
        close_trade(state, sym, tr.tp2, "tp2", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return
    if side == "sell" and low <= tr.tp2:
        close_trade(state, sym, tr.tp2, "tp2", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return

    # TP1 partial close (use bar close logic - simplification)
    if side == "buy":
        current_r = (close - entry) / sl_dist if sl_dist > 0 else 0
        tp1_price = entry + sl_dist * CFG["tp1_r"]
        if not tr.tp1_hit and high >= tp1_price:
            partial = tr.size * CFG["tp1_pct"]
            slip = CFG["slippage_bps"] / 10000.0
            tp1_fill = tp1_price * (1 - slip)
            tp1_pnl = (tp1_fill - entry) * partial
            if version == "fixed":
                tp1_pnl -= tp1_fill * partial * CFG["fee_taker"]
            tr._tp1_pnl = tp1_pnl
            tr.tp1_hit = True
            tr.tp1_price = tp1_fill
            tr.tp1_filled_size = partial
            tr.size -= partial
            tr.sl = entry  # BE move
    else:
        current_r = (entry - close) / sl_dist if sl_dist > 0 else 0
        tp1_price = entry - sl_dist * CFG["tp1_r"]
        if not tr.tp1_hit and low <= tp1_price:
            partial = tr.size * CFG["tp1_pct"]
            slip = CFG["slippage_bps"] / 10000.0
            tp1_fill = tp1_price * (1 + slip)
            tp1_pnl = (entry - tp1_fill) * partial
            if version == "fixed":
                tp1_pnl -= tp1_fill * partial * CFG["fee_taker"]
            tr._tp1_pnl = tp1_pnl
            tr.tp1_hit = True
            tr.tp1_price = tp1_fill
            tr.tp1_filled_size = partial
            tr.size -= partial
            tr.sl = entry

    # Trail
    if current_r >= CFG["trail_activate_r"]:
        chand = atr * CFG["trail_atr_mult"]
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

    # Pyramid
    if not tr.pyramided and current_r >= CFG["pyramid_r"]:
        add = tr.size * CFG["pyramid_size_pct"]
        slip = CFG["slippage_bps"] / 10000.0
        if side == "buy":
            fill = close * (1 + slip)
        else:
            fill = close * (1 - slip)
        old = tr.size
        new_total = old + add
        tr.weighted_entry = (entry * old + fill * add) / new_total
        tr.size = new_total
        tr.pyramided = True
        if version == "fixed":
            state.equity -= fill * add * CFG["fee_taker"]
        # Bug #15 SL adjust
        if side == "buy":
            tr.sl = max(tr.sl, tr.weighted_entry + sl_dist * 0.5)
        else:
            tr.sl = min(tr.sl, tr.weighted_entry - sl_dist * 0.5)

    # Duration timeout
    if hours_open >= CFG["max_trade_duration_hours"] and current_r < CFG["max_trade_duration_min_r"]:
        close_trade(state, sym, close, "duration_timeout", ts_ms, version,
                    partial_pnl=getattr(tr, '_tp1_pnl', 0.0))
        return


def check_risk(state, ts_ms):
    if state.paused:
        return False
    if state.drawdown >= CFG["max_drawdown"]:
        if not state.paused:
            state.paused = True
        return False
    if state.daily_pnl < 0 and state.equity > 0:
        if abs(state.daily_pnl) / state.equity >= CFG["daily_loss_limit"]:
            return False
    if portfolio_heat(state) > CFG["portfolio_heat_max"]:
        return False
    if len(state.active) >= CFG["max_concurrent"]:
        return False
    return True


def check_daily_reset(state, ts_ms):
    today = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    if state.daily_pnl_date != today:
        state.daily_pnl = 0.0
        state.daily_pnl_date = today


def run_backtest(version="raw", verbose=False):
    print(f"\n{'='*60}\nRUNNING BACKTEST: version={version}\n{'='*60}")

    # Load all data
    all_data = {}
    for sym in SYMBOLS:
        df5, df1h = load_symbol(sym)
        if df5 is None:
            print(f"  skip {sym}: no data")
            continue
        all_data[sym] = {"5m": df5, "1h": df1h}
    print(f"Loaded {len(all_data)} symbols")

    # Get common time range
    min_ts = max(all_data[s]["5m"]["ts"].min() for s in all_data)
    max_ts = min(all_data[s]["5m"]["ts"].max() for s in all_data)
    print(f"Range: {datetime.fromtimestamp(min_ts/1000, tz=timezone.utc).date()} -> "
          f"{datetime.fromtimestamp(max_ts/1000, tz=timezone.utc).date()}")

    # Build unified time grid (all 5m timestamps from BTC as reference)
    btc_df = all_data["BTC/USDT:USDT"]["5m"]
    btc_df = btc_df[(btc_df["ts"] >= min_ts) & (btc_df["ts"] <= max_ts)].reset_index(drop=True)
    timestamps = btc_df["ts"].values

    # Index per-symbol data by ts for fast lookup
    data_idx = {}
    for sym in all_data:
        d5 = all_data[sym]["5m"]
        data_idx[sym] = {
            "5m_arr": d5[["ts", "high", "low", "close", "volume"]].values,  # (ts, high, low, close, vol)
            "5m_open": d5["open"].values,
            "5m_ts": d5["ts"].values,
            "1h_arr": all_data[sym]["1h"][["ts", "high", "low", "close", "volume"]].values,
            "1h_ts": all_data[sym]["1h"]["ts"].values,
        }

    state = BTState(equity=1000.0, peak_equity=1000.0)
    state.equity_curve.append((int(min_ts), state.equity))

    last_corr_update = 0
    n = len(timestamps)
    SCAN_EVERY = 6  # every 6 5m bars = 30 minutes (faster sim, similar to bot scan)

    for i in range(50, n):
        ts_ms = int(timestamps[i])
        check_daily_reset(state, ts_ms)

        # Manage existing positions on every bar
        for sym in list(state.active.keys()):
            arr = data_idx[sym]["5m_arr"]
            ts_arr = data_idx[sym]["5m_ts"]
            j = np.searchsorted(ts_arr, ts_ms)
            if j >= len(arr) or ts_arr[j] != ts_ms:
                continue
            bar = arr[j]  # (ts, high, low, close, vol)
            manage_open(state, sym, bar, version)

        # Update correlation every 30 min (6 bars)
        if i % SCAN_EVERY == 0:
            if ts_ms - last_corr_update > 1800000:  # 30min
                update_correlations(state, all_data, ts_ms)
                last_corr_update = ts_ms

            # Check risk
            if check_risk(state, ts_ms):
                # Scan signals
                for sym in SYMBOLS:
                    if sym not in data_idx:
                        continue
                    if sym in state.active:
                        continue
                    if is_correlated_blocked(state, sym, version):
                        continue
                    # Cooldown
                    last_close = state.last_closed_at.get(sym, 0)
                    if ts_ms - last_close < cooldown_seconds(state) * 1000:
                        continue

                    # Build candle window for 5m (200 bars)
                    arr5 = data_idx[sym]["5m_arr"]
                    ts5 = data_idx[sym]["5m_ts"]
                    j = np.searchsorted(ts5, ts_ms)
                    if j < 50:
                        continue
                    sub5 = arr5[max(0, j - 199):j + 1]
                    # Convert to (ts, high, low, close, vol) tuples for strategy
                    c5m = [(r[0], r[1], r[2], r[3], r[4]) for r in sub5]
                    if len(c5m) < 50:
                        continue

                    # 1h window for MTF
                    arr1h = data_idx[sym]["1h_arr"]
                    ts1h = data_idx[sym]["1h_ts"]
                    k = np.searchsorted(ts1h, ts_ms)
                    sub1h = arr1h[max(0, k - 199):k + 1]
                    c1h = [(r[0], r[1], r[2], r[3], r[4]) for r in sub1h]

                    # MTF
                    mtf_sc, mtf_dir = mtf_score_simple(c5m, c1h)
                    if mtf_sc < CFG["mtf_min_score"] or mtf_dir == "none":
                        continue

                    # Run strategies
                    best = None
                    for sf in ALL_STRATEGIES:
                        sig = sf(c5m)
                        if sig:
                            ok = ((mtf_dir == "long" and sig["side"] == "buy") or
                                  (mtf_dir == "short" and sig["side"] == "sell"))
                            if ok and (best is None or sig["confidence"] > best["confidence"]):
                                best = sig
                    if not best:
                        continue
                    best["entry_price"] = c5m[-1][3]
                    open_trade(state, sym, best, ts_ms, version)
                    if len(state.active) >= CFG["max_concurrent"]:
                        break

        # Equity curve every hour
        if i % 12 == 0:
            state.equity_curve.append((ts_ms, state.equity))

    # Close any remaining
    for sym in list(state.active.keys()):
        arr = data_idx[sym]["5m_arr"]
        last_bar = arr[-1]
        close_trade(state, sym, last_bar[3], "end_of_data", int(timestamps[-1]), version,
                    partial_pnl=getattr(state.active[sym], '_tp1_pnl', 0.0))

    return state


def metrics(state, version):
    eq = pd.DataFrame(state.equity_curve, columns=["ts", "eq"])
    if len(eq) < 2:
        return {}
    eq["ret"] = eq["eq"].pct_change().fillna(0)
    rets = eq["ret"].values
    total_return = (state.equity / 1000.0 - 1) * 100
    days = (eq["ts"].iloc[-1] - eq["ts"].iloc[0]) / 86400000
    annual = ((state.equity / 1000.0) ** (365 / max(days, 1)) - 1) * 100 if days > 0 else 0

    sharpe = (np.mean(rets) / (np.std(rets) + 1e-9)) * np.sqrt(365 * 24) if len(rets) > 1 else 0
    downside = rets[rets < 0]
    sortino = (np.mean(rets) / (np.std(downside) + 1e-9)) * np.sqrt(365 * 24) if len(downside) > 0 else 0

    eq["peak"] = eq["eq"].cummax()
    eq["dd"] = (eq["eq"] - eq["peak"]) / eq["peak"]
    max_dd = abs(eq["dd"].min()) * 100

    trades = state.closed_trades
    n = len(trades)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] < 0]
    wr = len(wins) / n * 100 if n > 0 else 0
    avg_win = np.mean([t["pnl"] for t in wins]) if wins else 0
    avg_loss = np.mean([t["pnl"] for t in losses]) if losses else 0
    pf = abs(sum(t["pnl"] for t in wins) / sum(t["pnl"] for t in losses)) if losses and sum(t["pnl"] for t in losses) != 0 else 0
    avg_dur = np.mean([t["duration_min"] for t in trades]) if trades else 0
    avg_r = np.mean([t["r_mult"] for t in trades]) if trades else 0

    by_strat = {}
    for t in trades:
        s = t["strategy"]
        by_strat.setdefault(s, []).append(t)
    strat_perf = {s: {
        "n": len(ts),
        "win_rate": sum(1 for t in ts if t["pnl"] > 0) / len(ts) * 100,
        "total_pnl": sum(t["pnl"] for t in ts),
    } for s, ts in by_strat.items()}

    by_reason = {}
    for t in trades:
        by_reason.setdefault(t["reason"], 0)
        by_reason[t["reason"]] += 1

    return {
        "version": version,
        "final_equity": state.equity,
        "total_return_pct": total_return,
        "annualized_return_pct": annual,
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown_pct": max_dd,
        "n_trades": n,
        "win_rate_pct": wr,
        "avg_win_usd": avg_win,
        "avg_loss_usd": avg_loss,
        "profit_factor": pf,
        "avg_duration_min": avg_dur,
        "avg_r_multiple": avg_r,
        "by_strategy": strat_perf,
        "by_reason": by_reason,
        "paused": state.paused,
        "max_consec_losses": max([0] + list(np.maximum.accumulate([1 if t["pnl"] < 0 else 0 for t in trades]))) if trades else 0,
        "ending_drawdown_pct": state.drawdown * 100,
    }


def print_report(m):
    print(f"\n{'='*60}\n  RESULTS: {m['version'].upper()}\n{'='*60}")
    print(f"  Final Equity:         ${m['final_equity']:.2f}  (start $1000)")
    print(f"  Total Return:         {m['total_return_pct']:+.2f}%")
    print(f"  Annualized Return:    {m['annualized_return_pct']:+.2f}%")
    print(f"  Sharpe Ratio:         {m['sharpe']:.2f}")
    print(f"  Sortino Ratio:        {m['sortino']:.2f}")
    print(f"  Max Drawdown:         {m['max_drawdown_pct']:.2f}%")
    print(f"  Ending Drawdown:      {m['ending_drawdown_pct']:.2f}%")
    print(f"  Bot Paused:           {m['paused']}")
    print(f"  Number of Trades:     {m['n_trades']}")
    print(f"  Win Rate:             {m['win_rate_pct']:.1f}%")
    print(f"  Avg Win / Loss:       ${m['avg_win_usd']:.2f} / ${m['avg_loss_usd']:.2f}")
    print(f"  Profit Factor:        {m['profit_factor']:.2f}")
    print(f"  Avg Trade Duration:   {m['avg_duration_min']:.0f} min")
    print(f"  Avg R-Multiple:       {m['avg_r_multiple']:.2f}")
    print(f"\n  By Strategy:")
    for s, p in m["by_strategy"].items():
        print(f"    {s:12s}  n={p['n']:4d}  WR={p['win_rate']:.1f}%  PnL=${p['total_pnl']:+.2f}")
    print(f"\n  Exit Reasons:")
    for r, c in sorted(m["by_reason"].items(), key=lambda x: -x[1]):
        print(f"    {r:18s}  {c}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="raw", choices=["raw", "fixed", "both"])
    args = ap.parse_args()

    versions = ["raw", "fixed"] if args.version == "both" else [args.version]
    results = {}
    for v in versions:
        state = run_backtest(version=v)
        m = metrics(state, v)
        print_report(m)
        results[v] = m
        # Save full report
        out = Path(f"/projects/sandbox/analysis/report_{v}.json")
        out.write_text(json.dumps(m, indent=2, default=str))
        # Save trades
        pd.DataFrame(state.closed_trades).to_csv(f"/projects/sandbox/analysis/trades_{v}.csv", index=False)
        # Save equity curve
        pd.DataFrame(state.equity_curve, columns=["ts", "equity"]).to_csv(
            f"/projects/sandbox/analysis/equity_{v}.csv", index=False)

    if len(results) == 2:
        print(f"\n{'='*60}\n  COMPARISON\n{'='*60}")
        keys = ["total_return_pct", "annualized_return_pct", "sharpe", "sortino",
                "max_drawdown_pct", "n_trades", "win_rate_pct", "profit_factor"]
        print(f"  {'Metric':<25s} {'RAW':>15s} {'FIXED':>15s} {'Δ':>10s}")
        for k in keys:
            r = results["raw"][k]; f = results["fixed"][k]
            print(f"  {k:<25s} {r:>15.2f} {f:>15.2f} {f-r:>+10.2f}")
