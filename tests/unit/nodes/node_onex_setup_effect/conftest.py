# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Share the model-step fixtures (fresh HOME, stub key server, subprocess recorder).

They are defined in the model-step test module; re-exporting them here lets the
other ``onex setup`` test modules in this folder request them by name.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from omnibase_core.models.event_bus.model_run_node_hosted import ModelRunNodeHosted

from tests.shipped_stack_guard import ShippedStackGuard
from tests.unit.nodes.node_onex_setup_effect.test_onex_setup_model_step import (
    home,
    recorder,
    server,
)
from tests.unit.nodes.node_onex_setup_effect.tui_parts import (
    monkeypatch,
    tasks_begin_at_once,
)

__all__ = ["home", "monkeypatch", "recorder", "server", "tasks_begin_at_once"]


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
def _no_cloud_offer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key that passed its test is offered for the cloud when the person is signed in
    (OMN-27629 AC16): a test must not depend on the sign-in of the machine it runs on.
    test_key_in_cloud_too_omn27629.py puts the offer back."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    async def none(*_args: object) -> tuple[()]:
        return ()

    monkeypatch.setattr(cli_tui.OnexTui, "_offer_in_cloud", none)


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
    from omnimarket.nodes.node_onex_setup_effect import tui_restart

    monkeypatch.setattr(tui_restart.RestartStore, "_folder", tmp_path / "onex")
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


@pytest.fixture(autouse=True)
def shipped_stack_guard(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ShippedStackGuard]:
    """No test here starts or changes the shipped stack on the machine that runs it
    (OMN-26620). A test that asks is refused and fails: it must fake compose
    (``cli_stack.run_compose``). Another PATH does not take the guard away."""
    guard = ShippedStackGuard(tmp_path_factory.mktemp("stack-guard"))
    guard.write()
    monkeypatch.setenv("PATH", guard.before(os.environ["PATH"]))
    monkeypatch.setattr(
        subprocess.Popen,
        "__init__",
        guard.before_the_real_ones(subprocess.Popen.__init__),
    )
    yield guard
    refused = guard.take_refusals()
    assert not refused, (
        "this test asked docker to start or change the shipped onex-self-hosted stack; "
        f"fake cli_stack.run_compose in it: {refused}"
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Mark every test of a module that drives a Textual pilot as ``tui_pilot``.

    A pilot test waits on the app's own timers, and a few of them hold a wall-clock
    limit (the timing tests read one second); under ``--cov=src`` on the shared CI
    shards they lose it. CI deselects the marker from the coverage shards and runs it
    in its own uncovered job, so a module is marked by what it does (it calls
    ``run_test``) and a new pilot module needs no list to join.
    """
    del config
    folder = Path(__file__).parent
    pilot_modules: dict[Path, bool] = {}
    for item in items:
        path = Path(str(item.path))
        if folder not in path.parents:
            continue
        if path not in pilot_modules:
            pilot_modules[path] = "run_test" in path.read_text(encoding="utf-8")
        if pilot_modules[path]:
            item.add_marker(pytest.mark.tui_pilot)
