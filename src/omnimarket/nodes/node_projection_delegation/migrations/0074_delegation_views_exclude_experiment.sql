-- OMN-23169: leave synthetic runs (data_source 'experiment', migration 0064) out of the
-- quality-gate, model-routing, token-usage and per-day views, as 0068 did for the summary.
--
-- Each view below is the latest definition of its source migration with one change: every
-- read of delegation_events skips experiment rows. IS DISTINCT FROM keeps a row whose
-- data_source is NULL. delegation_events keeps every row, so Runs still lists the run.
-- Columns are unchanged, so CREATE OR REPLACE VIEW applies and existing grants stay.

BEGIN;

-- From 0065_quality_gate_failure_categories_bounded.sql.
CREATE OR REPLACE VIEW projection_delegation_quality_gate AS
WITH eligible AS (
    SELECT
        tenant_id,
        quality_gate_passed,
        quality_gate_detail,
        escalation_count,
        tokens_to_compliance,
        compliance_attempts,
        actual_score,
        required_bar,
        created_at,
        model_name,
        delegated_to
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    WHERE (operational_outcome, content_verdict) IS DISTINCT FROM
        ('terminal_construction_failed', 'undetermined')
), totals AS (
    SELECT
        tenant_id,
        COUNT(*) FILTER (WHERE quality_gate_passed IS NOT NULL)::int AS total_checks,
        COUNT(*) FILTER (WHERE quality_gate_passed IS TRUE)::int AS total_passed,
        COUNT(*) FILTER (WHERE quality_gate_passed IS FALSE)::int AS total_failed,
        COALESCE(SUM(escalation_count), 0)::int AS total_escalations,
        COALESCE(AVG(NULLIF(tokens_to_compliance, 0)), 0)::float AS avg_tokens_to_compliance,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY NULLIF(tokens_to_compliance, 0))
            AS median_tokens_to_compliance,
        COALESCE(AVG(NULLIF(compliance_attempts, 0)), 1)::float AS avg_compliance_attempts,
        COALESCE(AVG(actual_score), 0)::float AS avg_actual_score,
        COALESCE(AVG(required_bar), 0)::float AS avg_required_bar,
        MAX(created_at) AS latest_projection_updated_at
    FROM eligible
    GROUP BY tenant_id
),
failure_families AS (
    SELECT
        tenant_id,
        LEFT(quality_gate_detail, 120) AS category,
        COUNT(*)::int AS failed_count,
        ROW_NUMBER() OVER (
            PARTITION BY tenant_id
            ORDER BY COUNT(*) DESC, LEFT(quality_gate_detail, 120)
        ) AS family_rank
    FROM eligible
    WHERE quality_gate_detail IS NOT NULL AND NOT quality_gate_passed
    GROUP BY tenant_id, LEFT(quality_gate_detail, 120)
),
failure_categories AS (
    SELECT
        bounded.tenant_id,
        COALESCE(jsonb_agg(jsonb_build_object(
            'category', bounded.category,
            'count', bounded.failed_count,
            'pct_of_failures', CASE WHEN totals.total_failed > 0
                THEN bounded.failed_count::float / totals.total_failed ELSE 0 END
        ) ORDER BY bounded.family_rank), '[]'::jsonb) AS rows
    FROM (
        SELECT tenant_id, category, failed_count, family_rank
        FROM failure_families
        WHERE family_rank <= 50
        UNION ALL
        SELECT tenant_id, 'other failure categories', SUM(failed_count)::int, 51
        FROM failure_families
        WHERE family_rank > 50
        GROUP BY tenant_id
    ) bounded
    JOIN totals USING (tenant_id)
    GROUP BY bounded.tenant_id
),
tokens_by_model AS (
    SELECT
        tenant_id,
        COALESCE(jsonb_agg(jsonb_build_object(
            'model_name', model_name,
            'avg_tokens', avg_tokens,
            'avg_attempts', avg_attempts,
            'sample_count', sample_count
        ) ORDER BY avg_tokens DESC), '[]'::jsonb) AS rows
    FROM (
        SELECT
            tenant_id,
            COALESCE(NULLIF(model_name, ''), delegated_to) AS model_name,
            COALESCE(AVG(NULLIF(tokens_to_compliance, 0)), 0)::float AS avg_tokens,
            COALESCE(AVG(NULLIF(compliance_attempts, 0)), 1)::float AS avg_attempts,
            COUNT(*)::int AS sample_count
        FROM eligible
        GROUP BY tenant_id, COALESCE(NULLIF(model_name, ''), delegated_to)
    ) by_model
    GROUP BY tenant_id
)
SELECT
    totals.tenant_id,
    CASE WHEN totals.total_checks > 0
        THEN totals.total_passed::float / totals.total_checks ELSE 0 END AS overall_pass_rate,
    totals.total_passed,
    totals.total_failed,
    totals.total_checks,
    totals.total_escalations AS escalation_count,
    CASE WHEN totals.total_checks > 0
        THEN totals.total_escalations::float / totals.total_checks ELSE 0 END AS escalation_rate,
    jsonb_build_array(jsonb_build_object(
        'check_type', 'score_vs_required_bar',
        'passed', totals.total_passed,
        'failed', totals.total_failed,
        'total', totals.total_checks,
        'pass_rate', CASE WHEN totals.total_checks > 0
            THEN totals.total_passed::float / totals.total_checks ELSE 0 END
    )) AS by_check_type,
    COALESCE(failure_categories.rows, '[]'::jsonb) AS failure_categories,
    totals.avg_tokens_to_compliance,
    totals.median_tokens_to_compliance,
    totals.avg_compliance_attempts,
    COALESCE(tokens_by_model.rows, '[]'::jsonb) AS tokens_to_compliance_by_model,
    COALESCE(totals.latest_projection_updated_at, NOW()) AS captured_at,
    TRUE AS provisioned,
    totals.latest_projection_updated_at,
    totals.avg_actual_score,
    totals.avg_required_bar
