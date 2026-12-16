"""
Viewer web (sola lettura) della tabella ARCHIVIO caricata da oracle.py.

Pagina con ricerca, filtro per data, entrate ancora aperte, ordinamento,
pagine ed export CSV. Fa solo SELECT.

Variabili d'ambiente (oppure .env, come oracle.py):
    ORA_DSN, ORA_USER, ORA_PASS, ORA_SCHEMA   connessione (come oracle.py)
    VIEWER_HOST=0.0.0.0                       indirizzo di ascolto
    VIEWER_PORT=8090                          porta
    VIEWER_USER=admin                         utente della pagina
    VIEWER_PASS=...                           password della pagina; se manca
                                              il viewer ascolta solo su 127.0.0.1
    ORACLE_ENV_FILE=/percorso/.env            .env alternativo
Il servizio systemd passa il .env come credenziale ($CREDENTIALS_DIRECTORY/env).
"""

import base64
import csv
import hmac
import io
import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import oracledb

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(path: str) -> None:
    """Stesso formato di oracle.py; non sovrascrive l'ambiente."""
    if not os.path.isfile(path):
        return
    try:
        f = open(path, encoding="utf-8")
    except PermissionError:
        return
    with f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            os.environ.setdefault(key, value)


if os.environ.get("CREDENTIALS_DIRECTORY"):
    _load_env_file(os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "env"))
_load_env_file(os.environ.get("ORACLE_ENV_FILE", os.path.join(SCRIPT_DIR, ".env")))

ORA_USER = os.environ.get("ORA_USER", "PESA_BA")
ORA_PASS = os.environ.get("ORA_PASS", "")
ORA_DSN = os.environ.get("ORA_DSN", "localhost:1521/FREEPDB1")
ORA_SCHEMA = os.environ.get("ORA_SCHEMA", "PESA_BA").upper()
ORA_TABLE = "ARCHIVIO"

VIEWER_USER = os.environ.get("VIEWER_USER", "admin")
VIEWER_PASS = os.environ.get("VIEWER_PASS", "")
VIEWER_HOST = os.environ.get("VIEWER_HOST", "0.0.0.0")
VIEWER_PORT = int(os.environ.get("VIEWER_PORT", "8090"))

PAGE_MAX = 500
EXPORT_MAX = 100_000

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("viewer")

if not re.fullmatch(r"[A-Z][A-Z0-9_$#]{0,127}", ORA_SCHEMA):
    raise SystemExit(f"ORA_SCHEMA non valido: {ORA_SCHEMA}")
TABLE = f"{ORA_SCHEMA}.{ORA_TABLE}"

POOL = None
COLUMNS: dict = {}  # nome -> tipo, nell'ordine della tabella


def load_columns():
    with POOL.acquire() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type FROM all_tab_columns "
            "WHERE owner = :o AND table_name = :t ORDER BY column_id",
            o=ORA_SCHEMA, t=ORA_TABLE,
        )
        COLUMNS.clear()
        COLUMNS.update({name: dtype for name, dtype in cur})
    if not COLUMNS:
        raise SystemExit(f"Tabella {TABLE} non trovata o non leggibile da {ORA_USER}")


def first(qs, key, default=""):
    return qs.get(key, [default])[0]


