# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three recorded examples give the next step the preview gave (OMN-26706)."""

import pytest

from .support import load, project

pytestmark = pytest.mark.unit


def test_rsd_delivery_three_examples_repair() -> None:
    result = project(load("repair"))
    assert result.state == "repair_needed"
    assert result.next_action
    assert result.next_action.owner == "Claude"
    assert result.next_action.command == "repair_current_failure"
    step = result.work_decision
    assert step
    assert step.mode == "primary"
    assert step.key == result.action_key


def test_rsd_delivery_three_examples_wait() -> None:
    result = project(load("wait"))
    assert result.state == "awaiting_adoption"
    assert result.next_action
    assert result.next_action.owner == "rollout"
    assert result.next_action.command == "confirm_adoption"
    step = result.work_decision
    assert step
    assert step.mode == "independent"
    assert step.ticket == "DEMO-2"
    assert step.resume_on == "The target worker reports its loaded revision."
    assert result.ticket == "EX-1"


def test_rsd_delivery_three_examples_verified() -> None:
    result = project(load("verified"))
    assert result.state == "verified"
    assert result.terminal
    assert result.next_action is None
    assert result.action_key is None
    assert result.job_id == "synthetic-job-1"
    assert not result.dispatched


def test_rsd_delivery_three_examples_keep_the_recorded_key() -> None:
    """The preview's saved output holds for a caller that claims the whole history.

    The recording itself starts at one revision and claims none, so the claim and
    its source are added here.
    """
    data = load("recorded-request")
    data["delivery"]["repair_history"] = "from_start"
    data["delivery"]["history_source"] = "test claim: these events are the history"
    result = project(data)
    assert result.model_dump(mode="json") == load("recorded-result")


def test_rsd_delivery_three_examples_recorded_request_as_it_is() -> None:
    result = project(load("recorded-request"))
    assert result.repairs is None
    assert result.next_action
    assert result.next_action.command == "diagnose_cause"
