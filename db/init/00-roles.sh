#!/bin/sh
# Runs once when the PostgreSQL data volume is first initialised (docker-entrypoint-initdb.d).
# Passwords come from the container environment; defaults exist only for the local profile.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE qf_owner LOGIN PASSWORD '${QF_OWNER_PASSWORD:-qf_owner_local}' NOSUPERUSER NOCREATEROLE;
CREATE ROLE qf_app LOGIN PASSWORD '${QF_APP_PASSWORD:-qf_app_local}' NOSUPERUSER NOBYPASSRLS NOCREATEROLE;
CREATE ROLE qf_worker LOGIN PASSWORD '${QF_WORKER_PASSWORD:-qf_worker_local}' NOSUPERUSER NOBYPASSRLS NOCREATEROLE;
CREATE DATABASE qualityflow OWNER qf_owner;
CREATE ROLE mlflow LOGIN PASSWORD '${QF_MLFLOW_DB_PASSWORD:-mlflow_local}' NOSUPERUSER NOBYPASSRLS;
CREATE DATABASE mlflow OWNER mlflow;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname qualityflow <<SQL
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO qf_owner;
REVOKE CONNECT ON DATABASE qualityflow FROM PUBLIC;
GRANT CONNECT ON DATABASE qualityflow TO qf_owner, qf_app, qf_worker;
REVOKE CONNECT ON DATABASE mlflow FROM PUBLIC;
GRANT CONNECT ON DATABASE mlflow TO mlflow;
SQL
