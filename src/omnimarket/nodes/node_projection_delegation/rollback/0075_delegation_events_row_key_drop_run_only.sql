-- OMN-28615 rollback: add the unique key on correlation_id again.
--
-- Fails, and changes nothing, unless each correlation_id is on one row.
--
-- Manual execution only. rollback/ is read by no runner, and this does not
-- remove 0075's ledger row.

BEGIN;

ALTER TABLE public.delegation_events
    ADD CONSTRAINT delegation_events_correlation_id_key UNIQUE (correlation_id);
DROP INDEX IF EXISTS public.idx_delegation_events_correlation_id;

COMMIT;
