# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the published scripts with the project's offline DOM harnesses in ordinary CI."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_factory_floor_publish_effect.tests.test_simple_page_machines import (
    SIMPLE,
    _run,
)
from tests.nodes.node_factory_floor_publish_effect.test_factory_floor_publish import (
    SHELL_FILES,
    SHELL_STATUS,
    _run_floor,
    _run_shell,
    _shell_out,
)

pytestmark = pytest.mark.unit


def test_a_refusal_is_visible_even_when_the_last_steps_were_green() -> None:
    status = {
        **SHELL_STATUS,
        "steps": [{"name": "factory_floor", "status": "ok"}],
        "refused": {
            "since": "2026-11-06T18:39:00Z",
            "step": "factory_floor",
            "detail": "<img src=x>",
        },
    }
    files = {
        **SHELL_FILES,
        "publish-status.json": status,
        "floor-simple.json": SIMPLE,
        "cost-throughput.json": {"engines": [{}]},
    }
    simple = _run(files)
    for section in ("app", "machines"):
        assert "factory_floor" in simple[section]
        assert "&lt;img src=x&gt;" in simple[section]
    assert "Cost and throughput: not read" in simple["app"]
    detail = _shell_out(_run_shell(files))
    assert "factory_floor" in detail["banner"]
    assert "Stopped" in detail["word-floor"]
    floor = _run_floor(files)
    assert "factory_floor" in floor["banner"]
    assert "Last successful publish" in floor["sourceList"]


def test_the_optional_cost_panel_can_recover_and_still_show_unreadable_figures() -> (
    None
):
    figure = {"value": None, "reason": "No measured run", "label": "Cost"}
    panel = {
        "schema_id": "omnimarket.floor_cost_throughput.v1",
        "merges_per_hour": figure,
        "seen_running_per_hour": figure,
        "cost_per_change_seen_running": figure,
        "engines": [],
        "trend": {"status": "read", "days": []},
        "projection": {"as_of": "2999-01-01T00:00:00+00:00", "max_age_s": 1800},
    }
    app = _run(
        {
            "publish-status.json": SHELL_STATUS,
            "floor-simple.json": SIMPLE,
            "cost-throughput.json": panel,
        }
    )["app"]
    assert "Publisher status unavailable" not in app
    assert "No measured run" in app
    assert 'id="cost-table"' in app


def test_invalid_machine_frame_does_not_stop_the_primary_read() -> None:
    malformed = {"generated_at": SIMPLE["generated_at"], "floor": {"host_status": [{}]}}
    page = _run({"floor-simple.json": SIMPLE, "factory-floor.json": malformed})
    assert "The rebuild" in page["app"]
    assert "Publisher status unavailable" in page["app"]
    assert "Cost and throughput: not read" in page["app"]
    assert "machine record is malformed" in page["machines"]


def test_unavailable_deployment_evidence_is_explained_in_sources() -> None:
    for read in (True, False):
        floor = _run_floor(
            {
                "factory-floor.json": {
                    **SHELL_FILES["factory-floor.json"],
                    "generated_at": SHELL_STATUS["published_at"],
                    "sources": {
                        "running_evidence_read": read,
                        "merged_running_cause": "<img src=x>",
                    },
                },
                "publish-status.json": SHELL_STATUS,
            }
        )
        table = floor["sourceList"]
        assert "Deployment evidence" in table
        assert ("&lt;img src=x&gt;" in table) is (not read)
        assert "<img src=x>" not in table


@pytest.mark.parametrize(
    "field", [{"steps": [None]}, {"lines_declared": {"state": "read"}}]
)
def test_bad_publisher_metadata_does_not_hide_a_valid_record(
    field: dict[str, object],
) -> None:
    files = {**SHELL_FILES, "publish-status.json": {**SHELL_STATUS, **field}}
    floor = _run_floor(files)
    detail = _shell_out(_run_shell(files))
    assert "record could not be read" not in floor["banner"]
    assert "record could not be read" not in detail["banner"]
    assert "Stopped" in detail["word-floor"]
    assert "unread" in floor["sourceList"]
    assert "Stopped" in floor["lines"]
