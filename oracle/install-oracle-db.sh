#!/bin/bash
# =============================================================================
# Installa Oracle Database 23ai Free direttamente su Debian 13 (senza Docker)
# e prepara il database per il servizio oracle-csv.
#
# Oracle distribuisce Free solo come RPM: lo script lo estrae e ripete a mano
# i passi di installazione dell'RPM (che su Debian non si possono lanciare così
# come sono). Debian non è una piattaforma supportata da Oracle.
#
# Le credenziali vengono dal .env accanto allo script (lo stesso di oracle.py):
#   ORA_USER, ORA_PASS       utente applicativo creato nel database
#   ORA_SCHEMA               schema della tabella ARCHIVIO (default PESA_BA)
#   ORA_SYS_PASS             password SYS/SYSTEM; se manca viene generata e
#                            salvata nel .env
# Alla fine ORA_DSN nel .env diventa localhost:1521/FREEPDB1.
#
# Cosa fa:
#   1. controlla memoria e disco, installa i pacchetti necessari
#   2. ferma i container Docker che occupano la porta 1521 (senza cancellarli)
#   3. scarica l'RPM (o usa quello indicato con --rpm) e installa il software
#      in /opt/oracle
#   4. crea il database FREE con il pluggable FREEPDB1 (10-20 minuti)
#   5. crea oracle-free.service (avvio automatico)
#   6. crea l'utente ORA_USER e la tabella ORA_SCHEMA.ARCHIVIO
#   7. aggiorna ORA_DSN nel .env e riavvia oracle-csv
#   8. su un PC con desktop installa DBeaver per vedere i dati
#      (install-dbeaver.sh, con la connessione già pronta)
#   9. installa il viewer web oracle-viewer (install-viewer.sh, porta 8090)
#
# Uso:
#   sudo ./install-oracle-db.sh                     # installa / completa
#   sudo ./install-oracle-db.sh --rpm /percorso.rpm # usa un RPM già scaricato
#   sudo ./install-oracle-db.sh --uninstall         # rimuove database e software
#   sudo ./install-oracle-db.sh --no-viewer         # senza DBeaver
#   sudo ./install-oracle-db.sh --no-web-viewer     # senza viewer web
# =============================================================================
set -euo pipefail
export LC_ALL=C LANG=C

APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
ENV_FILE="$APP_DIR/.env"
ARCHIVIO_SQL="$APP_DIR/initdb/01-archivio.sh"

RPM_URL="https://download.oracle.com/otn-pub/otn_software/db-free/oracle-database-free-23ai-1.0-1.el8.x86_64.rpm"
RPM_CACHE="/var/cache/oracle-free/oracle-database-free-23ai-1.0-1.el8.x86_64.rpm"

ORACLE_BASE=/opt/oracle
ORACLE_HOME=/opt/oracle/product/23ai/dbhomeFree
ORACLE_SID=FREE
PDB=FREEPDB1
PORT=1521
INIT_SCRIPT=/etc/init.d/oracle-free-23ai
INIT_CONF=/etc/sysconfig/oracle-free-23ai.conf
UNIT_NAME=oracle-free
UNIT_FILE=/etc/systemd/system/${UNIT_NAME}.service
LOG_DIR=/var/log/oracle-database-free-23ai/results

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[OK]${NC} $1"; }
warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }
step()  { echo; echo "=== $1"; }

if [ "$(id -u)" -ne 0 ]; then
    error "Lancia lo script come root: sudo $0"
    exit 1
fi

# Comandi come utente oracle con l'ambiente del database
as_oracle() {
    runuser -u oracle -- env HOME=/home/oracle ORACLE_BASE="$ORACLE_BASE" \
        ORACLE_HOME="$ORACLE_HOME" ORACLE_SID="$ORACLE_SID" \
        PATH="$ORACLE_HOME/bin:/usr/bin:/bin" LC_ALL=C LANG=C "$@"
}

