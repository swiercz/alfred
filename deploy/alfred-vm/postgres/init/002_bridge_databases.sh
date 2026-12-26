#!/usr/bin/env bash
# Automatically provision local Matrix & Mautrix bridge databases on fresh PostgreSQL init.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<-EOSQL
    CREATE DATABASE synapse ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0 OWNER ${POSTGRES_USER};
    CREATE DATABASE mautrix_whatsapp OWNER ${POSTGRES_USER};
    CREATE DATABASE mautrix_meta OWNER ${POSTGRES_USER};
EOSQL
