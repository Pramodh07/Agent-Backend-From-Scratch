#!/bin/sh
# Runs during the analytics Postgres container's first initialisation.
set -eu

DIR="/sample_db"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f "$DIR/01_schema.sql"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f "$DIR/02_seed.sql"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -v "ro_user=${ANALYTICS_DB_USER}" \
    -v "ro_password=${ANALYTICS_DB_PASSWORD}" \
    -f "$DIR/03_readonly_role.sql"
