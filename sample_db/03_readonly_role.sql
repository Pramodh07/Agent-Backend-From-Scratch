-- Create a SELECT-only analytics role and grant it read access.
-- Invoked by 10-init.sh with -v ro_user=... -v ro_password=...
-- format() with %I/%L safely quotes identifiers and literals.

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'ro_user', :'ro_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ro_user')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'ro_user')
\gexec

SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'ro_user')
\gexec

SELECT format('GRANT SELECT ON ALL TABLES IN SCHEMA public TO %I', :'ro_user')
\gexec

SELECT format(
    'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO %I',
    :'ro_user'
)
\gexec

SELECT format(
    'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM %I',
    :'ro_user'
)
\gexec
