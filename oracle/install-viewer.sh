#!/bin/bash
# =============================================================================
# Installa il viewer web dell'archivio pesate (viewer.py) come servizio
# oracle-viewer: una pagina, in sola lettura, per controllare i dati di
# PESA_BA.ARCHIVIO dal browser, anche da un altro PC.
#
# Usa il .venv e il .env di oracle-csv (lancia prima install-debian13.sh).
# Variabili del .env usate (se mancano: valori di default, la password viene
# generata e salvata nel .env):
#   VIEWER_PORT  porta della pagina        default 8090
#   VIEWER_HOST  indirizzo di ascolto      default 0.0.0.0 (tutta la rete)
#   VIEWER_USER  utente della pagina       default admin
#   VIEWER_PASS  password della pagina     generata se manca
#
# Il servizio gira con un utente temporaneo di systemd (non root), con il
# filesystem in sola lettura; il .env gli arriva come credenziale.
#
# Uso:
#   sudo ./install-viewer.sh              # installa / aggiorna
#   sudo ./install-viewer.sh --uninstall  # rimuove il servizio
# =============================================================================
set -euo pipefail
export LC_ALL=C LANG=C

SERVICE_NAME="oracle-viewer"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
VENV_DIR="$APP_DIR/.venv"
ENV_FILE="$APP_DIR/.env"
SCRIPT="$APP_DIR/viewer.py"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[OK]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
step()  { echo; echo "=== $1"; }

if [ "$(id -u)" -ne 0 ]; then
    error "Lancia lo script come root: sudo $0"
    exit 1
fi

case "${1:-}" in
    --uninstall)
        systemctl disable --now "${SERVICE_NAME}.service" 2>/dev/null || true
        rm -f "$SERVICE_FILE"
        systemctl daemon-reload
        info "Servizio ${SERVICE_NAME} rimosso (le variabili VIEWER_* nel .env sono rimaste)."
        exit 0
        ;;
    "") ;;
    *) error "Opzione sconosciuta: $1"; exit 1 ;;
esac

# Legge una variabile dal .env (toglie gli apici esterni)
env_value() {
    [ -f "$ENV_FILE" ] || return 0
    { grep -E "^\s*(export\s+)?$1=" "$ENV_FILE" || true; } | tail -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]\s*$//"
}

# Imposta KEY=valore nel .env, mantenendo proprietario e permessi del file
env_set() {
    local key="$1" val="$2" q="'" tmp owner mode
    [[ "$val" == *"'"* ]] && q='"'
    owner="$(stat -c %u:%g "$ENV_FILE")"; mode="$(stat -c %a "$ENV_FILE")"
    tmp="$(mktemp "$ENV_FILE.XXXXXX")"
    { grep -vE "^\s*(export\s+)?$key=" "$ENV_FILE" || true; } > "$tmp"
    printf '%s=%s%s%s\n' "$key" "$q" "$val" "$q" >> "$tmp"
    chown "$owner" "$tmp"; chmod "$mode" "$tmp"
    mv "$tmp" "$ENV_FILE"
}

# -----------------------------------------------------------------------------
# Controlli
# -----------------------------------------------------------------------------
step "Viewer web: controlli"
[ -f "$SCRIPT" ]   || { error "$SCRIPT non trovato"; exit 1; }
[ -f "$ENV_FILE" ] || { error "$ENV_FILE non trovato: lancia prima ./install-debian13.sh"; exit 1; }
if ! "$VENV_DIR/bin/python3" -c "import oracledb" 2>/dev/null; then
    error "Il venv $VENV_DIR non ha oracledb: lancia prima ./install-debian13.sh"
    exit 1
fi
[ -n "$(env_value ORA_PASS)" ] || { error "ORA_PASS vuota nel .env"; exit 1; }
command -v curl >/dev/null || { apt-get update -qq; apt-get install -y -qq curl; }

PORT="$(env_value VIEWER_PORT)";      PORT="${PORT:-8090}"
VHOST="$(env_value VIEWER_HOST)";     VHOST="${VHOST:-0.0.0.0}"
VUSER="$(env_value VIEWER_USER)";     VUSER="${VUSER:-admin}"
VPASS="$(env_value VIEWER_PASS)"
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
    error "VIEWER_PORT non valida: $PORT"
    exit 1
fi
if [[ "$VUSER" == *:* ]]; then
    error "VIEWER_USER non può contenere ':'"
    exit 1
fi

# La porta deve essere libera, a meno che non sia già il viewer a usarla
if ss -ltnH "sport = :$PORT" 2>/dev/null | grep -q . \
   && ! systemctl is-active --quiet "${SERVICE_NAME}.service"; then
    error "La porta $PORT è già usata da un altro programma: imposta VIEWER_PORT nel .env e rilancia"
    exit 1
fi

[ -n "$(env_value VIEWER_PORT)" ] || env_set VIEWER_PORT "$PORT"
[ -n "$(env_value VIEWER_USER)" ] || env_set VIEWER_USER "$VUSER"
PASS_GENERATED=0
if [ -z "$VPASS" ]; then
    # tr muore di SIGPIPE quando head ha finito: con pipefail va ignorato
    VPASS="$( { tr -dc 'A-Za-z0-9' </dev/urandom || true; } | head -c 16)"
    env_set VIEWER_PASS "$VPASS"
    PASS_GENERATED=1
fi
info "Porta $PORT, utente $VUSER"

# -----------------------------------------------------------------------------
# Servizio systemd
# -----------------------------------------------------------------------------
step "Servizio ${SERVICE_NAME}"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Viewer web archivio pesate (Oracle ARCHIVIO, sola lettura)
After=network-online.target oracle-free.service
Wants=network-online.target

[Service]
Type=simple
DynamicUser=yes
LoadCredential=env:$ENV_FILE
WorkingDirectory=$APP_DIR
ExecStart=$VENV_DIR/bin/python3 -I -B $SCRIPT
Restart=always
RestartSec=10
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service" >/dev/null
systemctl restart "${SERVICE_NAME}.service"

# Attesa della pagina: senza credenziali deve rispondere 401
CODE=""
for _ in $(seq 1 15); do
    sleep 1
    CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" 2>/dev/null || true)"
    [ "$CODE" = "401" ] || [ "$CODE" = "200" ] && break
done
if [ "$CODE" = "401" ] || [ "$CODE" = "200" ]; then
    info "${SERVICE_NAME} attivo e abilitato all'avvio"
else
    warn "Il viewer non risponde sulla porta $PORT: controlla il log qui sotto"
    journalctl -u "${SERVICE_NAME}.service" -n 15 --no-pager || true
    exit 1
fi

LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
info "Viewer web pronto"
echo "    Da questo PC:  http://localhost:$PORT/"
if [ "$VHOST" = "0.0.0.0" ] && [ -n "$LAN_IP" ]; then
    echo "    Dalla rete:    http://$LAN_IP:$PORT/"
fi
echo "    Utente:        $VUSER"
if [ "$PASS_GENERATED" -eq 1 ]; then
    echo "    Password:      $VPASS   (generata, salvata in $ENV_FILE come VIEWER_PASS)"
else
    echo "    Password:      VIEWER_PASS in $ENV_FILE"
fi
echo "    Log:           journalctl -u ${SERVICE_NAME} -f"
