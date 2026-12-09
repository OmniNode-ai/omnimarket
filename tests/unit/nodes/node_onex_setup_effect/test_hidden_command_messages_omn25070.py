# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recovery messages from onex-latest and delegation asset checks (OMN-25070).

The reference copy names some command groups that Core hides by default.
Check the exact recovery steps and flag any additional hidden commands.

  H1  /delegation and `onex delegation` no longer give the reference steps.
  H2  an onex whose package carries no Claude Code delegation files says
      "Reinstall onex" (reinstalling the same version changes nothing), and its
      status says to switch delegation on, which then fails.
  H3  /delegation reads "Ready to connect" for a delegation this onex cannot
      switch on.
  H4  a model error in /config loses its reference recovery step.
  H5  Docker and Dashboard hints diverge from onex-latest.
  H6  an install whose delegation files are named but really missing still
      says to reinstall (it is broken, not a version without delegation).
"""

from __future__ import annotations

import ast
import json
import re
from importlib import metadata
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_core.models.cli.model_cli_command_surface import internal_command_names

from omnimarket.nodes.node_onex_setup_effect import cli_dashboard, cli_delegation
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    plain_reason,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_setup_claude
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
    ModelSetupPlan,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.setup_legacy_hooks import (
    ClaudeSettingsError,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _selected_rows,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_delegation_hooks import (
    _text,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_delegation_state import (
    _open_tab,
    _settle,
)

pytestmark = pytest.mark.unit

_SRC = Path(handler_setup_claude.__file__).parents[4]
_ONEX_COMMAND = re.compile(r"\bonex ([a-z][a-z0-9-]*)")
_NOT_IN_THIS_VERSION = (
    "Claude Code delegation isn't available in this version of onex yet."
)


def _hidden(text: str | None) -> list[str]:
    """The hidden onex command groups ``text`` tells someone to run."""
    hidden = internal_command_names()
    return [m for m in _ONEX_COMMAND.findall(text or "") if m in hidden]


@pytest.fixture(autouse=True)
def _customer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A customer's shell: the operator switch is off."""
    monkeypatch.delenv("ONEX_CLI_SHOW_ALL_COMMANDS", raising=False)
    monkeypatch.delenv("ONEX_HOOKS_MASK", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


def test_the_instrument_sees_a_hidden_command() -> None:
    """Positive control: the check flags the old wording, and spares customer ones."""
    # core#2354 classified delegation and models as customer groups (OMN-26615), so the
    # hidden ones the instrument must flag are operator groups it still hides.
    assert _hidden("then run onex hooks on again.") == ["hooks"]
    assert _hidden("Look it up with: onex ledger query") == ["ledger"]
    assert _hidden("Run onex local init, or onex dashboard start.") == []
    assert _hidden("then run onex delegation on again.") == []
    assert _hidden("Add one with: onex models add openrouter") == []


# H1 -------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _runnable(monkeypatch: pytest.MonkeyPatch) -> None:
    # AC95 checks saved models before reaching these scripted Claude states.
    monkeypatch.setattr(cli_delegation, "_has_runnable_model", lambda: True)


class _Step:
    def __init__(self, observation: ModelSetupObservation) -> None:
        self._observation = observation

    def observe(
        self, plan: object, *, delegation: bool = False, read_only: bool = False
    ) -> ModelSetupObservation:
        return self._observation

    def apply(self, plan: object) -> ModelSetupObservation | None:
        raise RuntimeError("secret-bearing failure text")

    def skill_state(self, developer: bool, *, read_only: bool = False) -> str:
        return "disabled"

    def enable_customer_plugin(self) -> None:
        pass

    def undo_customer_install(self) -> None:
        pass

    def disable_customer_plugin(self) -> None:
        pass

    def developer_registered(self) -> bool:
        return False

    def customer_version_differs(self) -> bool:
        return False

    def outdated_delegation(self) -> bool:
        return False

    def remove_legacy_delegation(self) -> bool:
        return False


class _Switches:
    prompts = True

    def model_copy(self, update: dict[str, object]) -> _Switches:
        return self


def _delegation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    plugin: ModelSetupObservation,
    hooks: ModelSetupObservation,
    *,
    switch: bool = False,
) -> None:
    monkeypatch.setattr(
        cli_delegation,
        "HandlerSetupClaude",
        lambda name, _replace=False: _Step(
            plugin if name == "claude-plugin" else hooks
        ),
    )
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: switch)
    monkeypatch.setattr(cli_delegation, "read_switches", _Switches)
    monkeypatch.setattr(cli_delegation, "write_switches", lambda _switches: None)
    monkeypatch.setenv("HOME", str(tmp_path))


