"""The no-account sign-in flag is enforced by a wired check (OMN-27470).

Mechanism: handlers/sign_in_settings.py reads the contract flags
``account_optional_for_local_use`` and ``require_browser_login``. Falsifier tests run by a CI step and a
pre-commit hook. A bad input is a workflow or hook config that leaves a falsifier unreferenced; a good input
is the repository's own config.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "src/omnimarket/nodes/node_onex_sign_in_effect/contract.yaml"
FALSIFIERS = (
    "tests/nodes/node_onex_sign_in_effect/test_account_optional_flag_omn27470.py",
    "tests/nodes/node_onex_sign_in_effect/test_account_optional_flag_real_store_omn27470.py",
)


def _missing(text: str) -> list[str]:
    return [f for f in FALSIFIERS if f not in text]


def test_known_bad_config_is_refused() -> None:
    assert _missing("run: uv run pytest tests/other.py") == list(FALSIFIERS)


def test_known_good_config_is_admitted() -> None:
    assert _missing(" ".join(FALSIFIERS)) == []


def test_contract_declares_both_flags_off_by_default() -> None:
    sign_in = yaml.safe_load(CONTRACT.read_text())["config"]["sign_in"]
    assert sign_in["account_optional_for_local_use"] is False
    assert sign_in["require_browser_login"] is False


def test_ci_workflow_runs_every_falsifier() -> None:
    assert _missing((ROOT / ".github/workflows/ci.yml").read_text()) == []


def test_pre_commit_hook_runs_every_falsifier() -> None:
    assert _missing((ROOT / ".pre-commit-config.yaml").read_text()) == []
