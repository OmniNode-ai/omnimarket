# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Share the model-step fixtures (fresh HOME, stub key server, subprocess recorder).

They are defined in the model-step test module; re-exporting them here lets the
other ``onex setup`` test modules in this folder request them by name.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

import pytest
from omnibase_core.models.event_bus.model_run_node_hosted import ModelRunNodeHosted

from tests.unit.nodes.node_onex_setup_effect.test_onex_setup_model_step import (
    home,
    recorder,
    server,
)

__all__ = ["home", "pilot_test_files", "recorder", "server", "uses_pilot"]

_HERE = Path(__file__).resolve().parent
_PACKAGE = "tests.unit.nodes.node_onex_setup_effect"
_PILOT_NAMES = frozenset({"run_test", "Pilot"})


def uses_pilot(path: Path, _seen: frozenset[Path] = frozenset()) -> bool:
    """True when the module drives a Textual Pilot, itself or through a helper here.

    It reads the syntax tree, so prose that names ``run_test`` does not count; a
    helper module of this folder that drives the Pilot marks every test that
    imports it.
    """
    path = path.resolve()
    if path in _seen:
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _PILOT_NAMES:
            return True
        if isinstance(node, ast.Attribute) and node.attr in _PILOT_NAMES:
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            _PACKAGE + "."
        ):
            helper = _HERE / (node.module or "").rsplit(".", 1)[-1]
            helper = helper.with_suffix(".py")
            if (
                helper.parent == _HERE
                and helper.exists()
                and helper != path
                and uses_pilot(helper, _seen | {path})
            ):
                return True
    return False


@cache
def pilot_test_files() -> tuple[Path, ...]:
    """Every ``test_*.py`` file in this folder that drives a Pilot."""
    return tuple(path for path in sorted(_HERE.glob("test_*.py")) if uses_pilot(path))


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Mark every test of a Pilot-driving file ``tui_pilot``.

    Those tests wait on the wall clock, so the Tests shards deselect them and the
    ``TUI Pilot Tests`` job runs them with few workers.
    """
    del config
    pilot_files = {path.resolve() for path in pilot_test_files()}
    for item in items:
        if Path(str(item.fspath)).resolve() in pilot_files:
            item.add_marker(pytest.mark.tui_pilot)


def _delivery_not_required(node_id: str, state_root: Path) -> None:
    """Stand in for core's delivery check: these tests read the walk's output, not the bus."""
    del node_id, state_root


@pytest.fixture(autouse=True)
def _no_saved_key_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The add-models screen reads a set-up provider's saved key; a test must
    never read the key store of the machine it runs on, so none is saved."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "_stored_key", lambda _provider: None)


@pytest.fixture(autouse=True)
def _hosted_run_without_a_hosted_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the walk's tests end without a hosted bus to carry the run's recorded events.

    ``ModelRunNodeHosted.run`` refuses a finished run whose recorded events no forwarder
    delivered. These tests drive the whole ``onex setup`` walk on a throwaway HOME and read
    its output; no hosted bus or forwarder overlay exists in the test environment, so only
    that delivery check is replaced and the run itself stays real.
    """
    monkeypatch.setattr(
        ModelRunNodeHosted, "require_delivered", staticmethod(_delivery_not_required)
    )


@pytest.fixture(autouse=True)
def _a_throwaway_task_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages show measured tasks (OMN-26620): a test must never read the
    store of the person running it. The path is fixed at import, so HOME alone
    does not move it."""
    from omnimarket.projection import sqlite_database

    monkeypatch.setattr(
        sqlite_database,
        "_DEFAULT_EVIDENCE_DB_PATH",
        tmp_path / "evidence" / "delegation.sqlite",
    )


@pytest.fixture(autouse=True)
def _tui_state_in_a_throwaway_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The TUI remembers its theme and launch count under the home folder; a test
    must neither read what an earlier run saved nor leave its own behind."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui.ThemeStore, "_path", tmp_path / "tui-theme")
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "tui-launches")
    monkeypatch.setattr(cli_tui.StatusStore, "_path", tmp_path / "tui-status.json")
    # OMN-26688: the agents switched on the Delegation tab.
    monkeypatch.setattr(
        cli_tui.AgentStore, "_path", tmp_path / "tui-agents.json", raising=False
    )


@pytest.fixture(autouse=True)
def _small_catalog_provider_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep general TUI tests fast; the routing contract tests the full shipped list."""
    from omnimarket.nodes.node_onex_setup_effect.models import (
        model_setup_provider_traits,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        ModelSetupPickerProvider,
    )

    listed = (
        ModelSetupPickerProvider(
            provider="deepseek", label="DeepSeek", hint="Create a DeepSeek key."
        ),
        ModelSetupPickerProvider(
            provider="fireworks-ai",
            label="Fireworks AI",
            hint="Create a Fireworks AI key.",
        ),
    )
    monkeypatch.setattr(model_setup_provider_traits, "_listed_picker", lambda: listed)


@pytest.fixture(autouse=True)
def _operator_surface_of_the_real_onex(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show the commands omnibase_core hides from its default view.

    From core dev-20261127051535 the real ``onex`` lists and resolves only its customer
    groups; ``setup`` is hidden unless the operator switch is on. These tests drive
    ``onex setup`` itself, so they turn the switch on, the way an operator does.
    """
    monkeypatch.setenv("ONEX_CLI_SHOW_ALL_COMMANDS", "1")


@pytest.fixture(autouse=True)
def _a_person_is_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dashboard needs a sign-in (OMN-25070), and before the first status read
    the app asks the stored one: these tests never read this machine's own. A test
    of the signed-out app says so through its status or its own patch."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: "person@example.test")
    # Tests run as the beta install, the one that asks for a sign-in.
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: True, raising=False)
