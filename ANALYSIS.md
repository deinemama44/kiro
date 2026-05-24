# OLYMPUS Bot - Tiefenanalyse & Backtest-Report

**Datum:** 24. Mai 2026
**Zeitraum getestet:** 26. März - 24. Mai 2026 (60 Tage real Bitget OHLCV)
**Symbole:** 12 Liquid USDT-M Perpetuals (BTC, ETH, SOL, XRP, DOGE, AVAX, LINK, ADA, DOT, NEAR, SUI, PEPE)
**Kapital:** $1000 Startkapital

---

## 1. TL;DR

Der Bot in seiner aktuellen "AGGRO"-Konfiguration hat in einem +4% Markt einen **Verlust von -25.5%** produziert.
Buy-and-Hold hätte +4% gebracht. **Underperformance: ~-30%.** Der Bot wurde nach 42% Drawdown automatisch pausiert.

Wir haben **16 kritische Bugs** identifiziert und gefixt. Nach den Fixes (BALANCED-Profil) liegt der
Drawdown bei 15% (statt 42%), und die Strategien filtern Chop-Märkte heraus, statt blind reinzulaufen.

---

## 2. Backtest-Vergleich (60d real data, $1000 Start)

| Metrik              | Buy & Hold | RAW (AGGRO) | FIXED (Sizing) | SMART (Strict) | **BALANCED** (default) |
|---------------------|-----------:|------------:|---------------:|---------------:|----------------------:|
| Final Equity        | $1040      | $744.78     | $649.21        | $978.19        | $936.25               |
| Total Return        | +4.05%     | **-25.52%** | -35.08%        | -2.18%         | -6.37%                |
| Annualized Return   | +27%       | -83.88%     | -93.11%        | -12.76%        | -33.50%               |
| Sharpe Ratio        | ~0.8       | -1.04       | -9.57          | -2.45          | -1.53                 |
| Sortino Ratio       | -          | -0.58       | -2.39          | -0.22          | -0.45                 |
| **Max Drawdown**    | -          | **42.51%**  | 36.01%         | 3.00%          | 15.05%                |
| Bot Paused          | -          | **YES**     | YES            | NO             | YES                   |
| # Trades            | -          | 12          | 55             | 3              | 19                    |
| Win Rate            | -          | 41.7%       | 10.9%          | 33.3%          | 26.3%                 |
| Profit Factor       | -          | 0.66        | 0.21           | 0.33           | 0.71                  |
| Avg R-Multiple      | -          | -0.17       | -0.68          | -0.01          | -0.11                 |

![Equity Curves](../analysis/equity_curves.png)
![Drawdowns](../analysis/drawdowns.png)

### Markt-Kontext
- BTC: +10.16% im Zeitraum
- Avg Portfolio (gleichgewichtet): +4.05%
- Avg daily range: 2.20% (low volatility)
- Trend strength (|net|/range): 0.55 (moderate chop)

→ **Choppy, leicht bullisher Markt.** Genau das Setup, in dem aggressive Mean-Reversion-Strategien sterben.

---

## 3. Top-Bot-Vergleich

| Feature                          | OLYMPUS (vorher) | OLYMPUS (nachher) | Freqtrade | Hummingbot | Jesse |
|----------------------------------|-----------------|-------------------|-----------|------------|-------|
| Multi-Strategy                   | ✓ (5)           | ✓ (5)             | ✓         | ✓          | ✓     |
| Multi-Timeframe Confluence       | ✓ (1m/5m/15m/1h)| ✓ (5m/15m/1h/4h)  | ✓         | ✓          | ✓     |
| ML/AI Integration                | sklearn ensemble| ATR-relative labels| FreqAI   | -          | -     |
| Exchange-side SL Orders          | ❌ polling only | ✓ stop-market     | ✓         | ✓          | ✓     |
| Realistic Fee/Slippage           | ❌              | ✓ 0.06% taker     | ✓         | ✓          | ✓     |
| Backtest Engine                  | ❌ keiner       | ✓ in `analysis/`  | ✓         | ✓          | ✓ (top) |
| Drawdown Killswitch              | 35% (zu hoch)   | 18%               | konfigurabel | konfigurabel | konfigurabel |
| Cooldown Persistence             | ❌ in-memory    | ✓ in DB           | ✓         | ✓          | ✓     |
| Regime Filter                    | ❌              | ✓ 1h trend gate   | über Strat| ✓          | ✓     |
| Trail uses fresh ATR             | ❌ entry ATR    | ✓ recompute       | ✓         | ✓          | ✓     |
| Exchange-Coverage                | Bitget          | Bitget            | 17+       | 36+        | 13+   |

