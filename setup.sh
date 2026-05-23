#!/bin/bash
# ============================================================
# Olympus Trading Bot - Installations-Skript
# Automatisches Setup fuer Ubuntu/Debian Linux
# ============================================================
set -e

# Farben fuer Ausgabe
ROT='\033[0;31m'
GRUEN='\033[0;32m'
GELB='\033[1;33m'
BLAU='\033[0;34m'
NC='\033[0m' # Keine Farbe

# Installationsverzeichnis
INSTALL_DIR="$HOME/olympus-bot"
VENV_DIR="$INSTALL_DIR/venv"
LOG_DIR="$INSTALL_DIR/logs"
SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"

# ============================================================
# Hilfsfunktionen
# ============================================================

info() {
    echo -e "${BLAU}[INFO]${NC} $1"
}

erfolg() {
    echo -e "${GRUEN}[OK]${NC} $1"
}

warnung() {
    echo -e "${GELB}[WARNUNG]${NC} $1"
}

fehler() {
    echo -e "${ROT}[FEHLER]${NC} $1"
    exit 1
}

# ============================================================
# Schritt 1: Python-Version pruefen
# ============================================================

info "Pruefe Python-Version..."

if ! command -v python3 &> /dev/null; then
    fehler "Python3 ist nicht installiert. Bitte installiere Python 3.9+ mit: sudo apt install python3 python3-venv python3-pip"
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PYTHON_MAJOR=$(python3 -c 'import sys; print(sys.version_info.major)')
PYTHON_MINOR=$(python3 -c 'import sys; print(sys.version_info.minor)')

if [ "$PYTHON_MAJOR" -lt 3 ] || ([ "$PYTHON_MAJOR" -eq 3 ] && [ "$PYTHON_MINOR" -lt 9 ]); then
    fehler "Python 3.9+ wird benoetigt. Gefunden: Python $PYTHON_VERSION"
fi

erfolg "Python $PYTHON_VERSION gefunden"

# ============================================================
# Schritt 2: Systemabhaengigkeiten pruefen
# ============================================================

info "Pruefe Systemabhaengigkeiten..."

if ! python3 -c "import venv" &> /dev/null; then
    warnung "python3-venv ist nicht installiert."
    echo "Bitte installiere es mit: sudo apt install python3-venv"
    fehler "python3-venv wird benoetigt"
fi

erfolg "Alle Systemabhaengigkeiten vorhanden"

# ============================================================
# Schritt 3: Installationsverzeichnis erstellen
# ============================================================

info "Erstelle Installationsverzeichnis: $INSTALL_DIR"

mkdir -p "$INSTALL_DIR"
mkdir -p "$LOG_DIR"

erfolg "Verzeichnisse erstellt"

# ============================================================
# Schritt 4: Bot-Dateien kopieren
# ============================================================

info "Kopiere Bot-Dateien..."

cp "$SCRIPT_DIR/olympus.py" "$INSTALL_DIR/"
cp "$SCRIPT_DIR/requirements.txt" "$INSTALL_DIR/"

if [ -f "$SCRIPT_DIR/olympus.service" ]; then
    cp "$SCRIPT_DIR/olympus.service" "$INSTALL_DIR/"
fi

erfolg "Bot-Dateien kopiert"

# ============================================================
# Schritt 5: Virtuelle Umgebung erstellen
# ============================================================

info "Erstelle virtuelle Python-Umgebung..."

if [ -d "$VENV_DIR" ]; then
    warnung "Virtuelle Umgebung existiert bereits. Wird uebersprungen."
else
    python3 -m venv "$VENV_DIR"
    erfolg "Virtuelle Umgebung erstellt: $VENV_DIR"
fi

# ============================================================
# Schritt 6: Abhaengigkeiten installieren
# ============================================================

info "Installiere Python-Abhaengigkeiten (kann einige Minuten dauern)..."

"$VENV_DIR/bin/pip" install --upgrade pip --quiet
"$VENV_DIR/bin/pip" install -r "$INSTALL_DIR/requirements.txt" --quiet

erfolg "Alle Abhaengigkeiten installiert"

