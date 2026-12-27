-- =============================================================================
-- MIGRATION: the control of a reading, a refusal and a contradiction
-- =============================================================================
-- Ticket:  OMN-28328
-- Owner:   omnimarket.nodes.node_projection_criterion_reading
-- Version: 1.0.0
--
-- A reading that says "met" shows nothing unless the same expectation failed on
-- a control, and a second payload under a stored key must stay visible instead
-- of being dropped. All four columns are nullable and have no default, so a row
-- stored before this file reads back with four NULLs. A NULL control means
-- "stored before the control was kept" and never looks like a control.
--
-- The table does NOT refuse a new "met" without a control: rows stored before
-- this file are exactly that, and a CHECK cannot tell them from a new one.
-- Keeping a new one out is the writer's rule.
--
-- Additive and repeatable. The grants of 0000 are table-wide and cover the new
-- columns, so no grant changes here and the runtime role gets no DELETE.
--
-- Locks: every ALTER TABLE below takes ACCESS EXCLUSIVE on this one table. Each
-- ADD COLUMN changes the catalog only and rewrites no row. Each ADD CONSTRAINT
-- reads every row once to validate at once; the table holds one row per lab
-- reading, so that read is short. A second run repeats the ADD COLUMN locks,
-- finds the columns and the constraints, and reads no row.
-- =============================================================================

-- The command and the line of a control that failed the same expectation.
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS control_command TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS control_line TEXT;
-- Why a reading that said "met" was not accepted as such.
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS refusal TEXT;
-- The first other payload that came under the same key.
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS contradicted_by JSONB;

-- ADD CONSTRAINT has no IF NOT EXISTS, so each one is added only when the table
-- does not hold it yet.
DO $$
BEGIN
    -- Both halves of a control or neither. The IS NOT NULL tests are needed: a
    -- CHECK passes when its expression is NULL.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'omninode_internal.criterion_readings'::regclass
          AND conname = 'criterion_readings_control_whole'
    ) THEN
        ALTER TABLE omninode_internal.criterion_readings
            ADD CONSTRAINT criterion_readings_control_whole
            CHECK (
                (control_command IS NULL AND control_line IS NULL)
                OR (control_command IS NOT NULL AND control_line IS NOT NULL
                    AND control_command ~ '\S' AND control_line ~ '\S')
            );
    END IF;

    -- A refusal says something and never stands on a reading kept as "met".
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'omninode_internal.criterion_readings'::regclass
          AND conname = 'criterion_readings_refusal_not_on_met'
    ) THEN
        ALTER TABLE omninode_internal.criterion_readings
            ADD CONSTRAINT criterion_readings_refusal_not_on_met
            CHECK (refusal IS NULL OR (refusal ~ '\S' AND verdict <> 'met'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'omninode_internal.criterion_readings'::regclass
          AND conname = 'criterion_readings_contradiction_is_object'
    ) THEN
        ALTER TABLE omninode_internal.criterion_readings
            ADD CONSTRAINT criterion_readings_contradiction_is_object
            CHECK (contradicted_by IS NULL
                   OR jsonb_typeof(contradicted_by) = 'object');
    END IF;
END
$$;
