# OLYMPUS Crypto Trading Bot v2.0

## Aktueller Stand (25.05.2026)

- Bot startet erfolgreich
- Database initialized
- Exchange ready, 18 Symbole verbunden (Bitget)
- ML-Modell geladen (von Disk)
- Dashboard laeuft auf Port 8080
- Webhook laeuft auf Port 8081
- Telegram-Bot verbunden (Polling aktiv)

## Bekannte Fehler (vorher)

- **Telegram Conflict Error** ("terminated by other getUpdates request")
  - GELOEST durch Beenden doppelter Instanzen
- **Bitget Order-Fehler Code 40774**: "The order type for unilateral position must also be the unilateral position type"
  - Betroffen: APT/USDT, AVAX/USDT, POL/USDT

## Offene Warnings

- **PTBUserWarning**: No `JobQueue` set up (optional, fix mit `pip install "python-telegram-bot[job-queue]"`)

## PnL

- 0.00 (Restored: pnl=0.00, losses=0, wins=0)
