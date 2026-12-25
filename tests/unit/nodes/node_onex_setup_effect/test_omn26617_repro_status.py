"""OMN-26617 reproduction (adapted from records/evidence)."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_delegation
from omnimarket.nodes.node_onex_setup_effect.handlers import handler_setup_claude
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)

pytestmark = pytest.mark.unit

#: The handler's shared constant once it exists; the message the handler has always
#: printed before that, so these tests collect and fail on behaviour at an older base.
INSTALL_HINT: str = getattr(
    handler_setup_claude,
    "HOOK_ASSETS_UNREADABLE_FIX",
    "Install or repair the packaged delegation hook assets with onex install "
    "omninode-claude and check the selected Claude settings, then retry setup.",
)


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
        return None

    def skill_state(self, developer: bool, *, read_only: bool = False) -> str:
        return "disabled"

    def enable_customer_plugin(self) -> None:
        pass

    def developer_registered(self) -> bool:
        return False

    def customer_version_differs(self) -> bool:
        return False

    def outdated_delegation(self) -> bool:
        return False


class _Switches:
    prompts = True


def _obs(step: str, status: str, fix: str | None = None) -> ModelSetupObservation:
    return ModelSetupObservation(step=step, status=status, fix=fix)


def _run_status(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    switch: bool,
    hooks_fix: str = INSTALL_HINT,
) -> tuple[str, dict[str, object]]:
    plugin = _obs("claude-plugin", "success")
    hooks = _obs("claude-hooks", "action_required", hooks_fix)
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
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    text = CliRunner().invoke(cli_delegation.delegation_group, ["status"])
    document = json.loads(
        CliRunner()
        .invoke(cli_delegation.delegation_group, ["status", "--json"])
        .output.strip()
        .splitlines()[-1]
    )
    return text.output, document


def test_ac1_off_and_ready_names_where_to_switch_it_on_not_an_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A healthy off uses the reference terminal and TUI recovery steps."""
    text, document = _run_status(monkeypatch, tmp_path, switch=False)
    assert document["status"] == "off"
    assert document["claude_code"] == "ready"
    fix = "Run onex delegation on, or switch it on in onex under /delegation."
    # AC100 retains setup advice in JSON while plain status is one line.
    assert text == "onex plugin  off\n"
    assert "onex install" not in text
    assert document["fix"] == fix


def _break_the_hook_assets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str
) -> None:
    """Make the real hooks step find really missing or broken hook assets.

    The hooks step is the real handler, not a scripted observation: the customer
    asset resolver names an installer, and the assets it names are then removed
    ("installer": the installer file is gone) or broken ("bundle": the installer is
    there but the hook bundle beside it is gone).
    """
    bundle = tmp_path / "customer-assets"
    installer = bundle / "scripts" / "install.py"
    installer.parent.mkdir(parents=True)
    installer.write_text("# installer\n")
    if how == "installer":
        installer.unlink()
    assert not (bundle / "plugins" / "onex").exists()
    monkeypatch.setattr(
        handler_setup_claude.HandlerSetupClaude,
        "_customer_assets",
        staticmethod(lambda: {"installer": str(installer)}),
    )


def _run_status_with_real_hooks_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, switch: bool
) -> tuple[str, dict[str, object]]:
    plugin = _obs("claude-plugin", "success")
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
    monkeypatch.setattr(cli_delegation, "write_switches", lambda _switches: None)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ONEX_HOOKS_MASK", raising=False)
    (tmp_path / "home").mkdir(exist_ok=True)
    text = CliRunner().invoke(cli_delegation.delegation_group, ["status"])
    document = json.loads(
        CliRunner()
        .invoke(cli_delegation.delegation_group, ["status", "--json"])
        .output.strip()
        .splitlines()[-1]
    )
    return text.output, document


@pytest.mark.parametrize("how", ["installer", "bundle"])
@pytest.mark.parametrize("switch", [True, False])
def test_customer_status_needs_no_separate_installer_or_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str, switch: bool
) -> None:
    # AC99/100: a missing legacy bundle has no bearing on the installed plugin.
    _break_the_hook_assets(monkeypatch, tmp_path, how)
    text, document = _run_status_with_real_hooks_step(
        monkeypatch, tmp_path, switch=switch
    )
    assert text == "onex plugin  off\n"
    assert document["status"] == "off"
    assert "Reinstall" not in str(document["fix"])
