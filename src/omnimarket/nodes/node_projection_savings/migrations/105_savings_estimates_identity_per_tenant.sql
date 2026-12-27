-- OMN-28636: a savings_estimates row is identified per tenant and run number.
-- The identity is (session_id, event_timestamp, model_local,
-- model_cloud_baseline, tenant_id), the same five columns the writers upsert on.
--
-- The index keeps its name, so 074's CREATE UNIQUE INDEX IF NOT EXISTS stays a
-- no-op when the files are applied again. A unique constraint or index over
-- exactly the four columns without the tenant is dropped whatever its name is.
--
-- Apply together with the writer: an upsert naming the other column set has no
-- index to conflict on.

BEGIN;

DO $$
DECLARE
    v_name text;
    v_constraint text;
BEGIN
    FOR v_name, v_constraint IN
        SELECT idx.relname, con.conname
        FROM pg_index i
        JOIN pg_class idx ON idx.oid = i.indexrelid
        LEFT JOIN pg_constraint con
          ON con.conindid = i.indexrelid AND con.conrelid = i.indrelid
        WHERE i.indrelid = 'public.savings_estimates'::regclass
          AND i.indisunique
          AND (
              SELECT array_agg(a.attname::text ORDER BY a.attname::text)
              FROM unnest(i.indkey) AS k(attnum)
              JOIN pg_attribute a
                ON a.attrelid = i.indrelid AND a.attnum = k.attnum
          ) = ARRAY[
              'event_timestamp', 'model_cloud_baseline', 'model_local', 'session_id'
          ]::text[]
    LOOP
        IF v_constraint IS NULL THEN
            EXECUTE format('DROP INDEX public.%I', v_name);
        ELSE
            EXECUTE format(
                'ALTER TABLE public.savings_estimates DROP CONSTRAINT %I',
                v_constraint
            );
        END IF;
    END LOOP;
END$$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_savings_estimates_identity
    ON public.savings_estimates (
        session_id,
        event_timestamp,
        model_local,
        model_cloud_baseline,
        tenant_id
    );

COMMIT;
