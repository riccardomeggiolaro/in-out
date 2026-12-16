#!/bin/bash
# =============================================================================
# Installa il servizio oracle-csv per in-out (Debian 13):
#   CSV delle pesate (cartella monitorata) -> Oracle PESA_BA.ARCHIVIO
#
# Lo script lavora sulla cartella in cui si trova (quella con oracle.py),
# ovunque essa sia. Se sposti la cartella, rilancia l'installer.
#
# Cosa fa:
#   1. installa i pacchetti di sistema (python3, python3-venv)
#   2. crea il venv .venv nella cartella e installa oracledb + watchdog
#   3. chiede le variabili (cartella CSV, connessione Oracle, ...) e le
#      salva in .env, letto da oracle.py (se esiste già propone i valori attuali)
#   4. crea e avvia oracle-csv.service (sempre attivo, riavvio automatico)
#
# Uso:
#   sudo ./install-debian13.sh                # installa / aggiorna
#   sudo ./install-debian13.sh --reconfigure  # richiede di nuovo le variabili
#   sudo ./install-debian13.sh --uninstall    # rimuove il servizio
# =============================================================================
set -euo pipefail

SERVICE_NAME="oracle-csv"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
VENV_DIR="$APP_DIR/.venv"
ENV_FILE="$APP_DIR/.env"
SCRIPT="$APP_DIR/oracle.py"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[OK]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

if [ "$(id -u)" -ne 0 ]; then
    error "Lancia lo script come root: sudo $0"
    exit 1
fi

RECONFIGURE=0
case "${1:-}" in
    --uninstall)
        systemctl disable --now "${SERVICE_NAME}.service" 2>/dev/null || true
        rm -f "$SERVICE_FILE"
        systemctl daemon-reload
        info "Servizio ${SERVICE_NAME} rimosso."
        echo "    La cartella $APP_DIR (script, .venv, .env) non è stata toccata."
        exit 0
        ;;
    --reconfigure) RECONFIGURE=1 ;;
    "") ;;
    *) error "Opzione sconosciuta: $1"; exit 1 ;;
esac

if [ ! -f "$SCRIPT" ]; then
    error "oracle.py non trovato in $APP_DIR"
    exit 1
fi

# -----------------------------------------------------------------------------
# Controllo sistema operativo
# -----------------------------------------------------------------------------
if [ -f /etc/os-release ]; then
    . /etc/os-release
    if [ "${ID:-}" != "debian" ] || [ "${VERSION_ID:-}" != "13" ]; then
        warn "Script pensato per Debian 13. Sistema rilevato: ${PRETTY_NAME:-sconosciuto}"
        read -r -p "Vuoi continuare comunque? (s/n) " REPLY
        [[ "$REPLY" =~ ^[Ss]$ ]] || exit 1
    fi
fi

echo "Cartella di installazione: $APP_DIR"

