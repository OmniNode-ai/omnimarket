# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local ``automation_alarm_episodes`` table's DDL, run by the sqlite store adapter."""

from __future__ import annotations

AUTOMATION_ALARM_EPISODES_DDL = """
CREATE TABLE IF NOT EXISTS automation_alarm_episodes (
    episode_id TEXT NOT NULL,
    process_id TEXT,
    host TEXT,
    verdict TEXT,
    state TEXT,
    reason TEXT,
    severity TEXT,
    opened_at TEXT,
    delivery_due_at TEXT,
    evidence_ref TEXT,
    action TEXT,
    cleared_at TEXT,
    last_attempt_at TEXT,
    last_attempt_route TEXT,
    last_attempt_delivered INTEGER,
    last_attempt_failure TEXT,
    delivered_at TEXT,
    delivery_route TEXT,
    delivery_ref TEXT,
    recorded_at TEXT,
    ledger_line TEXT,
    recorded_by TEXT,
    last_recorded_at TEXT,
    last_ledger_line TEXT,
    projected_at TEXT NOT NULL,
    PRIMARY KEY (episode_id)
)
"""
