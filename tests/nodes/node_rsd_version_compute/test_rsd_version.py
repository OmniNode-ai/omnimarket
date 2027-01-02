# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The RSD version of a ticket (OMN-28202 AC1): its last digit, under the settings' digit rule and split switch."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.rsd_version import OVERLAY_ID, load_rsd_settings
from omnimarket.models.rsd_version.model_rsd_version import (
    ModelRsdDigitRule,
    ModelRsdVersionRequest,
)
from omnimarket.nodes.node_rsd_version_compute import HandlerRsdVersion

pytestmark = pytest.mark.unit

SPLIT_OFF = ("1.1",) * 10
SPLIT_ON = ("1.1", "2", "2", "1.1", "1.1", "2", "2", "2", "1.1", "1.1")


def _store(document: dict[str, object] | None = None) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    if document is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": OVERLAY_ID,
                    "document": document,
                    "loaded_at": "2026-12-23T00:00:00+00:00",
                }
            )
        )
    return store


def _versions(document: dict[str, object] | None = None) -> tuple[str, ...]:
    settings = load_rsd_settings({}, store=_store(document))
    return tuple(
        HandlerRsdVersion()
        .handle(ModelRsdVersionRequest(ticket=f"OMN-100{digit}", settings=settings))
        .version
        for digit in range(10)
    )


def test_the_contract_default_has_the_split_off() -> None:
    assert load_rsd_settings({}, store=_store()).split_enabled is False
    assert _versions() == SPLIT_OFF


def test_a_process_that_reads_no_record_deals_no_control_and_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert "control" not in _versions()
    assert "no stored record was read; no job is control" in caplog.text
    caplog.clear()
    _versions({"split_enabled": True})
    assert "no stored record was read; no job is control" not in caplog.text


def test_the_store_switches_the_split_on_and_off_again() -> None:
    assert _versions({"split_enabled": True}) == SPLIT_ON
    assert _versions({"split_enabled": False}) == SPLIT_OFF


def test_the_store_overrides_the_digit_rule_and_the_version_names() -> None:
    document = {
        "split_enabled": True,
        "digit_rule": {"control": [9], "v11": [0, 1, 2, 3], "v2": [4, 5, 6, 7, 8]},
        "version_names": {"control": "base", "v11": "one", "v2": "two"},
    }
    assert _versions(document) == ("one",) * 4 + ("two",) * 5 + ("base",)


@pytest.mark.parametrize(
    "rule",
    [
        {"control": [0, 5], "v11": [3, 4, 8], "v2": [1, 2, 6, 7]},
        {"control": [0, 5], "v11": [3, 4, 8, 9, 5], "v2": [1, 2, 6, 7]},
        {"control": [0, 0, 5], "v11": [3, 4, 8, 9], "v2": [1, 2, 6, 7]},
        {"control": [0, 5], "v11": [3, 4, 8, 9], "v2": [1, 2, 6, 7, 10]},
    ],
)
def test_a_digit_rule_that_does_not_place_each_digit_once_is_refused(
    rule: dict[str, list[int]],
) -> None:
    with pytest.raises(ValidationError):
        ModelRsdDigitRule.model_validate(rule)
    with pytest.raises(NodeOverlayError):
        load_rsd_settings({}, store=_store({"digit_rule": rule}))


def test_no_control_digit_rule_with_split_on_gives_only_v11_and_v2() -> None:
    document = {
        "split_enabled": True,
        "digit_rule": {"control": [], "v11": [0, 3, 4, 8, 9], "v2": [1, 2, 5, 6, 7]},
    }
    versions = _versions(document)
    assert versions == ("1.1", "2", "2", "1.1", "1.1", "2", "2", "2", "1.1", "1.1")
    assert "control" not in versions


def test_no_control_digit_rule_with_split_off_never_gives_control() -> None:
    document = {
        "split_enabled": False,
        "digit_rule": {"control": [], "v11": [0, 3, 4, 8, 9], "v2": [1, 2, 5, 6, 7]},
    }
    versions = _versions(document)
    assert versions == ("1.1",) * 10
    assert "control" not in versions


def test_no_control_digit_rule_is_declared_in_the_overlay_setting_contract() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).parents[3]
            / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    entries = [
        entry
        for entry in contract["settable_settings"]
        if entry.get("overlay_id") == "rsd_version"
    ]
    by_key = {entry["key"]: entry for entry in entries}
    assert set(by_key) == {"split_enabled", "v2_steps", "digit_rule"}
    digit_rule = by_key["digit_rule"]
    assert digit_rule["path"] == "digit_rule"
    assert digit_rule["loader_asserted"] is False
    assert digit_rule["first_document"] == {}
    assert digit_rule["document_model"] == by_key["split_enabled"]["document_model"]
    assert digit_rule["document_model"] == by_key["v2_steps"]["document_model"]
    assert digit_rule.get("whole_document") == by_key["split_enabled"].get(
        "whole_document"
    )
    assert digit_rule.get("whole_document") == by_key["v2_steps"].get("whole_document")


def test_the_version_two_launch_lines_carry_the_two_commands_for_a_code_job() -> None:
    settings = load_rsd_settings({}, store=_store({"split_enabled": True}))
    code = HandlerRsdVersion().handle(
        ModelRsdVersionRequest(ticket="OMN-1001", settings=settings)
    )
    read_only = HandlerRsdVersion().handle(
        ModelRsdVersionRequest(ticket="OMN-1001", settings=settings, code_job=False)
    )
    text = "\n".join(code.launch_lines)
    assert code.launch_lines[0] == "rsd-version: 2"
    assert "node_rsd_read_first_effect --ticket OMN-1001 " in text
    assert "node_rsd_handover_check_effect --ticket OMN-1001 " in text
    assert read_only.launch_lines == ("rsd-version: 2",)


def test_the_version_two_launch_lines_tell_a_job_to_act_on_a_disproved_falsifier() -> (
    None
):
    settings = load_rsd_settings({}, store=_store({"split_enabled": True}))
    text = "\n".join(
        HandlerRsdVersion()
        .handle(ModelRsdVersionRequest(ticket="OMN-1001", settings=settings))
        .launch_lines
    )
    assert (
        "disproves a falsifier, add the stronger failing test and do the work" in text
    )
