-- OMN-27064: lexical predecessor to immutable 0010. A database that holds the
-- four dashboard read views in an older column shape fails 0010 with
-- "cannot drop columns from view", because CREATE OR REPLACE VIEW can only add
-- columns at the end. Drop the four stale views so 0010 can create them.
--
-- 0010 is applied history on other environments and its checksum is declared in
-- the forward-migration manifest, so it is not edited. This file therefore drops
-- the views only while 0010 is not recorded as applied in the runner's ledger
-- (platform_catalog.schema_migrations); where 0010 is recorded it changes
-- nothing. A view that depends on one of the four is never dropped with
-- CASCADE: the migration refuses and names the dependent.
BEGIN;

DO $omn27064_drop_stale_views$
DECLARE
    v_view TEXT;
    v_dependents TEXT;
BEGIN
    -- to_regclass() raises (it does not return NULL) for a schema the role cannot use, so the schema privilege is
    -- read first. A role that cannot read the ledger cannot tell whether 0010 ran and leaves the views alone.
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'platform_catalog')
       OR NOT has_schema_privilege('platform_catalog', 'USAGE') THEN
        RAISE NOTICE 'OMN-27064: migration ledger schema absent or unreadable; leaving the dashboard views as they are';
        RETURN;
    END IF;

    IF to_regclass('platform_catalog.schema_migrations') IS NULL
       OR NOT has_table_privilege(to_regclass('platform_catalog.schema_migrations'), 'SELECT') THEN
        RAISE NOTICE 'OMN-27064: no readable migration ledger; leaving the dashboard views as they are';
        RETURN;
    END IF;

    IF EXISTS (
        SELECT 1 FROM platform_catalog.schema_migrations
        WHERE migration_stream = 'node:node_projection_delegation'
          AND version = 'node:node_projection_delegation:0010_create_delegation_dashboard_projection_views.sql'
    ) THEN
        RAISE NOTICE 'OMN-27064: 0010 is recorded as applied; leaving the dashboard views as they are';
        RETURN;
    END IF;

    FOREACH v_view IN ARRAY ARRAY[
        'projection_delegation_summary',
        'projection_delegation_model_routing',
        'projection_delegation_quality_gate',
        'projection_delegation_token_usage'
    ]
    LOOP
        IF to_regclass('public.' || v_view) IS NULL THEN
            CONTINUE;
        END IF;

        SELECT string_agg(DISTINCT dependent.oid::regclass::text, ', ')
          INTO v_dependents
          FROM pg_catalog.pg_depend dep
          JOIN pg_catalog.pg_rewrite rewrite ON rewrite.oid = dep.objid
          JOIN pg_catalog.pg_class dependent ON dependent.oid = rewrite.ev_class
         WHERE dep.refobjid = to_regclass('public.' || v_view)
           AND dep.classid = 'pg_catalog.pg_rewrite'::regclass
           AND dependent.oid <> dep.refobjid;
        IF v_dependents IS NOT NULL THEN
            RAISE EXCEPTION 'OMN-27064: % has dependent relations (%); drop or rebuild them first, this migration never uses CASCADE',
                v_view, v_dependents;
        END IF;

        EXECUTE format('DROP VIEW public.%I', v_view);
    END LOOP;
END
$omn27064_drop_stale_views$;

COMMIT;
