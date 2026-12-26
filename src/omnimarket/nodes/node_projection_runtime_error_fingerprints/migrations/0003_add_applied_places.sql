-- OMN-28338: a runtime-error record read again from its topic place adds nothing.
--
-- last_applied_event_id (0002) remembers one record, so a record redelivered
-- after another record of the same fingerprint was counted again. This column
-- keeps, per "<topic>/<partition>", the offset and event time of the last 256
-- records applied to the row, and a floor for the ones before them.
--
-- A row written before this migration starts empty: the first re-reading of a
-- record it already counted is counted once more, and not after that.
-- The table grant of 0001 covers the new column. Re-running is a no-op.

ALTER TABLE omninode_internal.runtime_error_fingerprints
    ADD COLUMN IF NOT EXISTS applied_places JSONB NOT NULL DEFAULT '{}'::jsonb;