# -----------------------------------------------------------------------------
# 1. Pacchetti di sistema
# -----------------------------------------------------------------------------
MISSING=()
for pkg in python3 python3-venv; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed" || MISSING+=("$pkg")
done
if [ ${#MISSING[@]} -gt 0 ]; then
    echo "Installazione pacchetti: ${MISSING[*]}"
    apt-get update -qq
    apt-get install -y "${MISSING[@]}"
fi
info "Pacchetti di sistema presenti"

# -----------------------------------------------------------------------------
# 2. Virtualenv + dipendenze
# -----------------------------------------------------------------------------
# Un venv copiato o spostato da un'altra cartella ha gli script (pip, ...)
# che puntano ancora al vecchio percorso: in quel caso lo ricreiamo.
if [ -d "$VENV_DIR" ]; then
    if ! "$VENV_DIR/bin/python3" -c "import sys" 2>/dev/null \
       || ! head -n 1 "$VENV_DIR/bin/pip" 2>/dev/null | grep -qF "#!$VENV_DIR/bin/python"; then
        warn "Il venv in $VENV_DIR è stato copiato da un'altra cartella o è danneggiato: lo ricreo"
        rm -rf "$VENV_DIR"
    fi
fi
if [ ! -x "$VENV_DIR/bin/python3" ]; then
    echo "Creazione venv in $VENV_DIR..."
    python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python3" -m pip install -q --upgrade pip
"$VENV_DIR/bin/python3" -m pip install -q -r "$APP_DIR/requirements.txt"
if ! "$VENV_DIR/bin/python3" -c "import oracledb, watchdog" 2>/dev/null; then
    error "oracledb/watchdog installati ma non importabili. Controlla: $VENV_DIR/bin/python3 -c 'import oracledb, watchdog'"
    exit 1
fi
info "Venv pronto con oracledb e watchdog"

# -----------------------------------------------------------------------------
# 3. Variabili -> .env (letto da oracle.py)
# -----------------------------------------------------------------------------
# Legge una variabile dal .env esistente (toglie gli apici esterni)
env_value() {
    [ -f "$ENV_FILE" ] || return 0
    { grep -E "^\s*(export\s+)?$1=" "$ENV_FILE" || true; } | tail -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]\s*$//"
}

# Scrive KEY=valore. Il .env è letto da oracle.py, che toglie solo gli apici
# esterni: apici singoli, oppure doppi se il valore contiene un apice singolo.
env_line() {
    local key="$1" val="$2" q="'"
    [[ "$val" == *"'"* ]] && q='"'
    printf '%s=%s%s%s\n' "$key" "$q" "$val" "$q"
}

# ask VAR "Domanda" "default"  -> chiede il valore, Invio = default
ask() {
    local var="$1" prompt="$2" def="$3" ans
    read -r -p "  $prompt [$def]: " ans
    printf -v "$var" '%s' "${ans:-$def}"
}

if [ ! -f "$ENV_FILE" ] || [ "$RECONFIGURE" = "1" ]; then
    CUR_WATCH_DIR="$(env_value WATCH_DIR)";   CUR_WATCH_DIR="${CUR_WATCH_DIR:-/var/opt/in-out/csv}"
    CUR_ERROR_DIR="$(env_value ERROR_DIR)"
    CUR_LOG_LEVEL="$(env_value LOG_LEVEL)";   CUR_LOG_LEVEL="${CUR_LOG_LEVEL:-INFO}"
    CUR_ORA_DSN="$(env_value ORA_DSN)";       CUR_ORA_DSN="${CUR_ORA_DSN:-localhost:1521/XEPDB1}"
    CUR_ORA_USER="$(env_value ORA_USER)";     CUR_ORA_USER="${CUR_ORA_USER:-PESA_BA}"
    CUR_ORA_PASS="$(env_value ORA_PASS)"
    CUR_ORA_SCHEMA="$(env_value ORA_SCHEMA)"; CUR_ORA_SCHEMA="${CUR_ORA_SCHEMA:-PESA_BA}"

    echo
    echo "Configurazione (salvata in $ENV_FILE, Invio = valore tra parentesi):"
    ask WATCH_DIR  "Cartella CSV da monitorare" "$CUR_WATCH_DIR"
    ask ERROR_DIR  "Cartella file in errore (vuoto = <cartella CSV>/errori)" "$CUR_ERROR_DIR"
    while true; do
        ask LOG_LEVEL "Livello log (DEBUG/INFO/WARNING/ERROR)" "$CUR_LOG_LEVEL"
        LOG_LEVEL="${LOG_LEVEL^^}"
        [[ "$LOG_LEVEL" =~ ^(DEBUG|INFO|WARNING|ERROR)$ ]] && break
        warn "Valore non valido: $LOG_LEVEL"
    done
    echo
    echo "  Connessione Oracle:"
    ask ORA_DSN    "DSN (host:porta/servizio)" "$CUR_ORA_DSN"
    ask ORA_USER   "Utente" "$CUR_ORA_USER"
    while true; do
        if [ -n "$CUR_ORA_PASS" ]; then
            read -r -s -p "  Password (Invio = mantieni quella attuale): " ORA_PASS; echo
            ORA_PASS="${ORA_PASS:-$CUR_ORA_PASS}"
        else
            read -r -s -p "  Password: " ORA_PASS; echo
        fi
        [ -n "$ORA_PASS" ] && break
        warn "La password non può essere vuota"
    done
    ask ORA_SCHEMA "Schema della tabella ARCHIVIO" "$CUR_ORA_SCHEMA"

    umask 077
    {
        echo "# Configurazione oracle-csv (generata da $(basename "$0"))"
        env_line WATCH_DIR  "$WATCH_DIR"
        env_line ERROR_DIR  "$ERROR_DIR"
        env_line LOG_LEVEL  "$LOG_LEVEL"
        env_line ORA_DSN    "$ORA_DSN"
        env_line ORA_USER   "$ORA_USER"
        env_line ORA_PASS   "$ORA_PASS"
        env_line ORA_SCHEMA "$ORA_SCHEMA"
    } > "$ENV_FILE"
    unset ORA_PASS CUR_ORA_PASS
    info "Salvato $ENV_FILE"
else
    info "Uso il file .env esistente: $ENV_FILE (per cambiarlo: --reconfigure)"
fi
chown root:root "$ENV_FILE"
chmod 600 "$ENV_FILE"

WATCH_DIR="$(env_value WATCH_DIR)"
WATCH_DIR="${WATCH_DIR:-/var/opt/in-out/csv}"
mkdir -p "$WATCH_DIR"
info "Cartella CSV: $WATCH_DIR"

# -----------------------------------------------------------------------------
# 4. Servizio systemd
# -----------------------------------------------------------------------------
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=CSV pesate in-out -> Oracle ARCHIVIO
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
Group=root
WorkingDirectory=$APP_DIR
Environment=ORACLE_ENV_FILE=$ENV_FILE
ExecStart=$VENV_DIR/bin/python3 $SCRIPT
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service" >/dev/null
systemctl restart "${SERVICE_NAME}.service"
sleep 3
if systemctl is-active --quiet "${SERVICE_NAME}.service"; then
    info "Servizio ${SERVICE_NAME} attivo"
else
    warn "Il servizio ${SERVICE_NAME} non è partito (connessione Oracle?), controlla il log qui sotto."
    warn "Per correggere le variabili: sudo $APP_DIR/$(basename "$0") --reconfigure"
fi
journalctl -u "${SERVICE_NAME}.service" -n 10 --no-pager || true

cat <<EOF

Comandi utili:
  Stato:              systemctl status ${SERVICE_NAME}.service
  Log in tempo reale: journalctl -u ${SERVICE_NAME}.service -f
  Riavvia:            sudo systemctl restart ${SERVICE_NAME}.service
  Cambia variabili:   sudo $APP_DIR/$(basename "$0") --reconfigure
  Disinstalla:        sudo $APP_DIR/$(basename "$0") --uninstall
EOF
