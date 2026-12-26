"""OMN-25856: a ``uv run [--frozen] onex`` check runs through the canonical wrapper.

In the per-check hermetic venv, built from this repo's uv.lock, ``onex`` is the
venv's own entry and pins an omnibase-infra that predates the dispatch-guard fix,
so the check read as failed whatever the product did. The collector sends the
command through the verifier's canonical onex wrapper instead, the same argv
OMN-26471's AC7 item spells by hand.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services import evidence_collector as ec_mod
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
    route_onex_through_canonical_wrapper,
)

pytestmark = pytest.mark.unit

_WRAPPER = "env PYTHONDONTWRITEBYTECODE=1 ${OMNI_HOME:?}/omnibase_infra/scripts/onex"
_PATH = '--omnibase-path "${OMNI_HOME:?}"'
_NODE = (
    "uv run --frozen onex node node_cross_owner_ask_check_compute "
    "--input tests/fixtures/cross_owner_ask_present_omn26471.json "
    "--state-root .onex_state/cross-owner-ask"
)


def test_frozen_node_item_builds_the_contract_argv_of_omn26471() -> None:
    routed = route_onex_through_canonical_wrapper(_NODE)
    assert routed == (
        f"{_WRAPPER} node node_cross_owner_ask_check_compute {_PATH} "
        "--input tests/fixtures/cross_owner_ask_present_omn26471.json "
        "--state-root .onex_state/cross-owner-ask"
    )


def test_unfrozen_form_is_routed_too() -> None:
    routed = route_onex_through_canonical_wrapper("uv run onex ledger --help")
    assert routed == f"{_WRAPPER} ledger --help"


def test_explicit_omnibase_path_is_kept_once() -> None:
    routed = route_onex_through_canonical_wrapper(
        "uv run --frozen onex node n --omnibase-path /x"
    )
    assert routed == f"{_WRAPPER} node n --omnibase-path /x"


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest tests/x.py",
        "uv run --frozen python -m onex",
        "echo uv run onex node n",
        "uv run onexish node n",
    ],
)
def test_other_commands_are_untouched(command: str) -> None:
    assert route_onex_through_canonical_wrapper(command) == command


def test_run_command_check_executes_the_routed_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    seen: list[str] = []

    def fake_execute(
        self: EvidenceCollector, cmd_str: str, *args: object, **kwargs: object
    ) -> tuple[bool, str]:
        seen.append(cmd_str)
        return True, "ok"

    monkeypatch.setattr(EvidenceCollector, "_execute_command_check", fake_execute)
    ok, msg = EvidenceCollector()._run_command_check(
        {"check_type": "command", "check_value": _NODE, "cwd": str(tmp_path)},
        "OMN-26471",
    )
    assert ok, msg
    assert len(seen) == 1
    assert seen[0].startswith(_WRAPPER + " node node_cross_owner_ask_check_compute")
    assert "uv run" not in seen[0]
    assert ec_mod is not None