# Lo script init di Oracle lancia "$SU -s /bin/bash oracle -c $DBCA_CLI" con
# il comando non quotato: il su di Debian continua a leggere opzioni dopo il
# nome utente e scambia -templateName per -t. Gli passo (variabile SU) un
# sostituto che ricompone gli argomenti dopo -c in un unico comando.
SU_WRAPPER="$(mktemp /tmp/oracle-su.XXXXXX)"
TEMP_LO_ADDRS=()
cleanup() {
    rm -f "$SU_WRAPPER"
    local a
    for a in "${TEMP_LO_ADDRS[@]}"; do ip addr del "$a/32" dev lo 2>/dev/null || true; done
}
trap cleanup EXIT
cat > "$SU_WRAPPER" <<'EOF'
#!/bin/bash
# Uso (come lo chiama lo script init): su -s SHELL UTENTE -c COMANDO [ARGOMENTI...]
shell=/bin/bash
if [ "${1:-}" = "-s" ]; then shell="$2"; shift 2; fi
user="$1"; shift
if [ "${1:-}" = "-c" ]; then shift; fi
exec runuser -u "$user" -- "$shell" -c "$*"
EOF
chmod 755 "$SU_WRAPPER"

# Legge una variabile dal .env (toglie gli apici esterni)
env_value() {
    [ -f "$ENV_FILE" ] || return 0
    { grep -E "^\s*(export\s+)?$1=" "$ENV_FILE" || true; } | tail -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]\s*$//"
}

# Imposta KEY=valore nel .env (sostituisce la riga se c'è, altrimenti la
# aggiunge), con gli stessi apici usati da install-debian13.sh. Proprietario
# e permessi del file restano quelli di prima.
env_set() {
    local key="$1" val="$2" q="'" tmp owner
    [[ "$val" == *"'"* ]] && q='"'
    owner="$(stat -c %u:%g "$ENV_FILE")"
    tmp="$(mktemp "$ENV_FILE.XXXXXX")"
    { grep -vE "^\s*(export\s+)?$key=" "$ENV_FILE" || true; } > "$tmp"
    printf '%s=%s%s%s\n' "$key" "$q" "$val" "$q" >> "$tmp"
    chown "$owner" "$tmp"
    chmod 600 "$tmp"
    mv "$tmp" "$ENV_FILE"
}

# -----------------------------------------------------------------------------
# Opzioni
# -----------------------------------------------------------------------------
RPM_FILE=""
UNINSTALL=0
NO_VIEWER=0
NO_WEB_VIEWER=0
while [ $# -gt 0 ]; do
    case "$1" in
        --rpm)       RPM_FILE="${2:-}"; shift 2 ;;
        --uninstall) UNINSTALL=1; shift ;;
        --no-viewer) NO_VIEWER=1; shift ;;
        --no-web-viewer) NO_WEB_VIEWER=1; shift ;;
        *) error "Opzione sconosciuta: $1"; exit 1 ;;
    esac
done

# -----------------------------------------------------------------------------
# Disinstallazione
# -----------------------------------------------------------------------------
if [ "$UNINSTALL" -eq 1 ]; then
    warn "Verranno cancellati il database FREE (tutti i dati) e il software in $ORACLE_BASE."
    read -r -p "Scrivi ELIMINA per confermare: " REPLY
    [ "$REPLY" = "ELIMINA" ] || { echo "Annullato."; exit 1; }
    systemctl disable --now "${UNIT_NAME}.service" 2>/dev/null || true
    rm -f "$UNIT_FILE"
    systemctl daemon-reload
    if [ -x "$INIT_SCRIPT" ] && grep -q "^${ORACLE_SID}:" /etc/oratab 2>/dev/null; then
        SS=/usr/bin/ss SU="$SU_WRAPPER" "$INIT_SCRIPT" delete || warn "Cancellazione del database non riuscita, proseguo"
    fi
    rm -rf "$ORACLE_BASE" "$INIT_SCRIPT" "$INIT_CONF" /etc/oratab /etc/oraInst.loc \
           /var/log/oracle-database-free-23ai /var/lock/subsys/listener
    info "Oracle Database Free rimosso. L'utente oracle e $RPM_CACHE sono rimasti."
    exit 0
fi

