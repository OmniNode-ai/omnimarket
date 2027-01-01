# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""TERMINAL rows naming a change must name its head in its own cell."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_onex_ledger_admission_compute.handlers.handler_onex_ledger_admission import (
    HandlerOnexLedgerAdmission,
    terminal_head_refusal,
    terminal_head_refusals,
)
from omnimarket.nodes.node_onex_ledger_admission_compute.models.model_onex_ledger_admission import (
    ModelOnexLedgerAdmissionRequest,
    ModelOnexLedgerAdmissionResult,
)

pytestmark = pytest.mark.unit

HANDLER = HandlerOnexLedgerAdmission()
DEFAULT = "/omni/internal-clone"
PROJECT_NAME = "omnibase" + "-internal"
GOOD_DELEGATION = "delegated=1 runs=abc"


def request(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "argv": ["print-grammar"],
        "default_resolved": DEFAULT,
        "project_names": {DEFAULT: PROJECT_NAME},
    }
    base["omni" + "_home"] = "/omni/root"
    return {**base, **overrides}


def decide(**overrides: Any) -> ModelOnexLedgerAdmissionResult:
    return HANDLER.handle(
        ModelOnexLedgerAdmissionRequest.model_validate(request(**overrides))
    )


def kv_row(*kvs: str, **flags: str) -> list[str]:
    argv: list[str] = ["row", "TERMINAL"]
    for kv in kvs:
        argv += ["--kv", kv]
    for flag, value in flags.items():
        argv += [f"--{flag}", value]
    return argv


def assert_head_refused(result: ModelOnexLedgerAdmissionResult, needle: str) -> None:
    assert (result.action, result.exit_code) == ("refuse", 65)
    assert result.stdout_lines[0].startswith("REFUSED 65 subject-head: ")
    assert needle in result.stdout_lines[0]
    assert result.stdout_lines[-1].startswith("FIX: ")


def test_terminal_head_hidden_inside_pr_cell_append_rows() -> None:
    text = "2026-10-09T10:00:00Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9778 head=d8e1dfd3228160d50a2"
    result = decide(argv=["append-rows", "rows.txt"], append_rows_text=text)
    assert_head_refused(result, "head= stands inside the pr= cell")
    assert "2026-10-09T10:00:00Z TERMINAL: " in result.stdout_lines[0]


def test_terminal_head_hidden_inside_pr_cell_kv() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION,
            "pr=omnimarket#9778 head=d8e1dfd3228160d50a2",
            actor="claude:opus",
        )
    )
    assert_head_refused(result, "head= stands inside the pr= cell")


def test_terminal_head_hidden_inside_pr_cell_legacy_append() -> None:
    row = "2026-10-09T10:00:00Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9778 head=d8e1dfd3228160d50a2"
    result = decide(argv=["onex-ledger", "--append", row])
    assert_head_refused(result, "head= stands inside the pr= cell")


def test_terminal_head_missing_append_rows() -> None:
    text = "2026-10-09T10:00:00Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9275"
    result = decide(argv=["append-rows", "rows.txt"], append_rows_text=text)
    assert_head_refused(result, "TERMINAL names omnimarket#9275 without its head")


def test_terminal_head_missing_kv() -> None:
    result = decide(
        argv=kv_row(GOOD_DELEGATION, "pr=omnimarket#9275", actor="claude:opus")
    )
    assert_head_refused(result, "TERMINAL names omnimarket#9275 without its head")


def test_terminal_head_missing_legacy_append() -> None:
    row = "2026-10-09T10:00:00Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9275"
    result = decide(argv=["onex-ledger", "--append", row])
    assert_head_refused(result, "TERMINAL names omnimarket#9275 without its head")


