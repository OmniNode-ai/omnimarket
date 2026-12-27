-- OMN-28615 rollback: return the row key to correlation_id.
--
-- Fails, and changes nothing, unless each correlation_id is on one row. Roll the
-- writer back before running this.
--
-- Manual execution only. rollback/ is read by no runner, and this does not
-- remove 0074's ledger row.

BEGIN;

ALTER TABLE public.delegation_events
    ADD CONSTRAINT delegation_events_correlation_id_key UNIQUE (correlation_id);
DROP INDEX IF EXISTS public.ux_delegation_events_tenant_correlation;
DROP INDEX IF EXISTS public.idx_delegation_events_correlation_id;

COMMIT;