# ============================================================
# Schritt 7: .env-Datei erstellen
# ============================================================

info "Konfiguriere Umgebungsvariablen..."

if [ -f "$INSTALL_DIR/.env" ]; then
    warnung ".env-Datei existiert bereits. Wird nicht ueberschrieben."
else
    cp "$SCRIPT_DIR/.env.example" "$INSTALL_DIR/.env"
    chmod 600 "$INSTALL_DIR/.env"
    erfolg ".env-Datei erstellt (aus .env.example)"
    warnung "WICHTIG: Bitte bearbeite $INSTALL_DIR/.env mit deinen API-Schluesseln!"
fi

# ============================================================
# Schritt 8: Systemd-Service installieren
# ============================================================

info "Installiere Systemd-Service..."

SYSTEMD_USER_DIR="$HOME/.config/systemd/user"
mkdir -p "$SYSTEMD_USER_DIR"

# Service-Datei anpassen (User-Service braucht kein User=%i)
cat > "$SYSTEMD_USER_DIR/olympus-bot.service" << EOF
[Unit]
Description=Olympus Crypto Trading Bot - Bitget Futures
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=$VENV_DIR/bin/python3 $INSTALL_DIR/olympus.py
Restart=on-failure
RestartSec=10
StartLimitIntervalSec=300
StartLimitBurst=5

# Umgebungsvariablen aus .env laden
EnvironmentFile=$INSTALL_DIR/.env

# Ressourcenlimits
LimitNOFILE=65536

# Sicherheitseinstellungen
PrivateTmp=true
NoNewPrivileges=true

# Logging
StandardOutput=journal
StandardError=journal
SyslogIdentifier=olympus-bot

[Install]
WantedBy=default.target
EOF

# Systemd neu laden
systemctl --user daemon-reload 2>/dev/null || warnung "systemctl daemon-reload fehlgeschlagen (evtl. kein systemd vorhanden)"

erfolg "Systemd-Service installiert"

# ============================================================
# Schritt 9: Berechtigungen setzen
# ============================================================

info "Setze Dateiberechtigungen..."

chmod 700 "$INSTALL_DIR"
chmod 600 "$INSTALL_DIR/.env" 2>/dev/null || true
chmod 644 "$INSTALL_DIR/olympus.py"
chmod 755 "$LOG_DIR"

erfolg "Berechtigungen gesetzt"

# ============================================================
# Schritt 10: Abschluss und Anweisungen
# ============================================================

echo ""
echo -e "${GRUEN}============================================================${NC}"
echo -e "${GRUEN} Installation erfolgreich abgeschlossen!${NC}"
echo -e "${GRUEN}============================================================${NC}"
echo ""
echo -e "${BLAU}Naechste Schritte:${NC}"
echo ""
echo -e "  1. ${GELB}API-Schluessel konfigurieren:${NC}"
echo "     nano $INSTALL_DIR/.env"
echo ""
echo -e "  2. ${GELB}Bot manuell testen:${NC}"
echo "     $VENV_DIR/bin/python3 $INSTALL_DIR/olympus.py"
echo ""
echo -e "  3. ${GELB}Bot als Service starten:${NC}"
echo "     systemctl --user start olympus-bot"
echo ""
echo -e "  4. ${GELB}Bot beim Systemstart automatisch starten:${NC}"
echo "     systemctl --user enable olympus-bot"
echo "     loginctl enable-linger \$(whoami)"
echo ""
echo -e "  5. ${GELB}Bot-Status pruefen:${NC}"
echo "     systemctl --user status olympus-bot"
echo ""
echo -e "  6. ${GELB}Logs anzeigen:${NC}"
echo "     journalctl --user -u olympus-bot -f"
echo ""
echo -e "${BLAU}Installationsverzeichnis:${NC} $INSTALL_DIR"
echo -e "${BLAU}Logs-Verzeichnis:${NC}         $LOG_DIR"
echo -e "${BLAU}Virtuelle Umgebung:${NC}       $VENV_DIR"
echo ""
echo -e "${GELB}WICHTIG: Vergiss nicht, deine API-Schluessel in der .env-Datei einzutragen!${NC}"
echo ""
