# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared plugins are judged by their own folder's content, not by version or repository ancestry (OMN-20266)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import get_type_hints

import pytest
import yaml
from pydantic import ValidationError

PACKAGE = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_host_drift_plugin_folder_compute"
)
PACK = "pack@market"
FOLDER = "plugins/pack"
INSTALLED, TIP = "a" * 40, "b" * 40


def judge(*plugins: dict[str, object]):
    contract = yaml.safe_load((PACKAGE / "contract.yaml").read_text())
    binding = contract["handler"]
    module = importlib.import_module(binding["module"])
    model_module, _, model_name = binding["input_model"].rpartition(".")
    model = getattr(importlib.import_module(model_module), model_name)
    request = model.model_validate({"merged_tip": TIP, "plugins": list(plugins)})
    return getattr(module, binding["class"])().handle(request)


def plugin(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": PACK,
        "plugin_folder": FOLDER,
        "has_integrity_script": False,
        "required": True,
        "installed_revision": INSTALLED,
        "changed_paths": [],
    }
    base.update(over)
    return base


def kinds(result) -> list[tuple[str, str]]:
    return [(f.name, f.kind.value) for f in result.findings]


def test_folder_difference_is_one_plugin_behind_finding() -> None:
    changed = [f"{FOLDER}/data/a.yaml", f"{FOLDER}/data/b.yaml"]
    result = judge(plugin(changed_paths=changed))
    assert kinds(result) == [(PACK, "plugin-behind")]
    assert result.findings[0].changed_paths == tuple(changed)
    assert INSTALLED[:12] in result.findings[0].detail
    assert TIP[:12] in result.findings[0].detail


def test_changes_outside_the_folder_are_not_drift() -> None:
    """A newer repository tip alone is not drift; a sibling folder sharing the prefix is not this plugin's."""
    result = judge(
        plugin(changed_paths=["README.md", "plugins/sibling/x.py", f"{FOLDER}-extra/y"])
    )
    assert result.findings == ()
    assert result.judged == (PACK,)


def test_required_plugin_with_no_install_is_missing() -> None:
    result = judge(plugin(installed_revision=None, changed_paths=None))
    assert kinds(result) == [(PACK, "plugin-missing")]


def test_plugin_not_required_and_not_installed_has_no_finding() -> None:
    result = judge(plugin(required=False, installed_revision=None, changed_paths=None))
    assert result.findings == ()


def test_installed_plugin_that_is_not_required_is_still_compared() -> None:
    result = judge(plugin(required=False, changed_paths=[f"{FOLDER}/a"]))
    assert kinds(result) == [(PACK, "plugin-behind")]


def test_unread_difference_is_not_read_as_current() -> None:
    result = judge(plugin(changed_paths=None))
    assert kinds(result) == [(PACK, "plugin-unread")]


def test_plugin_with_an_integrity_script_is_left_to_it() -> None:
    result = judge(
        plugin(has_integrity_script=True, changed_paths=[f"{FOLDER}/a"]),
        plugin(name="other@m", plugin_folder="plugins/other"),
    )
    assert result.findings == ()
    assert result.skipped == (PACK,)
    assert result.judged == ("other@m",)


@pytest.mark.parametrize("folder", ["", ".", "/"])
def test_the_repository_root_is_refused_as_a_plugin_folder(folder: str) -> None:
    with pytest.raises(ValidationError):
        judge(plugin(plugin_folder=folder))


def test_contract_bindings() -> None:
    contract = yaml.safe_load((PACKAGE / "contract.yaml").read_text())
    assert contract["node_type"] == "compute"
    assert contract["descriptor"]["purity"] == "pure"
    command = "onex.cmd.omnimarket.host-drift-plugin-folder-judge-requested.v1"
    terminal = "onex.evt.omnimarket.host-drift-plugin-folder-judged.v1"
    assert command in contract["event_bus"]["subscribe_topics"]
    assert contract["runtime_dispatch"]["command_topic"] == command
    assert contract["terminal_event"] == terminal
    assert terminal in contract["event_bus"]["publish_topics"]
    binding = contract["handler"]
    handler = getattr(importlib.import_module(binding["module"]), binding["class"])
    hints = get_type_hints(handler.handle)
    for key, hint in (("input_model", "request"), ("output_model", "return")):
        module, _, name = binding[key].rpartition(".")
        assert hints[hint] is getattr(importlib.import_module(module), name)