FROM totals
LEFT JOIN failure_categories USING (tenant_id)
LEFT JOIN tokens_by_model USING (tenant_id);

-- CREATE OR REPLACE VIEW replaces a view's reloptions with the ones the
-- statement names; keep the invoker rights 0040 set, as 0045 does.
ALTER VIEW projection_delegation_quality_gate SET (security_invoker = true);

-- From 0060_model_routing_tier_models.sql.
CREATE OR REPLACE VIEW projection_delegation_model_routing AS
WITH grouped AS (
    SELECT
        tenant_id,
        delegated_to AS model_alias,
        COALESCE(NULLIF(model_name, ''), delegated_to) AS model_name,
        task_type,
        COUNT(*)::int AS event_count,
        COALESCE(SUM(CASE WHEN quality_gate_passed
            AND (operational_outcome, content_verdict) IS DISTINCT FROM
                ('terminal_construction_failed', 'undetermined')
            THEN 1 ELSE 0 END), 0)::int AS quality_passed,
        COUNT(*) FILTER (WHERE quality_gate_passed IS NOT NULL
            AND (operational_outcome, content_verdict) IS DISTINCT FROM
                ('terminal_construction_failed', 'undetermined'))::int AS quality_checks,
        COALESCE(AVG(COALESCE(latency_ms, delegation_latency_ms)), 0)::float
            AS avg_latency_ms
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id, delegated_to,
             COALESCE(NULLIF(model_name, ''), delegated_to), task_type
),
totals AS (
    SELECT tenant_id,
           COUNT(*)::int AS total_delegations,
           MAX(created_at) AS latest_projection_updated_at
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id
),
model_totals AS (
    SELECT
        tenant_id,
        model_alias,
        SUM(event_count)::int AS total_count,
        SUM(quality_passed)::int AS quality_passed,
        SUM(quality_checks)::int AS quality_checks,
        CASE WHEN SUM(event_count) > 0
            THEN SUM(avg_latency_ms * event_count)::float / SUM(event_count)
            ELSE 0
        END AS avg_latency_ms,
        (array_agg(task_type ORDER BY event_count DESC))[1] AS top_task_type,
        to_jsonb(array_agg(task_type ORDER BY task_type)) AS task_types
    FROM grouped
    GROUP BY tenant_id, model_alias
),
by_model AS (
    SELECT
        model_totals.tenant_id,
        COALESCE(jsonb_agg(jsonb_build_object(
            'model_name', model_totals.model_alias,
            'total_count', model_totals.total_count,
            'pct_of_total', CASE WHEN totals.total_delegations > 0
                THEN model_totals.total_count::float / totals.total_delegations
                ELSE 0 END,
            'top_task_type', model_totals.top_task_type,
            'avg_latency_ms', model_totals.avg_latency_ms,
            'qg_pass_rate', CASE WHEN model_totals.quality_checks > 0
                THEN model_totals.quality_passed::float / model_totals.quality_checks
                ELSE 0 END,
            'task_types', model_totals.task_types
        ) ORDER BY model_totals.total_count DESC), '[]'::jsonb) AS rows
    FROM model_totals
    JOIN totals USING (tenant_id)
    GROUP BY model_totals.tenant_id
),
routing_rows AS (
    SELECT
        grouped.tenant_id,
        COALESCE(jsonb_agg(jsonb_build_object(
            'model_name', grouped.model_alias,
            'task_type', grouped.task_type,
            'count', grouped.event_count,
            'pct_of_model', CASE WHEN model_totals.total_count > 0
                THEN grouped.event_count::float / model_totals.total_count
                ELSE 0 END,
            'pct_of_total', CASE WHEN totals.total_delegations > 0
                THEN grouped.event_count::float / totals.total_delegations
                ELSE 0 END
        ) ORDER BY grouped.event_count DESC), '[]'::jsonb) AS rows
    FROM grouped
    JOIN model_totals USING (tenant_id, model_alias)
    JOIN totals USING (tenant_id)
    GROUP BY grouped.tenant_id
),
decision_traces AS (
    SELECT
        tenant_id,
        COALESCE(jsonb_agg(jsonb_build_object(
            'id', id,
            'correlation_id', correlation_id,
            'task_type', task_type,
            'model_name', COALESCE(NULLIF(model_name, ''), delegated_to),
            'delegated_to', delegated_to,
            'routing_rule', NULL,
            'routing_confidence', NULL,
            'routing_candidates', NULL,
            'latency_ms', COALESCE(latency_ms, delegation_latency_ms),
            'quality_gate_passed', quality_gate_passed,
            'created_at', EXTRACT(EPOCH FROM (created_at))
        ) ORDER BY created_at DESC), '[]'::jsonb) AS rows
    FROM (
        SELECT
            tenant_id,
            row_number() OVER (PARTITION BY tenant_id ORDER BY created_at DESC)::int AS id,
            correlation_id,
            task_type,
            model_name,
            delegated_to,
            latency_ms,
            delegation_latency_ms,
            quality_gate_passed,
            created_at
        FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    ) ranked
    WHERE id <= 20
    GROUP BY tenant_id
),
tier_totals AS (
    SELECT
        tenant_id,
        COUNT(*)::int AS total_tasks,
        COALESCE(SUM(CASE WHEN cost_tier_name <> '' THEN 1 ELSE 0 END), 0)::int
            AS tier_routed_total,
        COALESCE(SUM(CASE WHEN cost_tier_name = '' THEN 1 ELSE 0 END), 0)::int
            AS not_tier_routed_count,
        COUNT(*) FILTER (WHERE cost_tier_name = 'local')::int AS local_call_count
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id
),
tier_rows AS (
    SELECT
        tenant_id,
        CASE WHEN cost_tier_name = '' THEN 'not_tier_routed' ELSE cost_tier_name END
            AS cost_tier_name,
        (cost_tier_name <> '') AS tier_routed,
        COUNT(*)::int AS count
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id, 2, 3
),
tier_model_rows AS (
    SELECT
        tenant_id,
        CASE WHEN cost_tier_name = '' THEN 'not_tier_routed' ELSE cost_tier_name END
            AS cost_tier_name,
        (cost_tier_name <> '') AS tier_routed,
        delegated_to AS model_alias,
        COUNT(*)::int AS count,
        SUM(cost_usd) AS cost_usd,
        COUNT(*) FILTER (WHERE cost_usd IS NULL)::int AS unmeasured_cost_count
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id, 2, 3, 4
),
by_tier AS (
    SELECT
        tier_totals.tenant_id,
        jsonb_build_object(
            'total_tasks', tier_totals.total_tasks,
            'tier_routed_total', tier_totals.tier_routed_total,
            'not_tier_routed_count', tier_totals.not_tier_routed_count,
            'local_call_count', tier_totals.local_call_count,
            'total_call_count', tier_totals.total_tasks,
            'local_call_share', tier_totals.local_call_count::float
                / NULLIF(tier_totals.total_tasks, 0),
            'tiers', COALESCE((
                SELECT jsonb_agg(jsonb_build_object(
                    'cost_tier_name', tier_rows.cost_tier_name,
                    'count', tier_rows.count,
                    'tier_routed', tier_rows.tier_routed,
                    'pct_of_tier_routed', CASE
                        WHEN tier_rows.tier_routed
                            AND tier_totals.tier_routed_total > 0
                            THEN tier_rows.count::float / tier_totals.tier_routed_total
                        ELSE 0
                    END,
                    'models', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'model_name', tier_model_rows.model_alias,
                            'count', tier_model_rows.count,
                            'pct_of_tier_routed', CASE
                                WHEN tier_model_rows.tier_routed
                                    AND tier_totals.tier_routed_total > 0
                                    THEN tier_model_rows.count::float
                                        / tier_totals.tier_routed_total
                                ELSE 0
                            END,
                            'cost_usd', tier_model_rows.cost_usd,
                            'unmeasured_cost_count', tier_model_rows.unmeasured_cost_count
                        ) ORDER BY tier_model_rows.count DESC, tier_model_rows.model_alias)
                        FROM tier_model_rows
                        WHERE tier_model_rows.tenant_id = tier_rows.tenant_id
                            AND tier_model_rows.cost_tier_name = tier_rows.cost_tier_name
                    ), '[]'::jsonb)
                ) ORDER BY tier_rows.tier_routed DESC, tier_rows.count DESC,
                           tier_rows.cost_tier_name)
                FROM tier_rows
                WHERE tier_rows.tenant_id = tier_totals.tenant_id
            ), '[]'::jsonb)
        ) AS summary
    FROM tier_totals
)
SELECT
    totals.tenant_id,
    totals.total_delegations,
    COALESCE(routing_rows.rows, '[]'::jsonb) AS rows,
    COALESCE(by_model.rows, '[]'::jsonb) AS by_model,
    COALESCE(decision_traces.rows, '[]'::jsonb) AS decision_traces,
    COALESCE(totals.latest_projection_updated_at, NOW()) AS captured_at,
    TRUE AS provisioned,
    totals.latest_projection_updated_at,
    by_tier.summary AS by_tier
