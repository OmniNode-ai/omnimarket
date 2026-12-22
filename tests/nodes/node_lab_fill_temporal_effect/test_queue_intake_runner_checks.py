# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for intake_problems runner checks in queue_intake."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    controller_kept_out_reader,
    intake_problems,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def umbrella(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ONEX_UMBRELLA_TICKETS", "OMN-17427,OMN-19998,OMN-20655,OMN-22478"
    )


@pytest.mark.parametrize(
    "brief",
    [
        "see $OMNI_HOME/.claude_scratch/reports/a.md",
        ".claude_scratch/reports/b.md",
        "../.claude_scratch/reports/c.md",
        "~/x/.claude_scratch/reports/d.md",
        "scratch/.claude_scratch/reports/e.md",
        "reports in .claude_scratch/reports/f.md",
    ],
)
def test_relative_report_folder_brief_is_refused(umbrella: None, brief: str) -> None:
    result = intake_problems("OMN-9", "-", brief)
    assert result, "expected refusal for relative report-folder brief"
    assert any(
        entry.startswith("LAB-INPUT-MISSING") and "fix:" in entry for entry in result
    )


def test_umbrella_ticket_without_evidence_line_is_refused(umbrella: None) -> None:
    result = intake_problems("OMN-19998", "-", "fix the thing", model="sonnet")
    assert result, "expected refusal for umbrella ticket without evidence"
    assert any("umbrella ticket OMN-19998" in entry for entry in result)


def test_umbrella_evidence_without_lane_kind_rule_3_is_refused(umbrella: None) -> None:
    brief = "fix the thing\nUmbrella evidence: no child"
    result = intake_problems("OMN-17427", "-", brief, model="sonnet")
    assert result, "expected refusal for missing lane-kind rule 3"
    assert any("lane-kind rule 3" in entry for entry in result)
    assert any("Lane kind: open-ended" in entry for entry in result)


def test_umbrella_evidence_with_lane_kind_passes(umbrella: None) -> None:
    base = "fix the thing\nUmbrella evidence: no child\nkind: analysis"
    with_lane_kind = base + "\nLane kind: open-ended"
    assert intake_problems("OMN-17427", "-", with_lane_kind, model="sonnet") == ()

    with_escalation = base + "\nescalation_reason=complexity:B4"
    assert intake_problems("OMN-17427", "-", with_escalation, model="sonnet") == ()

    assert intake_problems("OMN-17427", "-", base, model="opus") == ()


def test_fill_uses_controller_admission_refuses_a_kept_out_pr_cell(
    umbrella: None,
) -> None:
    def kept_out(pr: str) -> str:
        if pr == "excluded_repo#2323":
            return "repository excluded_repo is excluded"
        return ""

    result = intake_problems("OMN-9", "excluded_repo#2323", "fix it", kept_out=kept_out)
    assert result, "expected refusal for kept-out pr"
    assert any("excluded_repo#2323" in entry for entry in result)
    assert any("repository excluded_repo is excluded" in entry for entry in result)
    assert any("fix:" in entry for entry in result)

    admitted = intake_problems(
        "OMN-9", "omnimarket#1", "fix it\nkind: analysis", kept_out=kept_out
    )
    assert admitted == ()

    called: list[str] = []

    def track_kept_out(pr: str) -> str:
        called.append(pr)
        return ""

    intake_problems("OMN-9", "-", "fix it\nkind: analysis", kept_out=track_kept_out)
    assert called == []


def test_fill_uses_controller_admission_reads_the_controllers_own_record(
    tmp_path: Path,
) -> None:
    """The reader answers from the admissions record the landing controller writes, newest row per pull request."""
    rows = [
        {"kind": "admission", "event": "admitted", "pr": "omnimarket#1", "ts": "t0"},
        {"kind": "admission", "event": "kept_out", "pr": "omnimarket#1", "ts": "t1"},
        {
            "kind": "admission",
            "event": "kept_out",
            "pr": "excluded_repo#2323",
            "ts": "t2",
        },
        {
            "kind": "admission",
            "event": "admitted",
            "pr": "excluded_repo#2323",
            "ts": "t3",
        },
    ]
    (tmp_path / "admissions.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    reader = controller_kept_out_reader({"LANDING_STATE_DIR": str(tmp_path)})
    assert "kept out at t1" in reader("omnimarket#1")
    assert reader("excluded_repo#2323") == ""
    assert reader("omnimarket#9") == ""
    missing = controller_kept_out_reader({"LANDING_STATE_DIR": str(tmp_path / "none")})
    assert missing("omnimarket#1") == ""