def parse_day(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return None


def build_where(qs):
    """Filtri della pagina -> (clausola WHERE, bind). Nomi colonna solo dal dizionario."""
    where, binds = [], {}

    q = first(qs, "q").strip()
    if q:
        like = q.upper().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        text_cols = [c for c, t in COLUMNS.items() if t in ("VARCHAR2", "CHAR", "NVARCHAR2", "NCHAR")]
        parts = [f"UPPER({c}) LIKE :q ESCAPE '\\'" for c in text_cols]
        binds["q"] = f"%{like}%"
        if q.isdigit() and "ID" in COLUMNS:
            parts.append("ID = :qid")
            binds["qid"] = int(q)
        if parts:
            where.append("(" + " OR ".join(parts) + ")")

    if "DATA1" in COLUMNS:
        is_date = COLUMNS["DATA1"] == "DATE" or COLUMNS["DATA1"].startswith("TIMESTAMP")
        dal, al = parse_day(first(qs, "dal")), parse_day(first(qs, "al"))
        if dal:
            where.append("DATA1 >= :dal")
            binds["dal"] = dal if is_date else dal.strftime("%Y-%m-%d")
        if al:
            if is_date:
                where.append("DATA1 < :al")
                binds["al"] = al + timedelta(days=1)
            else:
                where.append("DATA1 <= :al")
                binds["al"] = al.strftime("%Y-%m-%d")

    stato = first(qs, "stato")
    if "CK2" in COLUMNS:
        if stato == "aperte":
            where.append("CK2 IS NULL")
        elif stato == "chiuse":
            where.append("CK2 IS NOT NULL")

    return (" WHERE " + " AND ".join(where)) if where else "", binds


def order_by(qs):
    col = first(qs, "ordina", "ID").upper()
    if col not in COLUMNS:
        col = "ID" if "ID" in COLUMNS else next(iter(COLUMNS))
    direction = "ASC" if first(qs, "verso") == "asc" else "DESC"
    tie = ", ID DESC" if col != "ID" and "ID" in COLUMNS else ""
    return f" ORDER BY {col} {direction} NULLS LAST{tie}"


def to_json_value(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d") if v.time() == datetime.min.time() else v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    return v


def query_page(qs):
    where, binds = build_where(qs)
    try:
        page = max(1, int(first(qs, "pagina", "1")))
        size = min(PAGE_MAX, max(1, int(first(qs, "righe", "50"))))
    except ValueError:
        page, size = 1, 50

    stats = ["COUNT(*)"]
    stats.append("SUM(CASE WHEN CK2 IS NULL THEN 1 ELSE 0 END)" if "CK2" in COLUMNS else "NULL")
    stats.append("SUM(NETTO)" if "NETTO" in COLUMNS else "NULL")

    with POOL.acquire() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {', '.join(stats)} FROM {TABLE}{where}", binds)
        total, aperte, netto = cur.fetchone()
        cur.execute(
            f"SELECT * FROM {TABLE}{where}{order_by(qs)} OFFSET :off ROWS FETCH NEXT :n ROWS ONLY",
            dict(binds, off=(page - 1) * size, n=size),
        )
        cols = [d[0] for d in cur.description]
        rows = [[to_json_value(v) for v in r] for r in cur]

    return {
        "colonne": cols,
        "tipi": [COLUMNS.get(c, "") for c in cols],
        "righe": rows,
        "totale": total or 0,
        "aperte": aperte or 0,
        "netto": netto or 0,
        "pagina": page,
        "righe_per_pagina": size,
        "tabella": TABLE,
        "aggiornato": datetime.now().strftime("%H:%M:%S"),
    }


def query_csv(qs) -> bytes:
    where, binds = build_where(qs)
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    with POOL.acquire() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM {TABLE}{where}{order_by(qs)} FETCH FIRST {EXPORT_MAX} ROWS ONLY", binds
        )
        w.writerow([d[0] for d in cur.description])
        for r in cur:
            w.writerow(["" if v is None else to_json_value(v) for v in r])
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM: Excel legge l'UTF-8


class Handler(BaseHTTPRequestHandler):
    server_version = "oracle-viewer"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.address_string(), fmt % args)

    def authorized(self) -> bool:
        if not VIEWER_PASS:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        try:
            user, _, pw = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        except Exception:
            return False
        return hmac.compare_digest(user.encode(), VIEWER_USER.encode()) & hmac.compare_digest(
            pw.encode(), VIEWER_PASS.encode()
        )

    def send(self, code, body: bytes, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.authorized():
            self.send(401, b"Accesso richiesto", "text/plain; charset=utf-8",
                      {"WWW-Authenticate": 'Basic realm="Archivio pesate", charset="UTF-8"'})
            return
        url = urlsplit(self.path)
        qs = parse_qs(url.query)
        try:
            if url.path == "/":
                self.send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8",
                          {"Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'"})
            elif url.path == "/api/archivio":
                body = json.dumps(query_page(qs), default=str).encode("utf-8")
                self.send(200, body, "application/json; charset=utf-8")
            elif url.path == "/api/archivio.csv":
                name = f"archivio_{datetime.now():%Y%m%d_%H%M}.csv"
                self.send(200, query_csv(qs), "text/csv; charset=utf-8",
                          {"Content-Disposition": f'attachment; filename="{name}"'})
            else:
                self.send(404, b"Non trovato", "text/plain; charset=utf-8")
        except oracledb.Error as e:
            log.error("Errore Oracle: %s", e)
            body = json.dumps({"errore": f"Database non raggiungibile o errore Oracle: {e}"}).encode("utf-8")
            self.send(503, body, "application/json; charset=utf-8")