FROM totals
LEFT JOIN routing_rows USING (tenant_id)
LEFT JOIN by_model USING (tenant_id)
LEFT JOIN decision_traces USING (tenant_id)
LEFT JOIN by_tier USING (tenant_id);

ALTER VIEW projection_delegation_model_routing SET (security_invoker = true);

-- From 0062_delegation_token_usage_unpriced_calls.sql.
CREATE OR REPLACE VIEW projection_delegation_token_usage AS
WITH model_usage AS (
    SELECT
        tenant_id,
        COALESCE(NULLIF(delegated_to, ''), NULLIF(model_name, ''), 'delegated-runtime')
            AS model_id,
        COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'delegated-runtime')
            AS model_name,
        COALESCE(SUM(tokens_input), 0)::int AS prompt_tokens,
        COALESCE(SUM(tokens_output), 0)::int AS completion_tokens,
        COALESCE(SUM(tokens_input + tokens_output), 0)::int AS total_tokens,
        SUM(cost_usd)::float AS estimated_cost_usd,
        COUNT(*) FILTER (WHERE cost_usd IS NULL)::int AS unpriced_call_count,
        CASE
            WHEN COALESCE(SUM(tokens_input + tokens_output), 0) > 0 THEN 'measured'
            WHEN COALESCE(SUM(cost_usd), 0) > 0 THEN 'estimated'
            ELSE 'unknown'
        END AS usage_source,
        CASE
            WHEN COALESCE(SUM(tokens_input + tokens_output), 0) > 0 THEN 'measured'
            WHEN COALESCE(SUM(cost_usd), 0) > 0 THEN 'estimated'
            ELSE 'unknown'
        END AS token_provenance
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id,
             COALESCE(NULLIF(delegated_to, ''), NULLIF(model_name, ''), 'delegated-runtime'),
             COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'delegated-runtime')
),
totals AS (
    SELECT
        tenant_id,
        COALESCE(SUM(tokens_input), 0)::int AS total_prompt_tokens,
        COALESCE(SUM(tokens_output), 0)::int AS total_completion_tokens,
        COALESCE(SUM(tokens_input + tokens_output), 0)::int AS total_tokens,
        SUM(cost_usd)::float AS total_estimated_cost_usd,
        COUNT(*) FILTER (WHERE cost_usd IS NULL)::int AS unpriced_call_count,
        MAX(created_at) AS latest_projection_updated_at
    FROM (SELECT * FROM delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id
),
by_model AS (
    SELECT
        tenant_id,
        COALESCE(
            jsonb_agg((to_jsonb(model_usage) - 'tenant_id') ORDER BY total_tokens DESC),
            '[]'::jsonb
        ) AS rows
    FROM model_usage
    GROUP BY tenant_id
),
provenance AS (
    SELECT
        tenant_id,
        jsonb_build_object(
            'measured', COALESCE(SUM(CASE WHEN token_provenance = 'measured' THEN 1 ELSE 0 END), 0),
            'estimated', COALESCE(SUM(CASE WHEN token_provenance = 'estimated' THEN 1 ELSE 0 END), 0),
            'unknown', COALESCE(SUM(CASE WHEN token_provenance = 'unknown' THEN 1 ELSE 0 END), 0)
        ) AS summary
    FROM model_usage
    GROUP BY tenant_id
)
SELECT
    totals.tenant_id,
    totals.total_prompt_tokens,
    totals.total_completion_tokens,
    totals.total_tokens,
    totals.total_estimated_cost_usd,
    totals.unpriced_call_count,
    provenance.summary AS provenance_summary,
    COALESCE(by_model.rows, '[]'::jsonb) AS by_model,
    COALESCE(totals.latest_projection_updated_at, NOW()) AS captured_at,
    TRUE AS provisioned,
    totals.latest_projection_updated_at
FROM totals
LEFT JOIN provenance USING (tenant_id)
LEFT JOIN by_model USING (tenant_id);

-- The DROP above discards the view's options as well as its grants. 0040 set
-- security_invoker so the tenant policy on delegation_events applies to the
-- reader, not to the view's owner; restate it, or a superuser-owned copy reads
-- every tenant's rows.
ALTER VIEW projection_delegation_token_usage SET (security_invoker = true);

GRANT SELECT ON projection_delegation_token_usage TO app_dashboard;
GRANT SELECT ON projection_delegation_token_usage TO tenant_projection_writer;

-- From 0067_delegation_daily_view.sql.
CREATE OR REPLACE VIEW public.projection_delegation_daily AS
WITH per_day AS (
    SELECT
        tenant_id,
        (COALESCE(written_at, created_at) AT TIME ZONE 'UTC')::date AS day,
        COUNT(*)::int AS runs,
        COUNT(*) FILTER (WHERE COALESCE(terminal_ok, true)
            AND quality_gate_passed IS TRUE)::int AS passed,
        COUNT(*) FILTER (WHERE terminal_ok IS FALSE
            OR quality_gate_passed IS FALSE)::int AS failed,
        COUNT(*) FILTER (WHERE COALESCE(terminal_ok, true)
            AND quality_gate_passed IS NULL)::int AS unrecorded,
        SUM(tokens_input)::bigint AS tokens_input,
        SUM(tokens_output)::bigint AS tokens_output,
        COUNT(*) FILTER (WHERE tokens_input IS NULL)::int AS tokens_input_unmeasured,
        COUNT(*) FILTER (WHERE tokens_output IS NULL)::int AS tokens_output_unmeasured,
        MAX(COALESCE(written_at, created_at)) AS latest_written_at
    FROM (SELECT * FROM public.delegation_events WHERE data_source IS DISTINCT FROM 'experiment') AS delegation_events
    GROUP BY tenant_id, (COALESCE(written_at, created_at) AT TIME ZONE 'UTC')::date
)
SELECT
    tenant_id,
    jsonb_agg(
        jsonb_build_object(
            'day', to_char(day, 'YYYY-MM-DD'),
            'runs', runs,
            'passed', passed,
            'failed', failed,
            'unrecorded', unrecorded,
            'tokensIn', tokens_input,
            'tokensOut', tokens_output,
            'tokensInUnmeasured', tokens_input_unmeasured,
            'tokensOutUnmeasured', tokens_output_unmeasured
        )
        ORDER BY day
    ) AS days,
    SUM(runs)::int AS total_runs,
    MAX(latest_written_at) AS latest_projection_updated_at
FROM per_day
GROUP BY tenant_id;

-- security_invoker so the tenant policy on delegation_events applies to the
-- reader of this view, as 0040 set for the other aggregate views.
ALTER VIEW public.projection_delegation_daily SET (security_invoker = true);

GRANT SELECT ON public.projection_delegation_daily TO app_dashboard;
GRANT SELECT ON public.projection_delegation_daily TO tenant_projection_writer;

COMMIT;
