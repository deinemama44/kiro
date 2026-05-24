# OLYMPUS Backtest & Analysis

Backtest-Engine die den Bot 1:1 auf realen Bitget OHLCV-Daten simuliert. Erlaubt
A/B-Testing der Bot-Logik gegen Bug-Fixes ohne Risiko echten Kapitals.

## Schnellstart

```bash
# 1. Real Bitget OHLCV Daten holen (12 Symbole, 60d, 5m+1h)
python3 fetch_data.py
# → schreibt CSVs nach data/

# 2. Original Bot-Logik vs. mit Sizing-Fix vergleichen
python3 backtest.py --version both

# 3. Strict-Filter Variante
python3 backtest_smart.py

# 4. Production-Default (BALANCED)
python3 backtest_balanced.py
```

## Backtest-Ergebnisse (60d, $1000 Start, 12 Symbole)

| Profile  | Total Return | Max DD | Trades | WR    |
|----------|-------------:|-------:|-------:|------:|
| RAW      | -25.52%      | 42.51% | 12     | 41.7% |
| FIXED    | -35.08%      | 36.01% | 55     | 10.9% |
| SMART    | -2.18%       |  3.00% | 3      | 33.3% |
| BALANCED | -6.37%       | 15.05% | 19     | 26.3% |
| Buy & Hold | +4.05%     | -      | -      | -     |

![Equity Curves](equity_curves.png)
![Drawdowns](drawdowns.png)

## Engine-Notes

- **Faithful**: indicators und strategies sind 1:1 Kopien aus `../olympus.py`
- **Realistisch**: simulates fees (0.06% taker) + slippage (5bps)
- **Bar-Walk**: iteriert über 5m-Kerzen, prüft pro Bar high/low gegen SL/TP
- **MTF**: nutzt 5m + 1h timeframes (Bot nutzt zusätzlich 15m, hier vereinfacht)
- **Korrelation**: rollendes 30-Bar-Fenster auf 1h
- **Cooldown / Heat / Drawdown / Recovery**: alles wie im Bot

## Limitierungen

- Keine Funding-Rate-Effekte (Bitget Funding-Payments alle 8h)
- Keine Order-Book-Tiefe (slippage als fixed bps approximiert)
- 1m-Timeframe nicht enthalten (Bot nutzt im Live-Modus)
- Keine ML-Komponente (Backtest ist deterministisch)
- 60 Tage = nicht alle Marktregime abgedeckt (kein 2024-Bull-Run, kein 2022-Bear)

## Output-Files

- `trades_<version>.csv` - Komplette Trade-Liste
- `equity_<version>.csv` - Equity-Kurve über Zeit
- `report_<version>.json` - Aggregierte Metriken
