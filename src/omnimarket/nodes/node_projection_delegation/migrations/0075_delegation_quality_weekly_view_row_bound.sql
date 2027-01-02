-- OMN-23369: bound the row of the weekly delegation-quality view of 0073.
-- The writer publishes the row, one per tenant, as one record of at most
-- 1,048,576 bytes, and the row held every week by every task type and model.
-- It is now bounded by construction:
--   * it serves the newest 8 ISO weeks, ending at the tenant's last week with
--     runs (the dashboard section reads the last 8 weeks);
--   * a task type or model name is its first 120 characters;
--   * the 100 pairs with the most runs in those weeks are listed, ties by name,
--     and every other pair is folded into the pair 'other task types' and
--     'other models', so each week's runs, first-try passes and moves down the
--     chain still add up.
-- A row is at most 101 pairs by 8 weeks. total_runs still counts every week.
-- The local store's view is not bounded: it publishes no record.
-- Nothing else differs from 0073.
-- CREATE OR REPLACE resets reloptions, so security_invoker is set again.
-- Vendored into omnibase_infra byte for byte.

BEGIN;

CREATE OR REPLACE VIEW public.projection_delegation_quality_weekly AS
WITH eligible AS (
    SELECT
        tenant_id,
        created_at,
        left(task_type, 120) AS task_type,
        date_trunc('week', created_at AT TIME ZONE 'UTC')::date AS week_start,
        left(attempt_history -> 0 ->> 'model_id', 120) AS model_id,
        CASE
            WHEN (attempt_history -> 0 ->> 'attempt_kind') = 'first_try'
             AND (attempt_history -> 0 -> 'quality_gate_passed') = 'true'::jsonb
             AND COALESCE(attempt_history -> 0 -> 'failure_class', 'null'::jsonb) = 'null'::jsonb
             AND terminal_ok IS TRUE
            THEN 1 ELSE 0
        END AS first_try_pass,
        CASE
            WHEN EXISTS (
                SELECT 1
                FROM jsonb_array_elements(attempt_history) WITH ORDINALITY AS rung(value, position)
                WHERE rung.position > 1
                  AND (rung.value ->> 'model_id') IS DISTINCT FROM (attempt_history -> 0 ->> 'model_id')
            )
            THEN 1 ELSE 0
        END AS moved
    FROM public.delegation_events
    WHERE data_source IS DISTINCT FROM 'experiment'
      AND tenant_id IS NOT NULL
      AND CASE
            WHEN jsonb_typeof(attempt_history) = 'array'
            THEN jsonb_array_length(attempt_history) > 0
            ELSE false
          END
),
bounds AS (
    SELECT
        tenant_id,
        MIN(week_start) AS first_week,
        MAX(week_start) AS last_week,
        MAX(created_at) AS latest_projection_updated_at,
        COUNT(*)::int AS total_runs
    FROM eligible
    GROUP BY tenant_id
),
served AS (
    SELECT
        eligible.tenant_id,
        eligible.week_start,
        eligible.task_type,
        eligible.model_id,
        COUNT(*)::int AS runs,
        SUM(eligible.first_try_pass)::int AS first_try_passes,
        SUM(eligible.moved)::int AS moved_down_chain
    FROM eligible
    JOIN bounds ON bounds.tenant_id = eligible.tenant_id
    WHERE eligible.week_start >= bounds.last_week - 49
    GROUP BY eligible.tenant_id, eligible.week_start, eligible.task_type, eligible.model_id
),
weighed AS (
    SELECT
        served.*,
        SUM(runs) OVER (PARTITION BY tenant_id, task_type, model_id) AS pair_runs
    FROM served
),
ranked AS (
    SELECT
        weighed.*,
        DENSE_RANK() OVER (
            PARTITION BY tenant_id
            ORDER BY pair_runs DESC, task_type COLLATE "C" NULLS FIRST, model_id COLLATE "C" NULLS FIRST
        ) AS pair_rank
    FROM weighed
),
counted AS (
    SELECT
        tenant_id,
        week_start,
        CASE WHEN pair_rank <= 100 THEN task_type ELSE 'other task types' END AS task_type,
        CASE WHEN pair_rank <= 100 THEN model_id ELSE 'other models' END AS model_id,
        SUM(runs)::int AS runs,
        SUM(first_try_passes)::int AS first_try_passes,
        SUM(moved_down_chain)::int AS moved_down_chain
    FROM ranked
    GROUP BY 1, 2, 3, 4
),
tenants AS (
    SELECT tenant_id, MAX(created_at) AS latest_projection_updated_at
    FROM public.delegation_events
    WHERE tenant_id IS NOT NULL
    GROUP BY tenant_id
),
weeks AS (
    SELECT tenant_id, generate_series(GREATEST(first_week, last_week - 49), last_week, interval '7 days')::date AS week_start
    FROM bounds
),
pairs AS (
    SELECT DISTINCT tenant_id, task_type, model_id
    FROM counted
),
cells AS (
    SELECT
        weeks.tenant_id AS tenant_id,
        weeks.week_start AS week_start,
        pairs.task_type AS task_type,
        pairs.model_id AS model_id
    FROM weeks
    JOIN pairs ON pairs.tenant_id = weeks.tenant_id
),
cell_rows AS (
    SELECT
        cells.tenant_id AS tenant_id,
        to_char(cells.week_start, 'IYYY-"W"IW') AS iso_week,
        cells.week_start AS week_start,
        to_char(cells.week_start, 'YYYY-MM-DD') AS week_start_text,
        cells.task_type AS task_type,
        cells.model_id AS model_id,
        COALESCE(counted.runs, 0) AS runs,
        COALESCE(counted.first_try_passes, 0) AS first_try_passes,
        COALESCE(counted.moved_down_chain, 0) AS moved_down_chain,
        CASE WHEN COALESCE(counted.runs, 0) > 0 THEN counted.first_try_passes::float8 / counted.runs END AS first_try_pass_rate,
        CASE WHEN COALESCE(counted.runs, 0) > 0 THEN counted.moved_down_chain::float8 / counted.runs END AS moved_down_chain_rate,
        bounds.latest_projection_updated_at AS latest_projection_updated_at,
        bounds.total_runs AS total_runs
    FROM cells
    LEFT JOIN counted
      ON counted.tenant_id = cells.tenant_id
     AND counted.week_start = cells.week_start
     AND counted.task_type IS NOT DISTINCT FROM cells.task_type
     AND counted.model_id IS NOT DISTINCT FROM cells.model_id
    JOIN bounds ON bounds.tenant_id = cells.tenant_id
)
SELECT
    tenants.tenant_id AS tenant_id,
    COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'iso_week', cell_rows.iso_week,
                'week_start', cell_rows.week_start_text,
                'task_type', cell_rows.task_type,
                'model_id', cell_rows.model_id,
                'runs', cell_rows.runs,
                'first_try_passes', cell_rows.first_try_passes,
                'moved_down_chain', cell_rows.moved_down_chain,
                'first_try_pass_rate', cell_rows.first_try_pass_rate,
                'moved_down_chain_rate', cell_rows.moved_down_chain_rate
            )
            ORDER BY cell_rows.week_start DESC, cell_rows.task_type COLLATE "C" NULLS FIRST, cell_rows.model_id COLLATE "C" NULLS FIRST
        ) FILTER (WHERE cell_rows.iso_week IS NOT NULL),
        '[]'::jsonb
    ) AS cells,
    COALESCE(MAX(cell_rows.total_runs), 0) AS total_runs,
    COALESCE(MAX(cell_rows.latest_projection_updated_at), MAX(tenants.latest_projection_updated_at)) AS latest_projection_updated_at
FROM tenants
LEFT JOIN cell_rows ON cell_rows.tenant_id = tenants.tenant_id
GROUP BY tenants.tenant_id;

ALTER VIEW public.projection_delegation_quality_weekly SET (security_invoker = true);

GRANT SELECT ON public.projection_delegation_quality_weekly TO app_dashboard;
GRANT SELECT ON public.projection_delegation_quality_weekly TO tenant_projection_writer;

COMMIT;
