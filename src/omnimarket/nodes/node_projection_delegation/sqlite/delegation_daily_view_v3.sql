-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-23169: the revision after delegation_daily_view_v2.sql. One change: a synthetic run
-- (data_source 'experiment') is left out of the per-day runs and tokens.
CREATE VIEW projection_delegation_daily AS
WITH per_day AS (
    SELECT
        tenant_id,
        date(COALESCE(written_at, created_at)) AS day,
        COUNT(*) AS runs,
        SUM(CASE WHEN terminal_ok IS NOT 0 AND quality_gates_checked IS NOT 0 AND quality_gate_passed = 1
            THEN 1 ELSE 0 END) AS passed,
        SUM(CASE WHEN terminal_ok = 0
            OR (quality_gates_checked IS NOT 0 AND quality_gate_passed = 0)
            THEN 1 ELSE 0 END) AS failed,
        SUM(CASE WHEN terminal_ok IS NOT 0
            AND (quality_gates_checked = 0 OR quality_gate_passed IS NULL)
            THEN 1 ELSE 0 END) AS unrecorded,
        SUM(CASE WHEN NOT (COALESCE(tokens_input, 0) = 0 AND COALESCE(tokens_output, 0) = 0)
            THEN tokens_input END) AS tokens_input,
        SUM(CASE WHEN NOT (COALESCE(tokens_input, 0) = 0 AND COALESCE(tokens_output, 0) = 0)
            THEN tokens_output END) AS tokens_output,
        SUM(CASE WHEN tokens_input IS NULL
            OR (COALESCE(tokens_input, 0) = 0 AND COALESCE(tokens_output, 0) = 0)
            THEN 1 ELSE 0 END) AS tokens_input_unmeasured,
        SUM(CASE WHEN tokens_output IS NULL
            OR (COALESCE(tokens_input, 0) = 0 AND COALESCE(tokens_output, 0) = 0)
            THEN 1 ELSE 0 END) AS tokens_output_unmeasured,
        MAX(COALESCE(written_at, created_at)) AS latest_written_at
    FROM delegation_events
    WHERE data_source IS NOT 'experiment'
    GROUP BY tenant_id, date(COALESCE(written_at, created_at))
    ORDER BY tenant_id, day
)
SELECT
    tenant_id,
    json_group_array(json_object(
        'day', day,
        'runs', runs,
        'passed', passed,
        'failed', failed,
        'unrecorded', unrecorded,
        'tokensIn', tokens_input,
        'tokensOut', tokens_output,
        'tokensInUnmeasured', tokens_input_unmeasured,
        'tokensOutUnmeasured', tokens_output_unmeasured
    )) AS days,
    SUM(runs) AS total_runs,
    MAX(latest_written_at) AS latest_projection_updated_at
FROM per_day
GROUP BY tenant_id;
