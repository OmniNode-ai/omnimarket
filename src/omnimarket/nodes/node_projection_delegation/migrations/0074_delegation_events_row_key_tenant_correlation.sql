-- OMN-28615: a delegation row is one run of one tenant.
--
-- delegation_events was unique on correlation_id alone (0007), and the writer
-- upserted on that key. The key is now (tenant_id, correlation_id): the same run
-- number held by two tenants is two rows.
--
-- The unique constraint on correlation_id alone is dropped whatever its name is
-- (a reconciled legacy table may carry another one), so it is found by its
-- column set. A plain index keeps lookups by run number indexed.
-- Vendored into omnibase_infra byte for byte.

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
