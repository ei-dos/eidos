#!/bin/bash
set -euo pipefail

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=index_password="$EIDOS_M7_INDEX_PASSWORD" \
  --set=airflow_password="$EIDOS_M7_AIRFLOW_PASSWORD" <<'SQL'
CREATE ROLE eidos_m7_index LOGIN PASSWORD :'index_password';
CREATE DATABASE eidos_m7_batch OWNER eidos_m7_index;
CREATE ROLE eidos_m7_airflow LOGIN PASSWORD :'airflow_password';
CREATE DATABASE eidos_m7_airflow OWNER eidos_m7_airflow;
SQL