def test_terminal_head_good_head_passes() -> None:
    assert (
        decide(
            argv=kv_row(
                GOOD_DELEGATION,
                "pr=omnimarket#9275",
                "head=d8e1dfd3228160d50a2",
                actor="claude:opus",
            )
        ).action
        == "run"
    )
    assert terminal_head_refusal(["pr=omnimarket#9275", "head=d8e1dfd"]) is None


def test_terminal_head_heads_with_two_passes() -> None:
    assert (
        decide(
            argv=kv_row(
                GOOD_DELEGATION,
                "prs=omnimarket#9275",
                "heads=d8e1dfd,abc1234",
                actor="claude:opus",
            )
        ).action
        == "run"
    )


def test_terminal_head_head_none_is_refused() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION, "pr=omnimarket#9275", "head=none", actor="claude:opus"
        )
    )
    assert_head_refused(result, "without its head")


def test_terminal_head_unread_with_reason_passes() -> None:
    assert (
        decide(
            argv=kv_row(
                GOOD_DELEGATION,
                "pr=omnimarket#9275",
                "head=unread:watcher had no record",
                actor="claude:opus",
            )
        ).action
        == "run"
    )


def test_terminal_head_unread_empty_is_refused() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION, "pr=omnimarket#9275", "head=unread:", actor="claude:opus"
        )
    )
    assert_head_refused(result, "without its head")


def test_terminal_head_six_digits_is_refused() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION, "pr=omnimarket#9275", "head=abc123", actor="claude:opus"
        )
    )
    assert_head_refused(result, "without its head")


def test_terminal_head_uppercase_hex_is_refused() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION, "pr=omnimarket#9275", "head=D8E1DFD", actor="claude:opus"
        )
    )
    assert_head_refused(result, "without its head")


def test_terminal_head_hex_inside_longer_word_is_refused() -> None:
    result = decide(
        argv=kv_row(
            GOOD_DELEGATION, "pr=omnimarket#9275", "head=xd8e1dfd", actor="claude:opus"
        )
    )
    assert_head_refused(result, "without its head")


def test_terminal_head_pr_none_passes() -> None:
    assert (
        decide(argv=kv_row(GOOD_DELEGATION, "pr=none", actor="claude:opus")).action
        == "run"
    )


def test_terminal_head_no_pr_cell_passes() -> None:
    assert decide(argv=kv_row(GOOD_DELEGATION, actor="claude:opus")).action == "run"


def test_terminal_head_script_writer_passes() -> None:
    assert decide(argv=kv_row("pr=omnimarket#9275", actor="script:ci")).action == "run"


def test_terminal_head_launchd_writer_passes() -> None:
    assert (
        decide(argv=kv_row("pr=omnimarket#9275", actor="launchd:job")).action == "run"
    )


def test_terminal_head_model_none_passes() -> None:
    assert decide(argv=kv_row("pr=omnimarket#9275", model="none")).action == "run"


def test_terminal_head_skipped_owned_passes() -> None:
    assert (
        decide(
            argv=kv_row(GOOD_DELEGATION, "pr=omnimarket#9275", outcome="skipped-owned")
        ).action
        == "run"
    )


def test_terminal_head_not_attempted_passes() -> None:
    assert (
        decide(
            argv=kv_row(GOOD_DELEGATION, "pr=omnimarket#9275", outcome="not-attempted")
        ).action
        == "run"
    )


def test_terminal_head_status_row_with_pr_passes() -> None:
    assert decide(argv=["row", "STATUS", "--kv", "pr=omnimarket#9275"]).action == "run"


def test_terminal_head_missing_beside_a_prs_cell_is_refused() -> None:
    """A row that names its changes in prs= owes their heads like one with pr=."""
    result = decide(
        argv=kv_row(GOOD_DELEGATION, "prs=omnimarket#9275", actor="claude:opus")
    )
    assert_head_refused(result, "TERMINAL names omnimarket#9275 without its head")


