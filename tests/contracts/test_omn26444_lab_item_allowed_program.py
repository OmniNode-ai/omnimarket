"""The OMN-26444 integration-proof item starts with programs a lab host runs.

A lab host refuses a work unit whose program is not in its allowlist
(``DEFAULT_ALLOWED_EXECUTABLES``). Since omnimarket#7040 (OMN-26725) the host
judges the program after any ``env NAME=value`` prefix, and refuses ``env``
with no command after its assignments. This test does not copy that rule: it
asks the host's own ``HandlerLabWorkUnitEffect.refusal`` about each command,
so it is neither stricter nor looser than the lab. The command the caller runs
and the command it sends after ``--`` must each be accepted.

The ``test_the_judge_*`` controls prove the same judge refuses what the lab
refuses: a program outside the allowlist, ``env`` alone, ``env`` with only
assignments, an ``env`` option, and a disallowed program after an ``env``
prefix. A judge that accepted everything would fail them.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26444.yaml"
_ITEM = "dod-omn26444-integration-proof"
_HOST = "lab-host"


class _NeverRun:
    """The refusal check never runs a unit; this runner fails if it is asked to."""

    def run(
        self, request: ModelLabWorkUnitRequest, host_name: str
    ) -> ModelLabWorkUnitReceipt:
        raise AssertionError("the allowlist check must not run the unit")


def _lab_refusal(argv: list[str]) -> str | None:
    """Return the lab host's refusal reason for ``argv``, or None when it accepts it."""
    handler = HandlerLabWorkUnitEffect(host_name=_HOST, runner=_NeverRun())
    request = ModelLabWorkUnitRequest(
        work_unit_id="omn26444-ac3",
        target_host=_HOST,
        repo="OmniNode-ai/omnimarket",
        commit_sha="0" * 40,
        argv=argv,
        lane="omn26444-ac3",
    )
    receipt = handler.refusal(request)
    return None if receipt is None else str(receipt)


def _command_words() -> list[str]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    entries = [e for e in document["dod_evidence"] if e["id"] == _ITEM]
    assert len(entries) == 1, f"{_ITEM} is not exactly one entry"
    checks = entries[0]["checks"]
    assert len(checks) == 1, f"{_ITEM} does not have exactly one check"
    return shlex.split(checks[0]["check_value"])


def test_the_caller_command_starts_with_a_program_the_lab_runs() -> None:
    words = _command_words()
    assert _lab_refusal(words) is None, _lab_refusal(words)


def test_the_command_sent_to_the_lab_starts_with_a_program_the_lab_runs() -> None:
    words = _command_words()
    assert "--" in words, "the item sends no command after --"
    sent = words[words.index("--") + 1 :]
    assert sent, "the command after -- is empty"
    assert _lab_refusal(sent) is None, _lab_refusal(sent)


@pytest.mark.parametrize(
    "argv",
    [
        ["uv", "run", "pytest"],
        ["env", "PYTHONDONTWRITEBYTECODE=1", "uv", "run", "pytest"],
        ["/usr/bin/env", "A=1", "B=2", "onex", "lab-work", "run"],
    ],
)
def test_the_judge_accepts_what_the_lab_runs(argv: list[str]) -> None:
    assert _lab_refusal(argv) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["bash", "-c", "uv run pytest"],
        ["env"],
        ["env", "PYTHONDONTWRITEBYTECODE=1"],
        ["env", "-i", "uv", "run", "pytest"],
        ["env", "PYTHONDONTWRITEBYTECODE=1", "bash", "-c", "uv run pytest"],
    ],
)
def test_the_judge_refuses_what_the_lab_refuses(argv: list[str]) -> None:
    assert _lab_refusal(argv) is not None
