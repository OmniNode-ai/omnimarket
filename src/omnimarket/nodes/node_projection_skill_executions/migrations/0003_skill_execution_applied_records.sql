-- OMN-28335: each minute row keeps the identity of every record it has counted.
--
-- The writer adds a record onto the row's counters. A record delivered twice was
-- counted twice. The conflict arm now appends the identity and skips a row that
-- already holds it, so this column must exist before the new writer starts.
--
-- A row holds only its own minute's records. The column is not served: projection_api
-- does not list it. Rows written before this migration read as an empty list.
ALTER TABLE public.skill_execution_snapshots
    ADD COLUMN IF NOT EXISTS applied_records TEXT[] NOT NULL DEFAULT '{}';
