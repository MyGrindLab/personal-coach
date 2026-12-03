-- Runs once, on first start of an empty data volume (docker-entrypoint-initdb.d).
-- POSTGRES_DB (coach) is created by the image itself; this adds the test database
-- used by `make test-backend`. Owner = POSTGRES_USER (the user running this script).
SELECT 'CREATE DATABASE coach_test'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'coach_test')\gexec
