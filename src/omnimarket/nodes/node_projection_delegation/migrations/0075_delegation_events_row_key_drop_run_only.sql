-- OMN-28615: the second schema step of the (tenant_id, correlation_id) row key:
-- take the unique key on correlation_id alone away.
--
-- ORDER: apply this file only after every running delegation writer upserts on
-- the pair. A writer that upserts on correlation_id gets SQLSTATE 42P10 once
-- this file has run and stores nothing. The pair's unique index comes from the
-- 0074 step of the same ticket.
--
-- A unique constraint or index over exactly correlation_id is found by its
-- column set, because a reconciled legacy table may carry it under another
-- name. A plain index keeps lookups by run number indexed. Safe to run again.
--
-- WAY BACK. rollback/ with this file's name adds the key again. Postgres
-- refuses it (23505) once two rows carry the same correlation_id, and then
-- nothing is changed; from then on the way back is forward. Do not delete rows
-- to make the key fit.

BEGIN;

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