# -----------------------------------------------------------------------------
# Credenziali dal .env
# -----------------------------------------------------------------------------
step "Lettura credenziali da $ENV_FILE"
if [ ! -f "$ENV_FILE" ]; then
    error "$ENV_FILE non trovato: lancia prima ./install-debian13.sh"
    exit 1
fi
if [ ! -f "$ARCHIVIO_SQL" ]; then
    error "$ARCHIVIO_SQL non trovato"
    exit 1
fi
ORA_USER="$(env_value ORA_USER)";     ORA_USER="${ORA_USER:-PESA_BA}"
ORA_PASS="$(env_value ORA_PASS)"
ORA_SCHEMA="$(env_value ORA_SCHEMA)"; ORA_SCHEMA="${ORA_SCHEMA:-PESA_BA}"
SYS_PASS="$(env_value ORA_SYS_PASS)"

ident_re='^[A-Za-z][A-Za-z0-9_$#]{0,127}$'
[[ "$ORA_USER" =~ $ident_re ]]   || { error "ORA_USER non valido: $ORA_USER"; exit 1; }
[[ "$ORA_SCHEMA" =~ $ident_re ]] || { error "ORA_SCHEMA non valido: $ORA_SCHEMA"; exit 1; }
if [ -z "$ORA_PASS" ]; then
    error "ORA_PASS vuota nel .env"
    exit 1
fi
if [[ "$ORA_PASS" == *'"'* ]]; then
    error "ORA_PASS non può contenere il carattere \" (Oracle non lo accetta nelle password)"
    exit 1
fi

# La password SYS passa dallo script di configurazione di Oracle, che accetta
# solo lettere, cifre e pochi simboli: se manca ne genero una.
SYS_GENERATED=0
if [ -z "$SYS_PASS" ]; then
    # head chiude la pipe e tr muore di SIGPIPE: con pipefail + set -e lo
    # script uscirebbe in silenzio, quindi ignoro l'errore di tr.
    SYS_PASS="Ora$( { tr -dc 'A-Za-z0-9' </dev/urandom || true; } | head -c 16)9x"
    SYS_GENERATED=1
