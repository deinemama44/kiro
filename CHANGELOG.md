# OLYMPUS Bot - Changelog

## v3.0 - "BALANCED Default" - 2026-05-24

### Backtest-Validation
60-Tage Echtzeit-Backtest auf Bitget Daten (12 Symbole, $1000 Start):

| Profile | Total Return | Max Drawdown | Trades | Win Rate | Bot Paused |
|---------|-------------:|-------------:|-------:|---------:|-----------:|
| RAW (alt, AGGRO) | -25.52% | 42.51% | 12 | 41.7% | YES |
| FIXED  | -35.08% | 36.01% | 55 | 10.9% | YES |
| **SMART** (strict) | -2.18% | 3.00% | 3 | 33.3% | NO |
| **BALANCED** (neuer Default) | -6.37% | 15.05% | 19 | 26.3% | YES |
| Buy & Hold Baseline | +4.05% | - | - | - | - |

→ Markt war choppy +4%, Bot in alter Config bluteten -25-35%.

### BREAKING CHANGES

- **Default-Profil ist jetzt BALANCED** (war AGGRO). User kann mit `OLYMPUS_PROFILE=AGGRO` zurückwechseln.
- Default `risk_per_trade`: 6% → 2%
- Default `max_risk_per_trade`: 12% → 5%
- Default `leverage_min/max`: 18/30x → 8/15x
- Default `max_drawdown` (Killswitch): 35% → 18%
- Default `mtf_min_score`: 1.5 → 2.5
- Default `cooldown_after_loss`: 15min → 60min

### KRITISCHE BUGFIXES

#### #1 Pyramid sl_dist Skalierung
Nach Pyramid wird `sl_dist_original` neu berechnet aus weighted_entry zu aktueller SL.
Vorher: Pyramid 1.5x Size + alte sl_dist → realer Verlust 1.5R statt 1R.

#### #2 Kelly-Formel
Magische `/0.02` entfernt. Neu: `size_pct = kelly * confidence * 4 * risk_per_trade`.
Vorhersagbar, gecappt durch `kelly_cap=10%` und `max_risk_per_trade`.

#### #3 Korrelations-Block
`abs()` entfernt. Nur positive Korrelation > Schwelle blockt.
Anti-korrelierte Assets werden als Diversifikation erlaubt.

#### #4 ML Long-Bias
Labels nutzen jetzt ATR-relatives Threshold (1x ATR statt fixed 0.3%).
Label = 1 wenn signifikante Bewegung in beide Richtungen ("tradeable").
Fairer für PEPE und BTC gleichermaßen.

#### #5 Exchange-side Stop Loss
Bei jedem `open_trade` wird zusätzlich ein `stop_market reduceOnly` am SL platziert.
Beim Close wird der Order gecancelt um Double-Fill zu vermeiden.
Bot-Crash = Position trotzdem geschützt.

#### #6 Fees in PnL & Sizing
`CFG["fee_taker"] = 0.0006` (Bitget USDT-M).
Sizing: addiert Fee-Buffer zu sl_dist damit realisiertes Risk = geplantes Risk.
Close: zieht Round-Trip-Fee von PnL ab.

#### #7 retry-Decorator Spezifizierung
`exceptions=(IOError, OSError, ConnectionError, TimeoutError)` statt `(Exception,)`.

#### #8/#9 Memory Leaks
- `data_cache` cap 500 Einträge mit LRU-Pruning
- `slippage_log` cap 1000 Einträge

#### #10 Cooldown-Persistenz
`last_closed_at` Dict wird in DB persistiert (`db_save_state`/`db_load_state`).

#### #14 Trail mit fresh ATR
Trail-Block holt 50 frische 5m-Kerzen und berechnet ATR neu für die Trail-Distanz.

#### #15 Delisted Symbol
`02.01.2026/olympus.py`: MATIC → POL.

### NEUE FILTER

#### Regime-Filter (1h Trend)
`get_regime_1h(symbol)`: bull/bear/neutral via 1h EMA50/EMA200 + ADX.
Im Scanner: `if regime == "bull" and mtf_dir == "short": skip` (don't fight the trend).
Über `CFG["require_regime_alignment"]` deaktivierbar.

#### Strategy-Ensemble
`CFG["min_signal_strategies"]` = wieviele Strategien müssen agreement haben (default 1).
Bei 2+ Strategien-Agreement wird Confidence boosted (+0.05 pro extra Strategy).

#### R:R-Filter
`CFG["min_rr_ratio"] = 1.4` - Trades mit ungünstigem TP/SL-Verhältnis werden abgelehnt.

#### Strategy-spezifische Regime-Gates
- `strategy_breakout`: skip wenn `ADX < 25` (kein Breakout in Chop)
- `strategy_breakout`: clean break > 0.5*ATR über Range erforderlich
- `strategy_breakout`: vol_spike-Threshold 2.0x avg (war 1.5x)
- `strategy_scalp`: skip wenn `ADX > 22` (kein Counter-Trend in trending Markt)
- Beide: skip wenn `ATR% > 5%` (extreme Vol)

### SECURITY

#### #13 Webhook Risk-Checks
TradingView-Webhook führt jetzt `check_risk()` und `is_correlated_blocked()` aus.
Lehnt mit HTTP 429 (risk) oder 409 (collision) ab.

### SONSTIGES

- Memory-Cache-Pruning auf `data_cache`
- High-Slippage-Warning bei Trade-Eröffnung (>20bps)
- Mehr Comments mit Bug-Referenzen für zukünftige Wartung

---

## v2.0 - "Bug-Fix-Sweep" - vorher

### 22 Bug-Fixes (ursprüngliche Behauptung)
Siehe Code-Comments mit `# Bug #N` für Verweise. Davon einige (z.B. #16, #20) waren unvollständig
gefixt - in v3.0 nachgebessert.

### 15 New Features
- Multi-Timeframe Confluence (#1)
- Session-aware Sizing (#2)
- Funding-Rate Check (#3)
- Anti-Liquidation Guard (#4)
- Slippage Tracking (#5)
- Dynamic Correlation (#6)
- Drawdown Recovery (#7)
- Chandelier Trailing (#8)
- Health-Monitor mit Auto-Reconnect (#9)
- DB-Persistence (#10)
- Volume Profile (#11)
- RSI Divergence (#12)
- Smart Cooldown (#13)
- Duration-Timeout (#14)
- Equity Snapshots (#15)
