#!/bin/sh
set -eu

psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set ON_ERROR_STOP=1 \
  --set app_user="$EIDOS_V08_DB_USER" \
  --set app_password="$EIDOS_V08_DB_PASSWORD" \
  --set db_name="$EIDOS_V08_DB_NAME" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app_user', :'app_password') \gexec
SELECT format('ALTER DATABASE %I OWNER TO %I', :'db_name', :'app_user') \gexec
SELECT format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO %I', :'db_name', :'app_user') \gexec
GRANT USAGE, CREATE ON SCHEMA public TO :"app_user";
CREATE EXTENSION IF NOT EXISTS vector;
SQL
