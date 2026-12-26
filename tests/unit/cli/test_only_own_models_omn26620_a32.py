# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""While only own models may get a task, no command sends one to OmniNode Cloud
(OMN-26620 AC220).

/privacy says "no cloud provider gets a task". ``onex models only local`` kept that for a
task on this computer; the three ways into OmniNode Cloud did not ask for the rule.

Failure modes, listed before the code:

R1  a prompt of Claude Code goes to the cloud, because Cloud was on before the rule
R2  ``onex delegation cloud on`` turns Cloud on all the same
R3  ``onex cloud delegate`` sends the task, with the saved key or with one named by hand
R4  a refusal does not say why, or how to allow cloud models again
R5  the rule closes more than it says: Cloud cannot be turned off, a rule for free models
    only refuses the cloud, or it stays shut after the rule is gone
R6  whoever sets the rule by command does not learn that it holds for the cloud as well
R7  pressed on twice, the switch forgets the rule that was there before
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.handlers.model_scope_record import (
    clear_model_scope,
    keep_to_own_models,
    model_scope_path,
    read_model_scope,
    write_model_scope,
)
from omnimarket.inference import local_byok_credential_adapter
from tests.unit.cli.test_cli_cloud import _BASE_URL, _KEY
from tests.unit.cli.test_cli_cloud_sign_in_omn27629 import _delegate
from tests.unit.nodes.node_hook_delegate_effect.test_claude_hook_cloud_omn27629 import (
    _ask,
    _cli,
    _cloud_saved,
    _is_saved_on,
    _Onex,
    _ready,
    home,
    onex,
)

pytestmark = pytest.mark.unit

__all__ = ["home", "onex", "pytestmark"]

WAY_OUT = "onex models only --clear"


@pytest.fixture(autouse=True)
def rule_of_this_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The repository's own set-up keeps the rule in a folder that all tests share."""
    store = tmp_path / "state" / "delegation.sqlite"
    monkeypatch.setattr(
        local_byok_credential_adapter, "default_evidence_db_path", lambda: store
    )
    for name in ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


def test_ac220_a_prompt_of_claude_code_stays_on_own_models(
    onex: _Onex, home: Path
) -> None:
    """R1, R4."""
    _ready(home)
    _cloud_saved(True)
    write_model_scope("local")
    said = _ask()
    assert onex.cloud_calls() == []
    assert len(onex.local_calls()) == 1
    assert "only your own models may get a task" in said
    assert WAY_OUT in said


@pytest.mark.parametrize("rule", ["free", None])
def test_ac220_without_that_rule_the_prompt_goes_to_the_cloud(
    onex: _Onex, home: Path, rule: str | None
) -> None:
    """R5."""
    _ready(home)
    _cloud_saved(True)
    write_model_scope("local")
    clear_model_scope() if rule is None else write_model_scope("free")
    _ask()
    assert len(onex.cloud_calls()) == 1


def test_ac220_cloud_cannot_be_turned_on_and_can_be_turned_off(home: Path) -> None:
    """R2, R4, R5."""
    _ready(home)
    _cloud_saved(True)
    write_model_scope("local")
    off = _cli("off")
    assert off.exit_code == 0, off.output
    assert not _is_saved_on()
    on = _cli("on")
    assert on.exit_code != 0
    assert "Only your own models may get a task" in on.output
    assert WAY_OUT in on.output
    assert not _is_saved_on()
    clear_model_scope()
    assert _cli("on").exit_code == 0
    assert _is_saved_on()


@pytest.mark.parametrize("named", [False, True], ids=["saved key", "named key"])
def test_ac220_a_task_typed_for_the_cloud_is_refused(home: Path, named: bool) -> None:
    """R3, R4, R5."""
    _ready(home)
    key_file = home / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)  # onex refuses a key that others can read
    flags = ("--api-key-file", str(key_file), "--base-url", _BASE_URL) if named else ()
    write_model_scope("local")
    refused, made = _delegate(home, *flags)
    assert refused.exit_code != 0
    assert not made
    assert "Only your own models may get a task" in refused.output
    assert "nothing was sent" in refused.output
    assert WAY_OUT in refused.output
    clear_model_scope()
    sent, made = _delegate(home, *flags)
    assert sent.exit_code == 0, sent.output
    assert len(made) == 1


def test_ac220_the_command_for_the_rule_names_the_cloud(home: Path) -> None:
    """R6."""
    from omnimarket.handlers.models_only_command import only_models

    own = CliRunner().invoke(only_models, ["local"])
    assert own.exit_code == 0, own.output
    assert "OmniNode Cloud" in own.output
    free = CliRunner().invoke(only_models, ["free"])
    assert free.exit_code == 0, free.output
    assert "OmniNode Cloud" not in free.output


def test_ac220_the_rule_before_the_switch_comes_back(home: Path) -> None:
    """R7."""
    write_model_scope("free")
    keep_to_own_models(True)
    keep_to_own_models(True)
    assert read_model_scope() == "local"
    keep_to_own_models(False)
    assert read_model_scope() == "free"
    keep_to_own_models(True)
    clear_model_scope()
    keep_to_own_models(True)
    keep_to_own_models(False)
    assert read_model_scope() is None
    assert not model_scope_path().exists()