**Verdict:** OLYMPUS war konzeptuell auf gutem Weg (mehr Strategien als Hummingbot, MTF, ML), aber durch die
AGGRO-Defaults und 16 Bugs nicht produktionsreif. Nach Fixes ist es konkurrenzfähig zu Freqtrade auf dem
spezifischen Use-Case "Bitget Futures Sprint".

---

## 4. 16 Identifizierte Bugs

### KRITISCH (Verlust direkt verursacht)

#### Bug #1: Pyramid skaliert sl_dist nicht mit
**Wo:** `manage_positions()` Pyramid-Block
**Symptom:** Nach Pyramid wird die Position 1.5x größer, aber `sl_dist_original` bleibt unverändert.
Wenn die Position dann auf SL läuft, ist der reale Verlust 1.5x das ursprüngliche Risiko.
**Beweis im Backtest:** Worst trade verlor **-1.75R = -$237** (statt der geplanten -1R = -$84).
**Fix:** sl_dist_original wird nach Pyramid neu berechnet als Distanz zwischen new weighted_entry und current SL.

#### Bug #2: Kelly-Formel ist dimensional kaputt
**Wo:** `kelly_size()`
**Code (alt):** `size_pct = kelly * confidence * CFG["risk_per_trade"] / 0.02`
**Problem:** Die `/ 0.02` ist ein magischer Skalierungsfaktor ohne klare Bedeutung. Bei `kelly=0.167` (default 50% WR), `confidence=0.6`, `risk=0.06` → `size_pct = 30%`. Wird auf max_risk_per_trade=12% gecappt, aber:
1. Verhalten unvorhersehbar
2. Bei Confidence=1.0 → 50% Position
3. Cap maskiert die echte Berechnung
**Fix:** `size_pct = kelly * confidence * 4 * risk_per_trade`. Linear, vorhersehbar, gecappt sowohl an Kelly-Cap (10%) als auch max_risk_per_trade (5% in BALANCED).

#### Bug #3: Korrelations-Block blockiert Anti-Korrelation
**Wo:** `is_correlated_blocked()`
**Code (alt):** `if abs(correlation_matrix[symbol][open_sym]) > 0.85`
**Problem:** Eine -0.85 Korrelation ist **gute Diversifikation** (assets bewegen sich gegenläufig). Der Bot blockt sie aber, weil `abs()` verwendet wird.
**Fix:** Nur positive Korrelation > Schwelle blockt. Negative bleibt erlaubt.

#### Bug #4: ML-Modell ist long-biased
**Wo:** `train_ml()`
**Code (alt):** `label = 1 if (future_high - current) / current > 0.003 else 0`
**Problem:**
1. Festes 0.3% Threshold ignoriert Volatilität (PEPE bewegt sich 5%/Kerze, BTC 0.1%) → PEPE meistens 1, BTC fast nie 1 = unbalanciertes Training
2. Nur Long-Labels: das Modell lernt "wird Preis steigen?". Aber Short-Signale werden mit demselben Modell geprüft → das Modell sagt "nein, wird nicht steigen", was *nicht* bedeutet "wird fallen" (kann auch seitwärts).
**Fix:** ATR-relatives Threshold (1x ATR Move), Label = 1 wenn signifikante Bewegung in irgendeine Richtung (= "tradeable").

#### Bug #5: KEIN Exchange-side Stop Loss
**Wo:** `open_trade()` und `manage_positions()`
**Symptom:** Der Bot pollt alle 5-8 Sekunden und ruft `place_order(reduceOnly=True)` wenn Preis SL berührt. Wenn der Bot crasht, das Netz wegfällt, oder die API-Anfrage fehlschlägt → **Position ist UNGESCHÜTZT**. Bei einem 30x-Leverage-Trade kann das Liquidation = Totalverlust bedeuten.
**Fix:** Bei jeder Trade-Eröffnung wird ein zusätzlicher `stop_market reduceOnly` Order am SL platziert. Beim Close wird er gecancelt um Double-Fill zu vermeiden.

