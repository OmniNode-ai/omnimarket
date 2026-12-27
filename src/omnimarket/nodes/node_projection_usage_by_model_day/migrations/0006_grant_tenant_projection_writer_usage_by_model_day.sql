-- OMN-26056: the tenant projection writer's grants on the usage tables, apart from the fenced 0001.
-- Owner: omnimarket.nodes.node_projection_usage_by_model_day
-- Target database: omnidash_analytics; physical schema: public.
--
-- 0001 holds these grants together with ENABLE/FORCE row-level security, and the
-- forward runners fence it until an operator releases that step. On a fenced
-- database the writer held no INSERT, so every call was refused ("permission
-- denied for table usage_by_model_day_calls") and no usage row was stored. The
-- grants are repeated here so the writer can write; row-level security stays in
-- 0001, untouched. Idempotent where 0001 already ran. DELETE comes from 0003.

DO $require_tenant_projection_writer$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname = 'tenant_projection_writer'
    ) THEN
        RAISE EXCEPTION
            'tenant_projection_writer role missing; apply flat migration 103 before node migrations';
    END IF;
END
$require_tenant_projection_writer$;

GRANT USAGE ON SCHEMA public TO tenant_projection_writer;
GRANT SELECT, INSERT, UPDATE
    ON public.usage_by_model_day_calls, public.usage_by_model_day
    TO tenant_projection_writer;
GRANT USAGE
    ON SEQUENCE public.usage_by_model_day_projection_cursor_seq
    TO tenant_projection_writer;

SELECT 1 / count(*) AS usage_by_model_day_writer_grant_assertion
WHERE has_table_privilege(
    'tenant_projection_writer', 'public.usage_by_model_day_calls', 'INSERT'
);