@pytest.mark.parametrize("kind", ["STATUS", "CLAIM"])
@pytest.mark.parametrize("form", ["append-rows", "--append"])
def test_terminal_head_is_asked_of_closing_rows_only(form: str, kind: str) -> None:
    """The file form and the one-row form admit other rows that name a change."""
    row = f"2026-10-09T10:00:00Z | {kind} | lane=x | actor=claude:opus | pr=omnimarket#9275"
    if form == "append-rows":
        result = decide(argv=["append-rows", "rows.txt"], append_rows_text=row)
    else:
        result = decide(argv=["onex-ledger", "--append", row])
    assert result.action == "run"


def test_terminal_head_reason_for_no_change_passes() -> None:
    """A pr= cell that says why there is no change may name another one in its reason."""
    assert terminal_head_refusal(["pr=na:carried-by-omnimarket#9275"]) is None


def test_terminal_head_hex_followed_by_more_letters_is_refused() -> None:
    assert terminal_head_refusal(["pr=omnimarket#9275", "head=d8e1dfdx"]) is not None


def test_terminal_head_two_rows_one_good_one_bad_gives_one_line() -> None:
    good = "2026-10-09T10:00:00Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9275 | head=d8e1dfd"
    bad = "2026-10-09T10:00:01Z | TERMINAL | lane=x | actor=claude:opus | delegated=1 runs=abc | pr=omnimarket#9275"
    result = decide(argv=["append-rows", "rows.txt"], append_rows_text=f"{good}\n{bad}")
    assert (result.action, result.exit_code) == ("refuse", 65)
    refusals = [
        line
        for line in result.stdout_lines
        if line.startswith("REFUSED 65 subject-head:")
    ]
    assert len(refusals) == 1
    assert "2026-10-09T10:00:01Z TERMINAL: " in refusals[0]


def test_terminal_head_both_faults_gives_only_delegation_refusal() -> None:
    result = decide(argv=kv_row("pr=omnimarket#9275", actor="claude:opus"))
    assert (result.action, result.exit_code) == ("refuse", 65)
    assert result.stdout_lines[0].startswith("REFUSED 65 delegation-cells: ")
    assert not any("subject-head" in line for line in result.stdout_lines)


@pytest.mark.parametrize(
    "value",
    [
        "none",
        "none.",
        "none-hard-cutoff-body-at-a-file",
        "unopened",
        "not-opened:time-box",
        "omninode" + "_infra",
    ],
)
def test_terminal_head_recorded_value_that_names_no_change(value: str) -> None:
    """Recorded spellings of pr= that name no change stay admitted."""
    assert terminal_head_refusal([f"pr={value}"]) is None


@pytest.mark.parametrize(
    "value",
    [
        "6820",
        "omnimarket#9275:merged",
        "https://github.com/OmniNode-ai/omnimarket/pull/9275",
    ],
)
def test_terminal_head_other_spellings_of_a_change_are_refused(value: str) -> None:
    assert terminal_head_refusal([f"pr={value}"]) is not None


_RECORDED_SHAPES_PATH = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "onex_ledger_admission_closing_rows.json"
)
_RECORDED_SHAPES = json.loads(_RECORDED_SHAPES_PATH.read_text())


@pytest.mark.parametrize(
    "shape",
    _RECORDED_SHAPES,
    ids=[f"shape-{index:02d}" for index in range(len(_RECORDED_SHAPES))],
)
def test_terminal_head_recorded(shape: dict[str, Any]) -> None:
    """One day of recorded closing-row shapes: the rule refuses exactly the recorded ones."""
    cells = shape["cells"]
    assert isinstance(cells, list)
    row = "2026-10-09T10:00:00Z | TERMINAL | " + " | ".join(cells)
    refusals = terminal_head_refusals(["append-rows", "rows.txt"], row)
    assert bool(refusals) is shape["refused"]
    if shape["refused"]:
        assert len(refusals) == 1
        assert refusals[0].startswith("2026-10-09T10:00:00Z TERMINAL: ")
