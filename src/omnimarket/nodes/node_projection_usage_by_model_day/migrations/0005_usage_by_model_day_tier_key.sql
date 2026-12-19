-- OMN-21161: the route is part of the key; the contract step of OMN-21015.
-- Owner: omnimarket.nodes.node_projection_usage_by_model_day
-- Target database: omnidash_analytics; physical schema: public.
--
-- Migration 0003 (expand) added cost_tier_name and the four-column unique index
-- usage_by_model_day_tier_key, and kept the three-column primary key, so the
-- writer that ran on lanes then kept writing. The writer since omnimarket
-- v0.4.316 follows the key in force: under the three-column key it folds a
-- model's day into one row under not_tier_routed; once the four columns are the
-- key it splits the day by route. This makes the existing unique index the
-- primary key, so no separate index is left and no row can violate the new key.
--
-- Run only after every lane runs a writer at or after v0.4.316 (the trigger on
-- OMN-21161): a writer that still upserts ON CONFLICT (tenant_id, usage_day,
-- model_id) fails every write once this has run.
--
-- The forward runner is psql -v ON_ERROR_STOP=1 -f <file> with no
-- --single-transaction, so everything is inside one DO block, which is one
-- transaction: a failure leaves the three-column key in place, and nothing
-- follows END$$. The lock timeout, local to that transaction, keeps it from
-- queueing writers behind it: if a write holds the table for 5 seconds it
-- fails, changes nothing, and is run again.
-- Re-runnable: it does nothing once the four columns are the key.
-- Rows stored before it keep their values; days folded under not_tier_routed
-- are not backfilled (out of scope on OMN-21161).
DO $$
DECLARE
    key_columns TEXT[];
BEGIN
    PERFORM pg_catalog.set_config('lock_timeout', '5s', true);
    SELECT array_agg(a.attname::TEXT ORDER BY array_position(c.conkey, a.attnum))
      INTO key_columns
      FROM pg_catalog.pg_constraint AS c
      JOIN pg_catalog.pg_attribute AS a
        ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
     WHERE c.conrelid = 'public.usage_by_model_day'::regclass
       AND c.contype = 'p';
    IF key_columns IS DISTINCT FROM ARRAY['tenant_id', 'usage_day', 'model_id', 'cost_tier_name'] THEN
        LOCK TABLE public.usage_by_model_day IN ACCESS EXCLUSIVE MODE;
        ALTER TABLE public.usage_by_model_day DROP CONSTRAINT usage_by_model_day_pkey;
        ALTER TABLE public.usage_by_model_day
            ADD CONSTRAINT usage_by_model_day_pkey PRIMARY KEY USING INDEX usage_by_model_day_tier_key;
    END IF;
END$$;