def _said(argv: list[str]) -> str:
    result = CliRunner().invoke(cli_delegation.delegation_group, argv)
    return result.output


@pytest.mark.parametrize("claude_code", ["not_installed", "signed_out"])
def test_h1_claude_code_not_ready_gives_the_reference_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claude_code: str
) -> None:
    plugin = ModelSetupObservation(
        step="claude-plugin",
        status="action_required",
        evidence={"claude_code": claude_code},
    )
    hooks = ModelSetupObservation(step="claude-hooks", status="unavailable")
    _delegation(monkeypatch, tmp_path, plugin, hooks)
    for argv in (["status"], ["on"], ["status", "--json"]):
        said = _said(argv)
        # AC95 names the sign-in or installation fix in plain words.
        assert (
            "Open Claude Code and sign in"
            if claude_code == "signed_out"
            else "Install Claude Code"
        ) in said


def test_h1_healthy_off_says_where_to_switch_it_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = ModelSetupObservation(step="claude-plugin", status="success")
    hooks = ModelSetupObservation(
        step="claude-hooks",
        status="action_required",
        fix=handler_setup_claude.HOOK_ASSETS_UNREADABLE_FIX,
    )
    _delegation(monkeypatch, tmp_path, plugin, hooks)
    document = json.loads(_said(["status", "--json"]).strip().splitlines()[-1])
    assert document["status"] == "off"
    assert document["fix"] == (
        "Run onex delegation on, or switch it on in onex under /delegation."
    )


