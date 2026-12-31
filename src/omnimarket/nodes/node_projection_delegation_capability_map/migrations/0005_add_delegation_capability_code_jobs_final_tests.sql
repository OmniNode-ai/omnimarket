-- OMN-28279. Owned by omnimarket.nodes.node_projection_delegation_capability_map.
-- Whether the job's own whole declared suite passed, failed or gave no result on
-- the code it ended with. NULL for an event that did not say.
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS final_tests TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.delegation_capability_code_jobs'::regclass AND conname = 'delegation_capability_code_jobs_final_tests_check'
    ) THEN
        ALTER TABLE public.delegation_capability_code_jobs
            ADD CONSTRAINT delegation_capability_code_jobs_final_tests_check CHECK (final_tests IN ('passed', 'failed', 'no_result'));
    END IF;
END$$;
