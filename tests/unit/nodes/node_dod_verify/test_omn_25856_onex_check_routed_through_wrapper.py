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


# The environment handover. A check that reaches onex through the wrapper path
# gets what a bare ``onex`` check gets. The stand-in wrapper records what it saw.

_LAB_WORK_TAIL = "lab-work run --repo o/r"
_HANDWRITTEN_FORMS = [
    f"{_WRAPPER} {_LAB_WORK_TAIL}",
    f'bash "$OMNI_HOME/omnibase_infra/scripts/onex" {_LAB_WORK_TAIL}',
    f'env "${{OMNI_HOME:?}}"/omnibase_infra/scripts/onex {_LAB_WORK_TAIL}',
    f"uv run --frozen onex {_LAB_WORK_TAIL}",
]


def _run_against_stand_in_wrapper(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, str]:
    wrapper = tmp_path / "omnibase_infra" / "scripts" / "onex"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n%s\\n%s\\n" "$ONEX_LAB_WORK_BUS_LANE" "$OMNIBASE_PATH" "$*" '
        '> "$OMNI_HOME/seen"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    ok, msg = EvidenceCollector()._run_command_check(
        {"check_type": "command", "check_value": command, "cwd": str(tmp_path)},
        "OMN-25856",
    )
    assert ok, msg
    lane, root, argv = (tmp_path / "seen").read_text(encoding="utf-8").splitlines()
    return lane, root, argv


@pytest.fixture
def no_caller_lane_or_root(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ONEX_LAB_WORK_BUS_LANE",
        "ONEX_DOD_VERIFY_SCM_BUS_LANE",
        "OMNIBASE_PATH",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.usefixtures("no_caller_lane_or_root")
@pytest.mark.parametrize("command", _HANDWRITTEN_FORMS)
def test_wrapper_path_lab_work_gets_the_lane_and_workspace_root(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane, root, _ = _run_against_stand_in_wrapper(command, tmp_path, monkeypatch)
    assert (lane, root) == ("dev", str(tmp_path))


@pytest.mark.usefixtures("no_caller_lane_or_root")
def test_wrapper_path_non_lab_work_gets_the_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane, root, _ = _run_against_stand_in_wrapper(
        f"{_WRAPPER} ledger --help", tmp_path, monkeypatch
    )
    assert (lane, root) == ("", str(tmp_path))


@pytest.mark.usefixtures("no_caller_lane_or_root")
def test_wrapper_path_keeps_the_caller_lane_and_root_and_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_LAB_WORK_BUS_LANE", "caller-lane")
    monkeypatch.setenv("OMNIBASE_PATH", "/caller/root")
    lane, root, argv = _run_against_stand_in_wrapper(
        f"{_WRAPPER} lab-work run --bus-lane flag-lane", tmp_path, monkeypatch
    )
    assert (lane, root) == ("caller-lane", "/caller/root")
    assert argv == "lab-work run --bus-lane flag-lane"


@pytest.mark.parametrize(
    "command",
    [
        "cat docs/scripts/onex.md",
        "tools/scripts/onexish lab-work",
        "tools/bin/onex-runner lab-work",
    ],
)
def test_a_path_that_is_not_the_wrapper_is_not_an_onex_invocation(
    command: str,
) -> None:
    assert ec_mod._ONEX_INVOCATION_RE.search(command) is None
    assert ec_mod._LAB_WORK_INVOCATION_RE.search(command) is None