def test_h1_a_failed_step_and_a_failed_switch_give_the_reference_steps(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = ModelSetupObservation(step="claude-plugin", status="success")
    hooks = ModelSetupObservation(step="claude-hooks", status="unavailable")
    _delegation(monkeypatch, tmp_path, plugin, hooks)
    monkeypatch.setattr(_Step, "skill_state", lambda *_, **__: "not_installed")
    _delegation(
        monkeypatch,
        tmp_path,
        plugin.model_copy(update={"status": "unavailable"}),
        hooks,
    )
    failed_step = _said(["on"])  # AC99 installs the missing customer plugin.
    # AC66 keeps private diagnostics hidden and names the settings to inspect.
    assert "Open Claude Code and review its plugins." in failed_step
    assert "secret-bearing" not in failed_step


def test_h1_a_refused_off_gives_the_reference_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = ModelSetupObservation(step="claude-plugin", status="success")
    hooks = ModelSetupObservation(step="claude-hooks", status="success")
    _delegation(monkeypatch, tmp_path, plugin, hooks, switch=True)
    monkeypatch.setattr(cli_delegation, "_switch", lambda _on: None)

    def refuse_migration(_step):
        raise ValueError("private diagnostic")

    monkeypatch.setattr(_Step, "remove_legacy_delegation", refuse_migration)
    said = _said(["off"])
    # AC102 reports only a plain remediation if the old install cannot be removed.
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert "Open Claude Code and review its plugins, then try again." in said
    assert "private diagnostic" not in said


def test_h1_settings_and_shell_mask_fixes_give_the_reference_step() -> None:
    problem = handler_setup_claude._settings_problem(
        "claude-hooks", ClaudeSettingsError("settings.json is not JSON")
    )
    assert (problem.fix or "").endswith("Fix that, then run onex delegation on again.")
    assert handler_setup_claude.SWITCH_OVERRIDE_FIX.endswith(
        "then run onex delegation on again."
    )


# H2, H6 ---------------------------------------------------------------------


def _no_delegation_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """The omninode-claude that onex 0.0.1.post1 installs: no customer_assets."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: [])


def test_h2_no_delegation_files_says_this_version_has_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_delegation_files(monkeypatch)
    plan = ModelSetupPlan(workspace=tmp_path, components=("claude-hooks",))
    claude = tmp_path / "claude"
    claude.mkdir()
    for name in ("claude-hooks", "claude-plugin"):
        step = handler_setup_claude.HandlerSetupClaude(name=name, claude_home=claude)
        seen = step.observe(plan) if name == "claude-hooks" else step.apply(plan)
        assert seen is not None
        assert seen.fix == _NOT_IN_THIS_VERSION, name
        assert "Reinstall" not in (seen.fix or "")


@pytest.mark.parametrize("switch", [False, True], ids=["switch-off", "switch-on"])
def test_h2_installed_plugin_status_does_not_need_legacy_assets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, switch: bool
) -> None:
    _no_delegation_files(monkeypatch)
    plugin = ModelSetupObservation(step="claude-plugin", status="success")
    real = handler_setup_claude.HandlerSetupClaude
    monkeypatch.setattr(
        cli_delegation,
        "HandlerSetupClaude",
        lambda name, _replace=False: (
            _Step(plugin) if name == "claude-plugin" else real(name="claude-hooks")
        ),
    )
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: switch)
    monkeypatch.setattr(cli_delegation, "read_switches", _Switches)
    monkeypatch.setenv("HOME", str(tmp_path))
    document = json.loads(_said(["status", "--json"]).strip().splitlines()[-1])
    # AC100 reads the installed plugin even without the legacy installer.
    assert document["status"] == "off"
    assert _said(["status"]) == "onex plugin  off\n"


def test_h6_named_but_missing_files_still_say_reinstall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gone = tmp_path / "scripts" / "install.py"
    monkeypatch.setattr(
        handler_setup_claude.HandlerSetupClaude,
        "_customer_assets",
        staticmethod(lambda: {"installer": str(gone)}),
    )
    claude = tmp_path / "claude"
    claude.mkdir()
    seen = handler_setup_claude.HandlerSetupClaude(
        name="claude-hooks", claude_home=claude
    ).observe(ModelSetupPlan(workspace=tmp_path, components=("claude-hooks",)))
    assert seen.fix == handler_setup_claude.HOOK_ASSETS_UNREADABLE_FIX
    assert "Reinstall onex" in seen.fix


# H3 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claude_code", "plugin"),
    [("installed", "unavailable"), ("ready", "success")],
    ids=["no-plugin-yet", "plugin-registered"],
)
async def test_h3_the_tab_says_this_version_has_none_not_ready_to_connect(
    claude_code: str, plugin: str
) -> None:
    """A fresh install has no ONEX plugin (none can be added without the files),
    so status reads "installed"; review 2026-12-02 found the line hidden there."""
    rows = _selected_rows(connection=False)
    rows[("delegation", "status")] = json.dumps(
        {
            "status": "off",
            "claude_code": claude_code,
            "switches": {"prompts": "on"},
            "fix": _NOT_IN_THIS_VERSION,
            "observations": [
                {"step": "claude-plugin", "status": plugin},
                {
                    "step": "claude-hooks",
                    "status": "action_required",
                    "fix": _NOT_IN_THIS_VERSION,
                },
            ],
        }
    )
    runner = _Runner([], by_command=rows)

    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(models=2, delegation="off", hooks={})

    app = OnexTui(root=_root, runner=runner, load_status=status)
    async with app.run_test(size=(160, 46)) as pilot:
        await _settle(pilot, 4)
        await _open_tab(pilot)
        await _settle(pilot)
        shown = _text(app, "#claude") + " " + _text(app, "#claude-off")
        claude_visible = app.screen.query_one("#claude").display
        ready_visible = app.screen.query_one("#claude-off").display
    assert claude_visible
    assert _NOT_IN_THIS_VERSION in " ".join(shown.split())
    assert not ready_visible or tui_design().words["claude_installed"] not in shown
    assert "Claude Code does every task itself." not in shown


# H4 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "plain"),
    [
        (
            "Error: no model is set up. Add one with: onex models add <provider>",
            "no model is set up. Add one with: onex models add <provider>",
        ),
        (
            "Error: OpenRouter not set up. Add it with: onex models add openrouter",
            "OpenRouter not set up. Add it with: onex models add openrouter",
        ),
        (
            "Error: the key failed its test. Fix it, then run: onex models test openrouter",
            "the key failed its test. Fix it, then run: onex models test openrouter",
        ),
        ("Sign in first: run onex login.", "Sign in first: run onex login."),
    ],
    ids=["no-model", "not-set-up", "test-failed", "login-kept"],
)
def test_h4_a_model_error_keeps_the_reference_recovery(raw: str, plain: str) -> None:
    assert plain_reason(raw, 400) == plain


def test_h4_the_operator_switch_keeps_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_CLI_SHOW_ALL_COMMANDS", "1")
    raw = "Error: no model is set up. Add one with: onex models add <provider>"
    assert "onex models add" in plain_reason(raw, 400)


# H5 -------------------------------------------------------------------------


_DASHBOARD_START_HINT = (
    "Run onex local init or onex setup before starting the dashboard."
)


def test_h5_the_stack_failure_names_an_in_app_retry() -> None:
    # AC65 puts each complete recovery step on its own line at 80 columns.
    assert tui_design().docker.failed.splitlines() == [
        "The stack did not start.",
        "Open Docker Desktop.",
        "Press s to retry.",
    ]


def test_h5_dashboard_start_with_no_identity_starts_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # OMN-25070: a new install signed in with no delegation yet has no identity.
    # Start used to refuse it with _DASHBOARD_START_HINT, which the app showed as
    # "Could not start the dashboard. Run /doctor."; the owner now mints it.
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_dashboard,
    )

    applied: list[str] = []
    monkeypatch.setattr(
        handler_setup_dashboard.HandlerSetupDashboard,
        "apply",
        lambda *_args: applied.append("apply"),
    )
    monkeypatch.setattr(
        handler_setup_dashboard.HandlerSetupDashboard,
        "observe",
        lambda *_args: ModelSetupObservation(
            step="dashboard", status="success", evidence={"running": "true"}
        ),
    )
    cli_dashboard._dashboard_lifecycle("start", False)
    assert applied == ["apply"]


#: Fixes on paths no customer reaches yet, each with why. The two --replace
#: remedies (hooks edited by hand, or written by an onex that recorded nothing)
#: run only inside observe_legacy_hooks, whose installer comes from the
#: package's customer assets; no onex release carries them yet, so these are
#: reworded when delegation ships (the TUI has no replace yet). The plugin switch is
#: `onex plugins` only, and the signed-out repair is replaced by the delegation
#: command's own sentence (cli_delegation._USER_STEP) before anyone sees it.
_OPERATOR_ONLY = (
    "then run onex delegation on --replace",
    "Run onex setup to install the selected Claude plugin first",
    "repeat onex setup --action repair",
)

_REFERENCE_RECOVERY = {
    "omnimarket/nodes/node_onex_setup_effect/cli_dashboard.py": {_DASHBOARD_START_HINT},
    "omnimarket/nodes/node_onex_setup_effect/cli_delegation.py": {
        "Run onex delegation on.",  # AC94 explicitly names the terminal repair.
        "Run onex delegation off.",  # Off repairs a mixed state without models.
        "then run onex delegation on again.",
        "onex hooks ",
        "; run it yourself to see why, then run onex delegation ",
        "Run onex delegation on, or switch it on in onex under /delegation.",
        "step failed; run onex delegation on again.",
        "review onex delegation status before retrying off.",
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 24): the onex CLI names
        # its own commands, not a tab of the onex TUI (AC136); models is a
        # customer group in omnibase_core since OMN-26615.
        "Add one with onex models add <provider>,",
        "Run onex models list to see why.",
    },
    "omnimarket/nodes/node_onex_setup_effect/handlers/handler_setup_claude.py": {
        # The line the customer plugin's hooks.json runs, not a message: it runs
        # with the operator switch on in the same command, so the hidden group
        # (delegation-hook, hidden since the core pin) resolves.
        "out=$(ONEX_CLI_SHOW_ALL_COMMANDS=1 onex delegation-hook ",
        "then run onex delegation on again.",
        "Enable POST_SKILL_DELEGATION_ENFORCER with onex hooks enable "
        "POST_SKILL_DELEGATION_ENFORCER and remove any conflicting ONEX_HOOKS_MASK override.",
    },
    "omnimarket/nodes/node_onex_setup_effect/setup_legacy_hooks.py": {
        "Run onex delegation on to upgrade the recorded delegation bundle to native output.",
        "Run onex delegation on to install native delegation output.",
        "Run onex delegation on to register native delegation output.",
        "Run onex delegation on to enable the native delegation plugin.",
        "Install an omninode-claude that carries the prompt hook, then run onex delegation on.",
        "onex delegation on adds it.",
        "An older ONEX delegation hook is installed, unchanged since; onex delegation on updates it.",
        "Run onex setup --action repair with claude-hooks selected to install the bundled delegation hook dependency closure.",
    },
    "omnimarket/handlers/routing/delegation_backend_resolution.py": {
        "test it again with onex models test, then retry (OMN-21378).",
    },
}


@pytest.mark.parametrize(
    "relative",
    [
        "omnimarket/nodes/node_onex_setup_effect/cli_delegation.py",
        "omnimarket/nodes/node_onex_setup_effect/handlers/handler_setup_claude.py",
        "omnimarket/nodes/node_onex_setup_effect/setup_legacy_hooks.py",
        "omnimarket/nodes/node_onex_setup_effect/cli_dashboard.py",
        "omnimarket/nodes/node_onex_setup_effect/handlers/handler_setup_dashboard.py",
        "omnimarket/handlers/routing/delegation_backend_resolution.py",
    ],
)
def test_h5_customer_messages_name_no_hidden_command(relative: str) -> None:
    """Every message these customer paths print. Docstrings and comments are
    not messages; a literal on an operator-only path is listed above."""
    path = _SRC / relative
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    found = [
        f"{node.lineno}: {node.value[:90]}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and _hidden(node.value)
        and not any(kept in node.value for kept in _OPERATOR_ONLY)
        and not any(
            kept in node.value for kept in _REFERENCE_RECOVERY.get(relative, ())
        )
    ]
    assert found == [], found
