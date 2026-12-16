#!/bin/bash
# =============================================================================
# Installa DBeaver Community e crea la connessione al database Oracle del
# servizio oracle-csv, per controllare i dati in PESA_BA.ARCHIVIO.
#
# Le credenziali vengono dal .env accanto allo script (lo stesso di oracle.py):
#   ORA_USER, ORA_PASS   utente applicativo
#   ORA_DSN              host:porta/servizio (default localhost:1521/FREEPDB1)
#
# La connessione viene aggiunta alla configurazione di DBeaver dell'utente che
# lancia sudo, con la password salvata: le altre connessioni restano com'erano.
# Rilanciato, aggiorna la connessione (per esempio dopo un cambio password).
#
# Uso:
#   sudo ./install-dbeaver.sh
# =============================================================================
set -euo pipefail
export LC_ALL=C LANG=C

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
ENV_FILE="$APP_DIR/.env"

DEB_URL="https://dbeaver.io/files/dbeaver-ce_latest_amd64.deb"
DEB_CACHE="/var/cache/dbeaver/dbeaver-ce_latest_amd64.deb"
CONN_ID="oracle_thin-in-out-pesa-ba"
# Chiave fissa con cui DBeaver cifra credentials-config.json
DBEAVER_KEY="babb4a9f774ab853c96c2d653dfe544a"

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[OK]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
step()  { echo; echo "=== $1"; }

if [ "$(id -u)" -ne 0 ]; then
    error "Lancia lo script come root: sudo $0"
    exit 1
fi

TARGET_USER="${SUDO_USER:-}"
if [ -z "$TARGET_USER" ] || [ "$TARGET_USER" = "root" ]; then
    error "Lancia lo script con sudo dal tuo utente (la connessione va nel suo DBeaver)"
    exit 1
fi
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"

# Legge una variabile dal .env (toglie gli apici esterni)
env_value() {
    [ -f "$ENV_FILE" ] || return 0
    { grep -E "^\s*(export\s+)?$1=" "$ENV_FILE" || true; } | tail -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]\s*$//"
}

# -----------------------------------------------------------------------------
# Credenziali dal .env
# -----------------------------------------------------------------------------
step "Lettura credenziali da $ENV_FILE"
if [ ! -f "$ENV_FILE" ]; then
    error "$ENV_FILE non trovato: lancia prima ./install-oracle-db.sh"
    exit 1
fi
ORA_USER="$(env_value ORA_USER)"; ORA_USER="${ORA_USER:-PESA_BA}"
ORA_PASS="$(env_value ORA_PASS)"
ORA_DSN="$(env_value ORA_DSN)";   ORA_DSN="${ORA_DSN:-localhost:1521/FREEPDB1}"
if [ -z "$ORA_PASS" ]; then
    error "ORA_PASS vuota nel .env"
    exit 1
fi
if ! [[ "$ORA_DSN" =~ ^([^:/]+)(:([0-9]+))?/(.+)$ ]]; then
    error "ORA_DSN non nel formato host:porta/servizio: $ORA_DSN"
    exit 1
fi
DB_HOST="${BASH_REMATCH[1]}"
DB_PORT="${BASH_REMATCH[3]:-1521}"
DB_SERVICE="${BASH_REMATCH[4]}"
info "Connessione $ORA_USER@$DB_HOST:$DB_PORT/$DB_SERVICE per l'utente $TARGET_USER"

# -----------------------------------------------------------------------------
# 1. DBeaver
# -----------------------------------------------------------------------------
step "DBeaver Community"
if dpkg-query -W -f='${Status}' dbeaver-ce 2>/dev/null | grep -q "install ok installed"; then
    info "DBeaver già installato ($(dpkg-query -W -f='${Version}' dbeaver-ce))"
else
    command -v curl >/dev/null || { apt-get update -qq; apt-get install -y -qq curl; }
    echo "Download DBeaver..."
    mkdir -p "$(dirname "$DEB_CACHE")"
    curl -fL --retry 3 -o "$DEB_CACHE.part" "$DEB_URL"
    mv "$DEB_CACHE.part" "$DEB_CACHE"
    apt-get update -qq
    apt-get install -y "$DEB_CACHE"
    info "DBeaver installato"
fi
for p in python3 openssl; do
    command -v "$p" >/dev/null || apt-get install -y -qq "$p"
