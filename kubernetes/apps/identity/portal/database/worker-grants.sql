-- Run with psql -X -d portal as database administrator after the worker
-- login and schema reconcile, before importing records from the old volume.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
SET LOCAL ROLE portal_owner;

DO $$
BEGIN
    IF current_database() <> 'portal' THEN
        RAISE EXCEPTION 'Expected the portal database';
    END IF;
    IF NOT has_schema_privilege('portal_worker', 'portal_worker', 'USAGE')
        OR has_schema_privilege('portal_worker', 'portal_worker', 'CREATE')
        OR has_schema_privilege('portal_worker', 'public', 'USAGE')
        OR has_schema_privilege('portal_worker', 'public', 'CREATE') THEN
        RAISE EXCEPTION 'Check the worker schema grants before continuing';
    END IF;
END $$;

-- These hashes establish whether a Forgejo picture is still worker-managed.
-- Keep them separate from browser sessions and preserve them on restore.
CREATE TABLE IF NOT EXISTS portal_worker.avatars (
    key text PRIMARY KEY CHECK (key COLLATE "C" ~ '^[0-9a-f]{64}$'),
    source text NOT NULL CHECK (source COLLATE "C" ~ '^[0-9a-f]{64}$'),
    applied text NOT NULL CHECK (applied COLLATE "C" ~ '^[0-9a-f]{64}$')
);

REVOKE ALL ON TABLE portal_worker.avatars FROM PUBLIC, portal_worker, portal_runtime, portal_migrate;
GRANT SELECT, INSERT, UPDATE ON TABLE portal_worker.avatars TO portal_worker;
COMMIT;