elif ! [[ "$SYS_PASS" =~ ^[A-Za-z0-9_#-]+$ ]]; then
    error "ORA_SYS_PASS può contenere solo lettere, cifre, _ # -"
    exit 1
fi
info "Utente $ORA_USER, schema $ORA_SCHEMA"

# -----------------------------------------------------------------------------
# 1. Requisiti e pacchetti
# -----------------------------------------------------------------------------
step "Controllo requisiti"
. /etc/os-release
if [ "${ID:-}" != "debian" ] || [ "${VERSION_ID:-}" != "13" ]; then
    warn "Script pensato per Debian 13. Sistema rilevato: ${PRETTY_NAME:-sconosciuto}"
    read -r -p "Vuoi continuare comunque? (s/n) " REPLY
    [[ "$REPLY" =~ ^[Ss]$ ]] || exit 1
fi
[ "$(uname -m)" = "x86_64" ] || { error "Serve un sistema x86_64"; exit 1; }

mem_avail_mb=$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
if [ "$mem_avail_mb" -lt 2048 ]; then
    error "Memoria disponibile ${mem_avail_mb} MB: ne servono almeno 2048"
    exit 1
fi
mkdir -p /opt
disk_free_mb=$(df -Pm /opt | awk 'NR==2 {print $4}')
if [ ! -x "$ORACLE_HOME/bin/oracle" ] && [ "$disk_free_mb" -lt 14000 ]; then
    error "Spazio libero su /opt ${disk_free_mb} MB: ne servono circa 14000 (software + database + RPM)"
    exit 1
fi
info "Memoria disponibile ${mem_avail_mb} MB, spazio libero su /opt ${disk_free_mb} MB"

PKGS=(rpm2cpio cpio net-tools file bc curl iproute2 procps)
[ -e /usr/lib/x86_64-linux-gnu/libaio.so.1 ] || PKGS+=(libaio1t64)
MISSING=()
for pkg in "${PKGS[@]}"; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed" || MISSING+=("$pkg")
done
if [ ${#MISSING[@]} -gt 0 ]; then
    echo "Installazione pacchetti: ${MISSING[*]}"
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${MISSING[@]}"
fi
# Debian 13 rinomina libaio.so.1 in libaio.so.1t64: Oracle cerca il nome vecchio
if [ ! -e /usr/lib/x86_64-linux-gnu/libaio.so.1 ]; then
    ln -s libaio.so.1t64 /usr/lib/x86_64-linux-gnu/libaio.so.1
fi
info "Pacchetti pronti"

# -----------------------------------------------------------------------------
# 2. Porta 1521
# -----------------------------------------------------------------------------
step "Porta $PORT"
port_in_use() { ss -Hltn "sport = :$PORT" | grep -q .; }
db_listening() { pgrep -u oracle -f "tnslsnr LISTENER" >/dev/null 2>&1; }

if port_in_use && ! db_listening; then
    if command -v docker >/dev/null 2>&1; then
        for c in $(docker ps --filter "publish=$PORT" --format '{{.Names}}'); do
            echo "Il container Docker $c usa la porta $PORT: lo fermo e tolgo il riavvio automatico (non viene cancellato)"
            docker update --restart=no "$c" >/dev/null
            docker stop "$c" >/dev/null
        done
        sleep 2
    fi
    if port_in_use; then
        error "La porta $PORT è ancora occupata:"
        ss -Hltnp "sport = :$PORT" >&2 || true
        exit 1
    fi
fi
info "Porta $PORT disponibile"

# -----------------------------------------------------------------------------
# 3. Software Oracle (stessi passi dell'RPM)
# -----------------------------------------------------------------------------
step "Software Oracle Database Free in $ORACLE_HOME"

# Gruppi e utente oracle con gli ID usati dall'RPM
GROUPS_LIST=(oinstall:54321 dba:54322 oper:54323 backupdba:54324 dgdba:54325 kmdba:54326 racdba:54330)
for g in "${GROUPS_LIST[@]}"; do
    name="${g%%:*}"; gid="${g##*:}"
    getent group "$name" >/dev/null || groupadd -g "$gid" "$name" 2>/dev/null || groupadd "$name"
done
if ! id oracle >/dev/null 2>&1; then
    useradd -u 54321 -g oinstall -G dba,oper,backupdba,dgdba,kmdba,racdba \
            -m -d /home/oracle -s /bin/bash oracle 2>/dev/null \
    || useradd -g oinstall -G dba,oper,backupdba,dgdba,kmdba,racdba \
            -m -d /home/oracle -s /bin/bash oracle
else
    usermod -a -G oinstall,dba,oper,backupdba,dgdba,kmdba,racdba oracle
    mkdir -p /home/oracle && chown oracle:oinstall /home/oracle
fi
mkdir -p /var/lock/subsys "$LOG_DIR"
touch /var/lock/subsys/listener && chmod 755 /var/lock/subsys/listener

if [ -x "$ORACLE_HOME/bin/oracle" ] && [ -f "$INIT_SCRIPT" ]; then
    info "Software già installato"
else
    if [ -d "$ORACLE_HOME" ] && [ -n "$(ls -A "$ORACLE_HOME")" ]; then
        error "$ORACLE_HOME esiste ma l'installazione è incompleta: svuotala (rm -rf $ORACLE_HOME) e rilancia"
        exit 1
    fi

    if [ -z "$RPM_FILE" ]; then
        RPM_FILE="$RPM_CACHE"
        if [ ! -s "$RPM_FILE" ]; then
            echo "Download RPM (circa 1,4 GB)..."
            mkdir -p "$(dirname "$RPM_FILE")"
            curl -fL --retry 3 -o "$RPM_FILE.part" "$RPM_URL"
            mv "$RPM_FILE.part" "$RPM_FILE"
        fi
    fi
    [ -s "$RPM_FILE" ] || { error "RPM non trovato: $RPM_FILE"; exit 1; }

    echo "Estrazione di $RPM_FILE (qualche minuto)..."
    mkdir -p "$ORACLE_BASE"
    chown oracle:oinstall "$ORACLE_BASE"
    chmod 755 /opt "$ORACLE_BASE"
    (cd / && rpm2cpio "$RPM_FILE" | cpio -idmu --quiet --no-absolute-filenames)
    [ -x "$ORACLE_HOME/bin/oracle" ] || { error "Estrazione non riuscita"; exit 1; }

    echo "Registrazione Oracle home e script di root..."
    INVENTORY_SETUP_ALREADY=false
    if [ -f /etc/oraInst.loc ]; then
        INVENTORY_LOC="$(sed -n 's/^inventory_loc=//p' /etc/oraInst.loc)"
        INVENTORY_SETUP_ALREADY=true
    else
        INVENTORY_LOC="$ORACLE_BASE/oraInventory"
    fi
    chown -R oracle:oinstall "$ORACLE_BASE"
    as_oracle "$ORACLE_HOME/oui/bin/attachHome.sh" -silent -ignoreSysPrereqs -force \
        "INVENTORY_LOCATION=$INVENTORY_LOC" >> "$LOG_DIR/oraInstall.log" 2>&1 \
        || { error "Registrazione Oracle home non riuscita: vedi $LOG_DIR/oraInstall.log"; exit 1; }
    if [ "$INVENTORY_SETUP_ALREADY" = false ] && [ -f "$INVENTORY_LOC/orainstRoot.sh" ]; then
        "$INVENTORY_LOC/orainstRoot.sh" </dev/null >> "$LOG_DIR/oraInstall.log" 2>&1 \
            || warn "orainstRoot.sh ha dato errore: vedi $LOG_DIR/oraInstall.log"
    fi
    "$ORACLE_HOME/root.sh" </dev/null >> "$LOG_DIR/oraInstall.log" 2>&1 \
        || warn "root.sh ha dato errore: vedi $LOG_DIR/oraInstall.log"
    chmod 6751 "$ORACLE_HOME/bin/oracle"
    [ -f /etc/oratab ] && chown oracle:oinstall /etc/oratab
    as_oracle "$ORACLE_HOME/bin/diagsetup" clustercheck=false basedir="$ORACLE_BASE" \
        oraclehome="$ORACLE_HOME" >> "$LOG_DIR/oraInstall.log" 2>&1 \
        || { error "Configurazione directory ADR non riuscita: vedi $LOG_DIR/oraInstall.log"; exit 1; }
    info "Software installato"
fi

# -----------------------------------------------------------------------------
# 4. Database FREE / FREEPDB1
# -----------------------------------------------------------------------------
step "Database $ORACLE_SID"
if grep -q "^${ORACLE_SID}:" /etc/oratab 2>/dev/null; then
    info "Database già creato"
else
    # Memoria, disco e porta sono già stati controllati sopra: lo script di
    # Oracle li ricontrollerebbe con comandi e percorsi da Red Hat.
    sed -i -E "s/^LISTENER_PORT=.*/LISTENER_PORT=$PORT/; s/^SKIP_VALIDATIONS=.*/SKIP_VALIDATIONS=true/" "$INIT_CONF"
    if [ "$SYS_GENERATED" -eq 1 ]; then
        env_set ORA_SYS_PASS "$SYS_PASS"
        info "Password SYS/SYSTEM generata e salvata in $ENV_FILE (ORA_SYS_PASS)"
    fi
    # netca accetta il nome host solo se il suo indirizzo è su un'interfaccia.
    # Su Debian il nome punta a 127.0.1.1, che funziona tramite 127.0.0.0/8 su
    # lo ma non è assegnato a nessuna interfaccia: netca fallisce con "No valid
    # IP Address returned for the host". Lo aggiungo a lo solo per la
    # creazione; dopo il listener passa a 0.0.0.0 e non serve più.
    for addr in $(getent ahostsv4 "$(hostname)" | awk '{print $1}' | sort -u); do
        if ! ip -4 -o addr show | awk '{print $4}' | cut -d/ -f1 | grep -xF "$addr" >/dev/null; then
            ip addr add "$addr/32" dev lo && TEMP_LO_ADDRS+=("$addr")
        fi
    done
    if [ "${#TEMP_LO_ADDRS[@]}" -gt 0 ]; then
        info "Indirizzo ${TEMP_LO_ADDRS[*]} di $(hostname) aggiunto a lo fino alla fine dello script"
    fi
    echo "Creazione database (10-20 minuti, log in $ORACLE_BASE/cfgtoollogs/dbca)..."
    SS=/usr/bin/ss SU="$SU_WRAPPER" ORACLE_PASSWORD="$SYS_PASS" "$INIT_SCRIPT" configure
    grep -q "^${ORACLE_SID}:" /etc/oratab || { error "Creazione database non riuscita"; exit 1; }
    info "Database creato"
fi

# Il listener viene configurato sul nome host, che su Debian punta a
# 127.0.1.1: localhost:1521 non risponderebbe. Lo metto in ascolto su tutti
# gli indirizzi, come faceva il container Docker.
LISTENER_ORA="$ORACLE_HOME/network/admin/listener.ora"
if [ -f "$LISTENER_ORA" ] && ! grep -qE '\(HOST *= *0\.0\.0\.0\)' "$LISTENER_ORA"; then
    sed -i -E 's/\(PROTOCOL *= *TCP\) *\(HOST *= *[^)]*\)/(PROTOCOL = TCP)(HOST = 0.0.0.0)/' "$LISTENER_ORA"
    as_oracle lsnrctl stop  >/dev/null 2>&1 || true
    info "Listener in ascolto su 0.0.0.0:$PORT"
fi

# -----------------------------------------------------------------------------
# 5. Servizio systemd
# -----------------------------------------------------------------------------
step "Servizio ${UNIT_NAME}"
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Oracle Database 23ai Free ($ORACLE_SID)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
Environment=SS=/usr/bin/ss
ExecStart=$INIT_SCRIPT start
ExecStop=$INIT_SCRIPT stop
TimeoutStartSec=900
TimeoutStopSec=600

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "${UNIT_NAME}.service" >/dev/null 2>&1
# Il database creato ora è già acceso: start avvia solo il listener se è fermo
as_oracle lsnrctl status >/dev/null 2>&1 || as_oracle lsnrctl start >/dev/null
systemctl start "${UNIT_NAME}.service"
as_oracle sqlplus -s / as sysdba >/dev/null <<'SQL'
ALTER PLUGGABLE DATABASE ALL OPEN;
ALTER PLUGGABLE DATABASE ALL SAVE STATE;
ALTER SYSTEM REGISTER;
EXIT
SQL
info "${UNIT_NAME}.service attivo e abilitato all'avvio"

# -----------------------------------------------------------------------------
# 6. Utente applicativo e tabella ARCHIVIO
# -----------------------------------------------------------------------------
step "Utente $ORA_USER e tabella $ORA_SCHEMA.ARCHIVIO in $PDB"
USER_UP="${ORA_USER^^}"
PASS_SQL="${ORA_PASS//\'/\'\'}"
as_oracle sqlplus -s / as sysdba <<SQL
WHENEVER SQLERROR EXIT FAILURE
SET FEEDBACK OFF
ALTER SESSION SET CONTAINER = ${PDB};
DECLARE
  n NUMBER;
BEGIN
  -- La password dell'utente applicativo non deve scadere (il default è 180 giorni)
  SELECT COUNT(*) INTO n FROM dba_profiles WHERE profile = 'IN_OUT_APP';
  IF n = 0 THEN
    EXECUTE IMMEDIATE 'CREATE PROFILE IN_OUT_APP LIMIT PASSWORD_LIFE_TIME UNLIMITED';
  END IF;

  SELECT COUNT(*) INTO n FROM dba_users WHERE username = '${USER_UP}';
  IF n = 0 THEN
    EXECUTE IMMEDIATE 'CREATE USER ${USER_UP} IDENTIFIED BY "${PASS_SQL}" QUOTA UNLIMITED ON USERS PROFILE IN_OUT_APP';
  ELSE
    EXECUTE IMMEDIATE 'ALTER USER ${USER_UP} IDENTIFIED BY "${PASS_SQL}" ACCOUNT UNLOCK QUOTA UNLIMITED ON USERS PROFILE IN_OUT_APP';
  END IF;
  EXECUTE IMMEDIATE 'GRANT CREATE SESSION TO ${USER_UP}';
END;
/
EXIT
SQL
as_oracle env APP_USER="$ORA_USER" ORA_SCHEMA="$ORA_SCHEMA" ORA_PDB="$PDB" bash -s < "$ARCHIVIO_SQL"
info "Utente e tabella pronti"

# -----------------------------------------------------------------------------
# 7. .env e servizio oracle-csv
# -----------------------------------------------------------------------------
step "Configurazione oracle-csv"
NEW_DSN="localhost:$PORT/$PDB"
if [ "$(env_value ORA_DSN)" != "$NEW_DSN" ]; then
    env_set ORA_DSN "$NEW_DSN"
    info "ORA_DSN impostato a $NEW_DSN in $ENV_FILE"
fi
if systemctl is-enabled --quiet oracle-csv.service 2>/dev/null; then
    systemctl restart oracle-csv.service
    info "oracle-csv riavviato"
fi

# -----------------------------------------------------------------------------
# 8. Viewer (DBeaver) per controllare i dati
# -----------------------------------------------------------------------------
step "Viewer DBeaver"
VIEWER_SCRIPT="$APP_DIR/install-dbeaver.sh"
VIEWER_OK=0
if [ "$NO_VIEWER" -eq 1 ]; then
    info "Saltato (--no-viewer)"
elif [ -z "${SUDO_USER:-}" ] || [ "${SUDO_USER}" = "root" ]; then
    warn "Saltato: lancia lo script con sudo dal tuo utente per avere DBeaver"
elif ! systemctl is-active --quiet display-manager.service 2>/dev/null \
     && [ -z "$(ls -A /usr/share/xsessions /usr/share/wayland-sessions 2>/dev/null)" ]; then
    info "Saltato: nessun desktop su questo sistema"
elif [ ! -f "$VIEWER_SCRIPT" ]; then
    warn "Saltato: $VIEWER_SCRIPT non trovato"
elif bash "$VIEWER_SCRIPT"; then
    VIEWER_OK=1
else
    warn "Installazione di DBeaver non riuscita: il database è a posto, riprova con sudo $VIEWER_SCRIPT"
fi

# -----------------------------------------------------------------------------
# 9. Viewer web (oracle-viewer)
# -----------------------------------------------------------------------------
WEB_VIEWER_SCRIPT="$APP_DIR/install-viewer.sh"
WEB_VIEWER_OK=0
if [ "$NO_WEB_VIEWER" -eq 1 ]; then
    step "Viewer web"
    info "Saltato (--no-web-viewer)"
elif [ ! -f "$WEB_VIEWER_SCRIPT" ]; then
    step "Viewer web"
    warn "Saltato: $WEB_VIEWER_SCRIPT non trovato"
elif bash "$WEB_VIEWER_SCRIPT"; then
    WEB_VIEWER_OK=1
else
    warn "Installazione del viewer web non riuscita: il database è a posto, riprova con sudo $WEB_VIEWER_SCRIPT"
fi

echo
info "Oracle Database Free installato"
echo "    Connessione:  $ORA_USER@$NEW_DSN"
echo "    SYS/SYSTEM:   password in $ENV_FILE (ORA_SYS_PASS)"
echo "    Servizio:     systemctl status ${UNIT_NAME}"
echo "    sqlplus:      sudo -u oracle env ORACLE_HOME=$ORACLE_HOME ORACLE_SID=$ORACLE_SID $ORACLE_HOME/bin/sqlplus / as sysdba"
echo "    Log oracle-csv: journalctl -u oracle-csv -f"
if [ "$VIEWER_OK" -eq 1 ]; then
    echo "    Viewer:       DBeaver, connessione \"Oracle $ORA_USER ($PDB)\""
fi
if [ "$WEB_VIEWER_OK" -eq 1 ]; then
    echo "    Viewer web:   http://localhost:$(env_value VIEWER_PORT)/ (utente $(env_value VIEWER_USER), password VIEWER_PASS nel .env)"
fi