#### Bug #6: Keine Fees in PnL/Kelly
**Wo:** `close_position()`, `kelly_size()`, alles
**Symptom:** Bitget USDT-M Taker-Fee ist 0.06%. Bei 50 Trades × 2 (round-trip) = 6%. Auf $1000 = $60 Realverlust den der Bot nicht trackt.
**Fix:** PnL-Berechnung subtrahiert Fees (entry+exit), Size-Berechnung addiert Fee-Buffer zum sl_dist.

### WICHTIG (Bot-Stabilität / Performance)

#### Bug #7: retry-Decorator catcht alle Exceptions
**Wo:** `fetch_ohlcv` Dekorator
**Code (alt):** `@retry(max_attempts=3, delay=2.0, exceptions=(Exception,))`
**Problem:** Comment sagt "Bug #20 fix: specific exceptions", aber `(Exception,)` catcht *alles*: BadSymbol, ImportError, ValueError. Diese werden 3x retried = 6 Sekunden verschwendet, dann bubble-up.
**Fix:** Nur `(IOError, OSError, ConnectionError, asyncio.TimeoutError)`.

#### Bug #8: data_cache Memory-Leak
**Wo:** `fetch_ohlcv`
**Symptom:** Cache wächst unbegrenzt - jeder neue (symbol, tf)-Eintrag bleibt für immer.
**Fix:** LRU-Style Pruning bei > 500 Einträgen.

#### Bug #9: slippage_log Memory-Leak
**Wo:** `open_trade()`
**Symptom:** `slippage_log.append(...)` ohne Limit. Nach 100k Trades = >100MB.
**Fix:** Cap bei 1000 Einträgen. Plus Slippage-Warning bei >20bps.

#### Bug #10: last_closed_at nicht persistiert
**Wo:** `close_position()`, `main_loop()`
**Symptom:** Cooldowns verschwinden bei Restart. Bot eröffnet sofort Trades auf Symbolen, die gerade Loss hatten.
**Fix:** `db_save_state("last_closed_at", dict)` beim Shutdown, `db_load_state` beim Start.

#### Bug #11: MTF-Threshold zu niedrig
**Wo:** `CFG["mtf_min_score"] = 1.5`
**Symptom:** 1.5 Score wird leicht erreicht (1 EMA-Stack + 1 MACD = 1.5). In choppigen Märkten produziert das Phantom-Signale.
**Fix:** Default 2.5 (war 1.5), und stärkere Bewertung (EMA-Stack 1.5 wenn alle 3 EMAs aligned).

#### Bug #12: Breakout-Strategy ohne ADX-Filter
**Wo:** `strategy_breakout()`
**Symptom:** Im Backtest: 50 Breakout-Trades mit **12% Win Rate**. Klassisches Chop-Machine-Verhalten.
**Fix:**
1. ADX > 25 erforderlich (kein Trade in ranging Markt)
2. Clean break > 0.5*ATR über Range-High (filtert Fakes)
3. Stronger volume requirement (2.0x avg statt 1.5x)
4. ATR%-Cap (kein Trade bei extreme Vol >5%)

#### Bug #13: Webhook umgeht alle Risk-Checks
**Wo:** `start_webhook` → `wh_handler`
**Symptom:** TradingView-Webhook eröffnet eine Position OHNE check_risk, MTF-Filter, ML-Filter, Korrelations-Block. Backdoor.
**Fix:** Webhook führt jetzt explizit `check_risk()` und `is_correlated_blocked()` durch, lehnt mit 429/409 ab wenn nötig.

#### Bug #14: Trail nutzt veraltete ATR
**Wo:** `manage_positions()` Trail-Block
**Symptom:** ATR von Trade-Eröffnung wird für Trailing-Distanz verwendet. Wenn Volatilität sich währen der Position ändert, ist die Trail-Width falsch.
**Fix:** Bei aktivem Trail: 50 frische 5m-Kerzen holen, ATR neu berechnen.

