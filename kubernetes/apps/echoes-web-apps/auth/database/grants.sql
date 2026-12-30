\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog, public;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF current_database() <> 'portal_secondary' OR current_user <> 'portal_secondary_migrate'
       OR (SELECT version FROM portal_version WHERE singleton) IS DISTINCT FROM 3 THEN
        RAISE EXCEPTION 'Unexpected database, migration role or schema';
    END IF;
END $$;

-- The existing session and version permissions stay unchanged. No default grants.
GRANT USAGE ON SEQUENCE portal_observation TO portal_secondary_runtime;
GRANT SELECT, INSERT ON portal_bindings, portal_authority, portal_authority_changes,
    portal_operators, portal_losses TO portal_secondary_runtime;
-- A row lock requires UPDATE on a column. Identity columns stay immutable.
GRANT UPDATE (created_at) ON portal_bindings TO portal_secondary_runtime;
GRANT UPDATE (next_check, revision, verified_at, gm_rank, developer, restricted, observation)
    ON portal_authority TO portal_secondary_runtime;
GRANT UPDATE (attempts, next_attempt, receipt, outcome, delivered_at)
    ON portal_losses TO portal_secondary_runtime;
COMMIT;
