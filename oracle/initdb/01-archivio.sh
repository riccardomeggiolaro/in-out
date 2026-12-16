#!/bin/bash
# Crea lo schema ORA_SCHEMA (se diverso da APP_USER) e la tabella ARCHIVIO
# usata da oracle.py, con i permessi per APP_USER. Se esistono già non li tocca.
#
# Variabili:
#   APP_USER    utente applicativo (ORA_USER del .env)      obbligatoria
#   ORA_SCHEMA  schema della tabella                         default PESA_BA
#   ORA_PDB     pluggable database                           default XEPDB1
#   sqlplus nel PATH con ORACLE_HOME/ORACLE_SID impostati (connessione / as sysdba)
#
# Esempi:
#   Oracle installato su Debian: lo lancia install-oracle-db.sh (ORA_PDB=FREEPDB1)
#   Container gvenzl/oracle-xe:
#     docker exec -i -e ORA_SCHEMA=PESA_BA oracle-xe bash < initdb/01-archivio.sh
set -euo pipefail

SCHEMA="${ORA_SCHEMA:-PESA_BA}"
SCHEMA="${SCHEMA^^}"
APPUSER="${APP_USER^^}"
PDB="${ORA_PDB:-XEPDB1}"

sqlplus -s / as sysdba <<SQL
WHENEVER SQLERROR EXIT FAILURE
SET FEEDBACK OFF
ALTER SESSION SET CONTAINER = ${PDB};

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dba_users WHERE username = '${SCHEMA}';
  IF n = 0 THEN
    EXECUTE IMMEDIATE 'CREATE USER ${SCHEMA} NO AUTHENTICATION QUOTA UNLIMITED ON USERS';
  END IF;

  SELECT COUNT(*) INTO n FROM dba_tables WHERE owner = '${SCHEMA}' AND table_name = 'ARCHIVIO';
  IF n = 0 THEN
    EXECUTE IMMEDIATE q'[
      CREATE TABLE ${SCHEMA}.ARCHIVIO (
        ID                  NUMBER(10)    NOT NULL,
        TIPO                VARCHAR2(1),
        CLIENTE1            VARCHAR2(60),
        DESCR               VARCHAR2(15),
        DATA1               DATE,
        ORA1                VARCHAR2(5),
        CK1                 VARCHAR2(30),
        PESO1               NUMBER(12,2),
        DATA2               DATE,
        ORA2                VARCHAR2(5),
        CK2                 VARCHAR2(30),
        PESO2               NUMBER(12,2),
        NETTO               NUMBER(12,2),
        STATO_IMPORTAZIONE  NUMBER(1)     DEFAULT 0,
        CONSTRAINT ARCHIVIO_PK PRIMARY KEY (ID)
      )]';
    EXECUTE IMMEDIATE 'CREATE INDEX ${SCHEMA}.ARCHIVIO_CK1_IX ON ${SCHEMA}.ARCHIVIO (CK1)';
  END IF;

  IF '${SCHEMA}' <> '${APPUSER}' THEN
    EXECUTE IMMEDIATE 'GRANT SELECT, INSERT, UPDATE ON ${SCHEMA}.ARCHIVIO TO ${APPUSER}';
  END IF;
END;
/
EXIT
SQL

echo "Tabella ${SCHEMA}.ARCHIVIO pronta in ${PDB} (utente applicativo: ${APPUSER})"