done

# -----------------------------------------------------------------------------
# 2. Connessione nella configurazione di DBeaver dell'utente
# -----------------------------------------------------------------------------
step "Connessione in DBeaver"
if pgrep -u "$TARGET_USER" -f '/dbeaver' >/dev/null 2>&1; then
    warn "DBeaver è aperto: chiudilo, altrimenti all'uscita sovrascrive la configurazione"
    read -r -p "Premi Invio quando l'hai chiuso... " _
fi

CONF_DIR="$TARGET_HOME/.local/share/DBeaverData/workspace6/General/.dbeaver"
runuser -u "$TARGET_USER" -- mkdir -p "$CONF_DIR"

# Gira come utente di destinazione, così i file restano suoi. La password
# passa nell'ambiente, non sulla riga di comando.
runuser -u "$TARGET_USER" -- env \
    CONF_DIR="$CONF_DIR" CONN_ID="$CONN_ID" DBEAVER_KEY="$DBEAVER_KEY" \
    DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_SERVICE="$DB_SERVICE" \
    ORA_USER="$ORA_USER" ORA_PASS="$ORA_PASS" \
    python3 -I - <<'PY'
import json, os, shutil, subprocess

conf_dir = os.environ["CONF_DIR"]
conn_id = os.environ["CONN_ID"]
key = os.environ["DBEAVER_KEY"]
host, port, service = os.environ["DB_HOST"], os.environ["DB_PORT"], os.environ["DB_SERVICE"]
ds_path = os.path.join(conf_dir, "data-sources.json")
cred_path = os.path.join(conf_dir, "credentials-config.json")


def write_atomic(path, data: bytes, mode=0o600):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def backup_once(path):
    bak = path + ".in-out.bak"
    if os.path.exists(path) and not os.path.exists(bak):
        shutil.copy2(path, bak)


# data-sources.json: aggiunge o aggiorna solo la nostra connessione
data = {"folders": {}, "connections": {}}
if os.path.exists(ds_path):
    with open(ds_path, encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("connections", {})
backup_once(ds_path)
data["connections"][conn_id] = {
    "provider": "oracle",
    "driver": "oracle_thin",
    "name": f"Oracle {os.environ['ORA_USER']} ({service})",
    "save-password": True,
    "configuration": {
        "host": host,
        "port": port,
        "database": service,
        "url": f"jdbc:oracle:thin:@//{host}:{port}/{service}",
        "configurationType": "MANUAL",
        "type": "dev",
        "closeIdleConnection": True,
        "provider-properties": {
            "@dbeaver-connection-type@": "BASIC",
            "@dbeaver-sid-service@": "SERVICE",
        },
        "auth-model": "oracle_native",
    },
}
write_atomic(ds_path, json.dumps(data, indent=1).encode(), 0o644)

# credentials-config.json: AES-128-CBC con la chiave fissa di DBeaver,
# i primi 16 byte del file sono l'IV
creds = {}
if os.path.exists(cred_path):
    with open(cred_path, "rb") as f:
        raw = f.read()
    plain = subprocess.run(
        ["openssl", "enc", "-d", "-aes-128-cbc", "-K", key, "-iv", raw[:16].hex()],
        input=raw[16:], capture_output=True, check=True,
    ).stdout
    creds = json.loads(plain)
backup_once(cred_path)
creds[conn_id] = {"#connection": {"user": os.environ["ORA_USER"], "password": os.environ["ORA_PASS"]}}
iv = os.urandom(16)
enc = subprocess.run(
    ["openssl", "enc", "-aes-128-cbc", "-K", key, "-iv", iv.hex()],
    input=json.dumps(creds).encode(), capture_output=True, check=True,
).stdout
write_atomic(cred_path, iv + enc)
PY
info "Connessione \"Oracle $ORA_USER ($DB_SERVICE)\" pronta in DBeaver"

echo
info "Fatto. Apri DBeaver: la connessione è nel Database Navigator a sinistra."
echo "    Al primo collegamento DBeaver chiede di scaricare il driver Oracle: accetta."
echo "    Dati: $ORA_USER → Tables → ARCHIVIO, scheda Data"
echo "    SQL:  SELECT * FROM $ORA_USER.ARCHIVIO ORDER BY ID DESC;"
