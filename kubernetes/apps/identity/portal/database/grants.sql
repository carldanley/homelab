-- Run with psql -X -d portal as the database administrator after each -migrate.
-- Use the pinned application image for the one-off job, with PORTAL_ORIGIN
-- and PORTAL_DATABASE_DIR pointing at the migration URL, CA and stable state-key.
-- Keep the job out of service selectors. Remove the temporary migration mount
-- and check both containers with -check and their own mounts before cutover.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL ROLE portal_migrate;
DO $$
BEGIN
    IF current_database() <> 'portal' THEN
        RAISE EXCEPTION 'Expected the portal database';
    END IF;
END $$;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO portal_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE ON SEQUENCES TO portal_runtime;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO portal_runtime;

-- Narrow the default grants for known tables, including the read-only version marker.
REVOKE ALL ON portal_version, portal_state, portal_authority, portal_losses,
    portal_bindings, portal_authority_changes, portal_operators FROM portal_runtime;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO portal_runtime;
GRANT INSERT, UPDATE, DELETE ON portal_state TO portal_runtime;
GRANT INSERT, UPDATE ON portal_authority, portal_losses TO portal_runtime;
GRANT INSERT ON portal_bindings, portal_authority_changes, portal_operators TO portal_runtime;
-- SELECT FOR UPDATE requires UPDATE on at least one column.
GRANT UPDATE (created_at) ON portal_bindings TO portal_runtime;
COMMIT;

-- Recovery: keep the matching state-key in the vault, outside database backups.
-- For a logical restore use pg_dump --exclude-table-data=public.portal_state.
-- For physical recovery restore to an isolated cluster, then export as above.
-- To roll back to memory, drain the portal and revert only its database mount,
-- environment and reload trigger. Retain the database, bindings and sequences.
-- Before reconnecting to an abandoned or restored database, stop all writers,
-- clear only public.portal_state and run -check. Never replay sessions or codes.
