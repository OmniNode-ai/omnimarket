# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""repo_variables of node_github_repo_write_effect is a declared setting: a new repository variable is a store set, and the refuse markers stay in force."""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

WRITE = "node_github_repo_write_effect"
VALID: dict[str, JsonValue] = {
    "entries": [
        {
            "repository": "example/owner-repo",
            "name": "RELEASE_CHECK_ROLE_ARN",
            "source": "example/vars/RELEASE_CHECK_ROLE_ARN.txt",
        }
    ],
    "refuse_name_markers": ["SECRET", "TOKEN", "PASSWORD"],
    "refuse_value_markers": ["BEGIN PRIVATE KEY", "ghp_"],
}


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": WRITE, "key": "repo_variables", "value": value, "actor": ACTOR}
    )


def with_entry(name: str) -> dict[str, JsonValue]:
    value = copy.deepcopy(VALID)
    entries = value["entries"]
    assert isinstance(entries, list)
    entries.append(
        {
            "repository": "example/owner-repo",
            "name": name,
            "source": f"example/vars/{name}.txt",
        }
    )
    return value


def test_the_contract_declares_repo_variables_as_a_settable_key() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert (WRITE, "repo_variables") in rows


async def test_a_new_entry_is_accepted_and_lands_in_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(with_entry("NEW_ENTRY_VAR")))
    ((_, raw),) = bus.on(result.loaded_topic)
    names = [
        e["name"] for e in json.loads(raw)["document"]["repo_variables"]["entries"]
    ]
    assert names == ["RELEASE_CHECK_ROLE_ARN", "NEW_ENTRY_VAR"]


async def test_a_name_with_a_refuse_name_marker_is_refused_with_nothing_written() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(with_entry("MY_SECRET_VAR")))
    assert bus.published == []


async def test_a_marker_in_a_name_is_refused_whatever_the_case() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(with_entry("my_token_var")))
    assert bus.published == []


async def test_a_value_carrying_a_refuse_value_marker_is_refused() -> None:
    handler, bus, _ = build(live={})
    value = copy.deepcopy(VALID)
    entries = value["entries"]
    assert isinstance(entries, list)
    entries.append(
        {
            "repository": "example/owner-repo",
            "name": "OTHER_VAR",
            "source": "example/vars/ghp_abc123.txt",
        }
    )
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []


async def test_the_refuse_markers_cannot_be_emptied() -> None:
    handler, bus, _ = build(live={})
    value = copy.deepcopy(VALID)
    value["refuse_name_markers"] = []
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []


async def test_an_undeclared_key_of_the_write_node_is_still_refused() -> None:
    handler, bus, _ = build(live={})
    bad = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": WRITE, "key": "org_secret_sets", "value": {}, "actor": ACTOR}
    )
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(bad)
    assert bus.published == []
