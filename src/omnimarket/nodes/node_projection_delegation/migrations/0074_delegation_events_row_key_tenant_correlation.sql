-- OMN-28615: the delegation_events row key is (tenant_id, correlation_id),
-- the same pair the writers upsert on.
--
-- A unique constraint or index over exactly correlation_id is replaced whatever
-- its name is (a reconciled legacy table may carry another one), so it is found
-- by its column set. A plain index keeps lookups by run number indexed.
-- Vendored into omnibase_infra byte for byte.
--
-- ORDER: PAUSE THE WRITER, APPLY THIS FILE, START THE NEW WRITER.
--   1. Pause the delegation writer: every runtime that runs
--      node_projection_delegation. Its events wait on their topics.
--   2. Apply this file. It is safe to run again.
--   3. Start the writer that upserts on the pair. It continues from the
--      committed offsets, so the waiting events are written then.
-- No migration runner pauses a writer, and a rollout that applies migrations
-- and then replaces the runtime leaves the old writer running in between, so
-- step 1 belongs to whoever rolls this out.
--
-- WITHOUT THAT ORDER. The table and the writer accept only the same key. The
-- old writer on the new table, and the new writer on the old table, get
-- SQLSTATE 42P10 (no unique constraint matches the ON CONFLICT specification)
-- and store nothing. The runtime delivers such a record again five times; at
-- the sixth equal failure it goes to the dead letter topic and the partition
-- moves on. The dead letter replay sends it back a bounded number of times;
-- while the mismatch lasts it fails again and ends in quarantine, where nothing
-- writes it later by itself.
--
-- WAY BACK. Pause the writer, run rollback/ with this file's name, start the
-- old writer. Postgres refuses that file (23505) once two tenants have a row
-- with the same run number, and then nothing is changed. From then on the way
-- back is forward: keep this key and a writer that upserts on the pair, and
-- repair that writer. Do not delete rows to make the old key fit.

BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS ux_delegation_events_tenant_correlation
    ON public.delegation_events (tenant_id, correlation_id);

DO $$
DECLARE
    v_name text;
BEGIN
    FOR v_name IN
        SELECT c.conname
        FROM pg_constraint c
        WHERE c.conrelid = 'public.delegation_events'::regclass
          AND c.contype = 'u'
          AND (
              SELECT array_agg(a.attname::text)
              FROM unnest(c.conkey) AS k(attnum)
              JOIN pg_attribute a
                ON a.attrelid = c.conrelid AND a.attnum = k.attnum
          ) = ARRAY['correlation_id']::text[]
    LOOP
        EXECUTE format(
            'ALTER TABLE public.delegation_events DROP CONSTRAINT %I', v_name
        );
    END LOOP;

    FOR v_name IN
        SELECT idx.relname
        FROM pg_index i
        JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_attribute a
          ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
        WHERE i.indrelid = 'public.delegation_events'::regclass
          AND i.indisunique
          AND i.indnatts = 1
          AND a.attname = 'correlation_id'
    LOOP
        EXECUTE format('DROP INDEX public.%I', v_name);
    END LOOP;
END$$;

CREATE INDEX IF NOT EXISTS idx_delegation_events_correlation_id
    ON public.delegation_events (correlation_id);

COMMIT;
