-- OMN-28615 rollback: restore uniqueness on correlation_id alone.
--
-- Fails, and changes nothing, when two tenants already hold one run number:
-- remove or renumber those rows first. The writer built for 0074 upserts on
-- (tenant_id, correlation_id), so roll the writer back before running this.
--
-- Manual execution only. rollback/ is read by no runner, and this does not
-- remove 0074's ledger row.

BEGIN;

ALTER TABLE public.delegation_events
    ADD CONSTRAINT delegation_events_correlation_id_key UNIQUE (correlation_id);
DROP INDEX IF EXISTS public.ux_delegation_events_tenant_correlation;
DROP INDEX IF EXISTS public.idx_delegation_events_correlation_id;

COMMIT;
