-- OMN-27064: lexical predecessor to immutable 0001. A database whose
-- projection_delegation_inference_response_text was already re-keyed per tenant
-- by 0002, with no ledger row for 0001, replays 0001: its shape reconciliation
-- re-adds CHECK (singleton_key = 'global'), which fails on the row keyed
-- 'omninode'. 0001 and 0002 are applied history elsewhere and are not edited.
--
-- Acts only while 0001 is not recorded in platform_catalog.schema_migrations
-- and the table already carries tenant_id. It then
--   1. removes the empty placeholder row keyed 'omninode' (0001 seeds 'global'
--      again and 0002 re-keys it to the same value, so nothing is lost); a row
--      keyed 'omninode' that holds data is refused by name, never guessed at;
--   2. adds a vacuous CHECK under the constraint name 0001 looks for, so 0001
--      adds nothing; 0002 drops that name again.
BEGIN;

DO $omn27064_inference_response_rekeyed$
DECLARE
    v_holds_data BOOLEAN;
BEGIN
    IF to_regclass('platform_catalog.schema_migrations') IS NULL
       OR to_regclass('public.projection_delegation_inference_response_text') IS NULL THEN
        RAISE NOTICE 'OMN-27064: no migration ledger or no table; nothing to do';
        RETURN;
    END IF;

    IF EXISTS (
        SELECT 1 FROM platform_catalog.schema_migrations
        WHERE migration_stream = 'node:node_projection_delegation_inference_response'
          AND version = 'node:node_projection_delegation_inference_response:0001_create_projection_delegation_inference_response_text.sql'
    ) THEN
        RAISE NOTICE 'OMN-27064: 0001 is recorded as applied; nothing to do';
        RETURN;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.projection_delegation_inference_response_text'::regclass AND attname = 'tenant_id' AND NOT attisdropped
    ) THEN
        RAISE NOTICE 'OMN-27064: table is not re-keyed per tenant; 0001 applies as written';
        RETURN;
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM public.projection_delegation_inference_response_text
        WHERE singleton_key = 'omninode'
          AND (provisioned OR recent_responses <> '[]'::jsonb OR latest_generated_text <> '')
    ) INTO v_holds_data;
    IF v_holds_data THEN
        RAISE EXCEPTION 'OMN-27064: the row keyed omninode in % holds data; replaying 0001 and 0002 would collide with it. This needs a data ruling and the migration refuses to guess.', 'public.projection_delegation_inference_response_text';
    END IF;

    DELETE FROM public.projection_delegation_inference_response_text
    WHERE singleton_key = 'omninode';

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.projection_delegation_inference_response_text'::regclass
          AND conname = 'projection_delegation_inference_response_te_singleton_key_check'
    ) THEN
        ALTER TABLE public.projection_delegation_inference_response_text
            ADD CONSTRAINT projection_delegation_inference_response_te_singleton_key_check
            CHECK (singleton_key IS NOT NULL);
    END IF;
END
$omn27064_inference_response_rekeyed$;

COMMIT;