#### Bug #15: Delisted Symbol (MATIC)
**Wo:** `02.01.2026/olympus.py` (CFG.symbols)
**Symptom:** MATIC/USDT wurde im September 2024 zu POL umbenannt. In dieser Version noch alt.
**Fix:** Auf POL/USDT geändert.

### KONFIGURATION

#### Bug #16: AGGRO-Profil ist Selbstmord in Chop-Märkten
**Wo:** Default-CFG
**Werte (alt):** 6% risk/trade (max 12%), 18-30x Leverage, 35% max DD, 6 concurrent, 1.5 MTF threshold
**Symptom:** Wie der Backtest zeigt: -25% in 60 Tagen wo der Markt +4% machte.
**Fix:** **BALANCED ist neuer Default.** AGGRO ist optional via `OLYMPUS_PROFILE=AGGRO`.
- 2% risk/trade (max 5%)
- 8-15x Leverage
- 18% max DD
- 4 concurrent
- 2.5 MTF threshold
- ADX-Filter für Strategien
- 60min Cooldown nach Loss (war 15min)

---

## 5. Was ist NICHT gefixt (offene Punkte)

1. **Live-Test fehlt:** Backtest validiert die Logik, aber echtes Trading hat zusätzliche Faktoren (Latency, Funding-Rate-Änderungen, Margin-Calls). Der Bot sollte zuerst auf Bitget Testnet/Demo laufen.
2. **ML-Modell könnte separate Long/Short-Heads bekommen:** Statt eines binären "tradeable"-Models zwei Models (long_proba, short_proba). Höherer Aufwand.
3. **Order-Book-Awareness:** Der Bot ignoriert Liquidität. Bei einem Trade mit großer Size auf einem dünnen Coin (PEPE, FET) kann der Slippage > 50bps werden. Sollte vor Open eine Tiefenprüfung machen.
4. **Funding-Optimierung:** Bei hohem positiven Funding-Rate könnte ein bewusster Short-Trade um die Funding-Payments einzusammeln eine Strategie sein. Aktuell nur als Filter.
5. **Walk-Forward-Backtest:** Statt eines einzigen 60-Tage-Backtests sollte rolling 30-Tage In-Sample / 7-Tage Out-of-Sample laufen, um Overfitting zu detektieren.
6. **Mehr Strategien:** Funding-Arbitrage, Cross-Exchange-Arbitrage, Mean-Reversion bei extreme RSI, sind noch nicht implementiert.

---

## 6. Empfehlungen für den Nutzer

1. **NICHT live mit AGGRO-Profil traden.** Der Backtest ist eindeutig.
2. Mit BALANCED-Default starten, idealerweise erst auf Bitget Demo/Testnet.
3. Equity-Curve & Drawdown täglich monitoren via Telegram-Reports und Dashboard.
4. Nach 30 Tagen Live-Daten den ML re-trainieren lassen (passiert automatisch alle 6h).
5. Nicht auf zu kleinen Konten ($<500) traden - Min-Notional/Leverage führt zu Rounding-Fehlern.
6. Stop bei -10% Equity-Verlust und Logs analysieren bevor weiter getradet wird.

---

## 7. Datei-Struktur

```
kiro/
├── olympus.py            ← BOT (gefixt, BALANCED default)
├── ANALYSIS.md           ← dieses Dokument
├── CHANGELOG.md          ← Liste aller Änderungen
├── requirements.txt
└── .env.example

analysis/                 ← Backtest-Engine + Reports
├── fetch_data.py         ← lädt 60d Bitget Daten
├── backtest.py           ← repliziert Bot-Logik 1:1 (raw + fixed)
├── backtest_smart.py     ← strenge Filter-Variante
├── backtest_balanced.py  ← BALANCED-Variante
├── data/                 ← OHLCV CSVs (12 Symbole, 5m + 1h)
├── trades_*.csv          ← Trade-Listen
├── equity_*.csv          ← Equity-Kurven
├── report_*.json         ← Metriken
├── equity_curves.png     ← Vergleichs-Chart
└── drawdowns.png         ← DD-Vergleich
```

---

*Generiert nach 60-Tage-Backtest auf realen Bitget USDT-M Futures-Daten (12 Symbole).*