PAGE = r"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Archivio pesate</title>
<style>
  :root { --bg:#f6f7f9; --card:#fff; --text:#1d2330; --muted:#677085; --line:#e3e6ec;
          --accent:#2557d6; --open:#fff7e0; --open-text:#8a5a00; --err:#b42318; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
  header { padding:16px 24px 8px; display:flex; align-items:baseline; gap:12px; flex-wrap:wrap; }
  h1 { font-size:20px; margin:0; }
  .sub { color:var(--muted); }
  .bar { display:flex; gap:10px; flex-wrap:wrap; align-items:end; padding:8px 24px 12px; }
  label { display:flex; flex-direction:column; gap:3px; font-size:12px; color:var(--muted); }
  input, select, button { font:inherit; padding:6px 9px; border:1px solid var(--line); border-radius:6px; background:#fff; color:var(--text); }
  input[type=search] { min-width:240px; }
  button { cursor:pointer; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
  .check { flex-direction:row; align-items:center; gap:6px; color:var(--text); font-size:14px; padding-bottom:7px; }
  .stats { display:flex; gap:12px; padding:0 24px 12px; flex-wrap:wrap; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:8px 14px; min-width:130px; }
  .stat b { display:block; font-size:20px; font-variant-numeric:tabular-nums; }
  .stat span { color:var(--muted); font-size:12px; }
  .wrap { margin:0 24px; background:var(--card); border:1px solid var(--line); border-radius:8px; overflow:auto; max-height:calc(100vh - 290px); }
  table { border-collapse:collapse; width:100%; }
  th, td { padding:7px 10px; border-bottom:1px solid var(--line); white-space:nowrap; text-align:left; }
  th { position:sticky; top:0; background:#eef1f6; font-size:12px; cursor:pointer; user-select:none; }
  th.sorted::after { content:" ▼"; } th.sorted.asc::after { content:" ▲"; }
  td.num { text-align:right; font-variant-numeric:tabular-nums; }
  tr.open td { background:var(--open); }
  tr.open td.ck2 { color:var(--open-text); font-weight:600; }
  .pager { display:flex; gap:8px; align-items:center; padding:12px 24px 20px; color:var(--muted); }
  .error { margin:0 24px 12px; padding:10px 14px; border-radius:8px; background:#fdecea; color:var(--err); display:none; }
  .empty { padding:30px; text-align:center; color:var(--muted); }
</style>
</head>
<body>
<header><h1>Archivio pesate</h1><span class="sub" id="sub"></span></header>
<div class="bar">
  <label>Cerca <input type="search" id="q" placeholder="ID, CK1, CK2, cliente, descrizione…"></label>
  <label>Dal <input type="date" id="dal"></label>
  <label>Al <input type="date" id="al"></label>
  <label>Stato
    <select id="stato"><option value="">Tutte</option><option value="aperte">Solo entrate aperte</option><option value="chiuse">Solo chiuse</option></select>
  </label>
  <label>Righe
    <select id="righe"><option>25</option><option selected>50</option><option>100</option><option>250</option><option>500</option></select>
  </label>
  <button class="primary" id="cerca">Cerca</button>
  <button id="pulisci">Azzera filtri</button>
  <button id="csv">Esporta CSV</button>
  <label class="check"><input type="checkbox" id="auto" checked> Aggiorna ogni 10 s</label>
</div>
<div class="stats">
  <div class="stat"><b id="sTot">–</b><span>Pesate trovate</span></div>
  <div class="stat"><b id="sAperte">–</b><span>Entrate senza uscita</span></div>
  <div class="stat"><b id="sNetto">–</b><span>Netto totale (kg)</span></div>
</div>
<div class="error" id="err"></div>
<div class="wrap"><table><thead id="head"></thead><tbody id="body"></tbody></table></div>
<div class="pager">
  <button id="prev">‹ Precedente</button><span id="pinfo"></span><button id="next">Successiva ›</button>
</div>
<script>
const $ = id => document.getElementById(id);
const st = { pagina: 1, ordina: "ID", verso: "desc", totale: 0 };
const fmtNum = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 2 });
const NUM = new Set(["NUMBER", "FLOAT", "BINARY_DOUBLE", "BINARY_FLOAT"]);

function params(withPage) {
  const p = new URLSearchParams();
  for (const k of ["q", "dal", "al", "stato", "righe"]) if ($(k).value) p.set(k, $(k).value);
  p.set("ordina", st.ordina); p.set("verso", st.verso);
  if (withPage) p.set("pagina", st.pagina);
  return p;
}
function fmtCell(v, tipo) {
  if (v === null || v === undefined) return "";
  if (NUM.has(tipo) && typeof v === "number") return fmtNum.format(v);
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}/.test(v)) {
    const [d, t] = v.split(" "); const [y, m, g] = d.split("-");
    return `${g}/${m}/${y}` + (t ? " " + t : "");
  }
  return String(v);
}
async function load() {
  try {
    const r = await fetch("api/archivio?" + params(true), { cache: "no-store" });
    const data = await r.json();
    if (!r.ok) throw new Error(data.errore || r.statusText);
    $("err").style.display = "none";
    render(data);
  } catch (e) {
    $("err").textContent = "Errore: " + e.message;
    $("err").style.display = "block";
  }
}
function render(d) {
  st.totale = d.totale;
  $("sub").textContent = `${d.tabella} · aggiornato alle ${d.aggiornato}`;
  $("sTot").textContent = fmtNum.format(d.totale);
  $("sAperte").textContent = fmtNum.format(d.aperte);
  $("sNetto").textContent = fmtNum.format(d.netto);

  const hr = document.createElement("tr");
  d.colonne.forEach(c => {
    const th = document.createElement("th");
    th.textContent = c;
    if (c === st.ordina) th.className = "sorted" + (st.verso === "asc" ? " asc" : "");
    th.onclick = () => {
      st.verso = (st.ordina === c && st.verso === "desc") ? "asc" : "desc";
      st.ordina = c; st.pagina = 1; load();
    };
    hr.appendChild(th);
  });
  $("head").replaceChildren(hr);

  const ck2 = d.colonne.indexOf("CK2");
  const rows = d.righe.map(r => {
    const tr = document.createElement("tr");
    if (ck2 >= 0 && (r[ck2] === null || r[ck2] === "")) tr.className = "open";
    r.forEach((v, i) => {
      const td = document.createElement("td");
      td.textContent = fmtCell(v, d.tipi[i]);
      if (NUM.has(d.tipi[i])) td.classList.add("num");
      if (d.colonne[i] === "CK2") td.classList.add("ck2");
      if (d.colonne[i] === "CK2" && !v) td.textContent = "aperta";
      tr.appendChild(td);
    });
    return tr;
  });
  if (!rows.length) {
    const tr = document.createElement("tr"), td = document.createElement("td");
    td.colSpan = d.colonne.length || 1; td.className = "empty"; td.textContent = "Nessuna pesata con questi filtri";
    tr.appendChild(td); rows.push(tr);
  }
  $("body").replaceChildren(...rows);

  const pagine = Math.max(1, Math.ceil(d.totale / d.righe_per_pagina));
  $("pinfo").textContent = `Pagina ${d.pagina} di ${pagine}`;
  $("prev").disabled = d.pagina <= 1;
  $("next").disabled = d.pagina >= pagine;
}
function search() { st.pagina = 1; load(); }
$("cerca").onclick = search;
$("q").addEventListener("keydown", e => { if (e.key === "Enter") search(); });
for (const k of ["dal", "al", "stato", "righe"]) $(k).addEventListener("change", search);
$("pulisci").onclick = () => { for (const k of ["q", "dal", "al", "stato"]) $(k).value = ""; search(); };
$("prev").onclick = () => { st.pagina--; load(); };
$("next").onclick = () => { st.pagina++; load(); };
$("csv").onclick = () => { location.href = "api/archivio.csv?" + params(false); };
setInterval(() => { if ($("auto").checked && !document.hidden) load(); }, 10000);
load();
</script>
</body>
</html>
"""


def main():
    global POOL, VIEWER_HOST
    if not ORA_PASS:
        raise SystemExit("ORA_PASS non impostata: impostala nell'ambiente o nel .env")
    if not VIEWER_PASS and VIEWER_HOST not in ("127.0.0.1", "localhost", "::1"):
        log.warning("VIEWER_PASS non impostata: ascolto solo su 127.0.0.1 (pagina senza password)")
        VIEWER_HOST = "127.0.0.1"

    POOL = oracledb.create_pool(user=ORA_USER, password=ORA_PASS, dsn=ORA_DSN, min=1, max=4, increment=1)
    load_columns()
    log.info("Connessione Oracle OK → %s, tabella %s (%d colonne)", ORA_DSN, TABLE, len(COLUMNS))

    server = ThreadingHTTPServer((VIEWER_HOST, VIEWER_PORT), Handler)
    log.info("Viewer in ascolto su http://%s:%d/", VIEWER_HOST, VIEWER_PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Arresto in corso...")
    finally:
        server.server_close()
        POOL.close()


if __name__ == "__main__":
    main()
