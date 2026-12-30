# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The inbox message row names its effect, so the ledger accepts it (OMN-28116).

A prompt whose words had to be changed to fit one ledger cell marks its rows
``verbatim=normalized``, and the ledger takes a message carrying ``verbatim`` only when it says
what the message does and to whom. Each case sends a prompt through the capture effect handler
into the real append handler, which applies the declared relay rule (``relay_requires.yaml``).
The rule's evaluator is core-owned, so the existing contract double judges the rows here, as in
``test_golden_chain_relay_effect``; these cases hold the row to the rule, not the installed core.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.operator_capture import (
    EnumOperatorCaptureStatus,
    ModelOperatorPromptRecord,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
    accepted_ledger_appender,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_operator_capture_effect import (
    HandlerOperatorCaptureEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)
from tests.test_golden_chain_relay_effect import FixtureRelayEvaluator

pytestmark = pytest.mark.unit

OPERATOR = "dev-cli-operator"
LANE = "orchestrator-bb1a"
_APPEND_SCRIPT = "; ".join(
    (
        "import sys",
        "from pathlib import Path",
        "p = Path(sys.argv[1])",
        "p.write_text(p.read_text() + sys.argv[3] + '\\n')",
    )
)


class WholePromptDelegate:
    """The model's answer: one decision whose quote is the whole prompt, as typed."""

    def __init__(self, words: str) -> None:
        self.words = words

    def __call__(self, prompt: str, contract: Mapping[str, Any]) -> DelegateAnswer:
        item = {
            "kind": "decision",
            "quote": self.words,
            "subject": "reviewers",
            "confidence": 0.9,
        }
        return DelegateAnswer(json.dumps({"items": [item]}), "fixture-model", None)


def _send(tmp_path: Path, words: str) -> tuple[list[str], list[str]]:
    """Send one prompt with no reply joined; return the ledger rows and each append made."""
    ledger = tmp_path / "scratch_rows.md"
    ledger.write_text("# Ledger\n")
    append_handler = HandlerWorkLedgerAppendEffect(
        LocalLedgerAppendCommand([sys.executable, "-c", _APPEND_SCRIPT, str(ledger)]),
        LocalLedgerFile(ledger),
        "h-ledger",
        writer_principals=["dev-cli-other"],
        operator_principal=OPERATOR,
        relay_admission=FixtureRelayEvaluator(),
    )
    accepted = accepted_ledger_appender(
        append_handler, principal=OPERATOR, host_name="h-ledger"
    )
    appends: list[str] = []

    def counted(rows: str) -> tuple[bool, str]:
        appends.append(rows)
        return accepted(rows)

    handler = HandlerOperatorCaptureEffect(
        store_dir=tmp_path / "store",
        ledger_path=ledger,
        host_name="h-ledger",
        delegate=WholePromptDelegate(words),
        append=counted,
        clock=lambda: datetime(2026, 10, 18, 3, 26, 0, tzinfo=UTC),
        promotion_lane=LANE,
    )

    # No assistant reply was taken in, so the words go to the orchestrator inbox.
    receipt = handler.handle(
        ModelOperatorPromptRecord(
            session_id="4fb6b47e-ec68-4a15-ab71-0de49ccbcec6",
            content_kind="operator_prompt",
            content=words,
            said_at="2026-10-18T03:24:53Z",
            prompt_id="p-1",
        )
    )

    assert receipt.status is EnumOperatorCaptureStatus.RECORDED
    assert list((tmp_path / "store" / "inbox").glob("*.json")) == []
    assert not (tmp_path / "store" / "dead-letter").exists()
    return ledger.read_text().splitlines()[1:], appends


def _inbox_cells(rows: list[str]) -> list[str]:
    (msg,) = [r for r in rows if r.split(" | ")[1] == "MSG"]
    cells = msg.split(" | ")
    assert f"to={LANE}" in cells
    assert "verbatim=normalized" in cells
    # "informs" is the one effect that grants nothing to the lane that reads it.
    assert [c for c in cells if c.startswith("effect=")] == ["effect=informs"]
    return cells


@pytest.mark.parametrize(
    ("words", "in_ledger"),
    [
        pytest.param(
            "Make the lab voters the main reviewers.\nDrop the fallback path.",
            "Make the lab voters the main reviewers. / Drop the fallback path.",
            id="two-lines",
        ),
        pytest.param(
            'Call the lab voters "main" from now on.',
            "Call the lab voters ''main'' from now on.",
            id="one-line-with-a-quote-mark",
        ),
    ],
)
def test_inbox_row_of_changed_words_meets_the_declared_relay_rule(
    tmp_path: Path, words: str, in_ledger: str
) -> None:
    rows, _ = _send(tmp_path, words)
    assert _inbox_cells(rows)[-1].endswith(f'"{in_ledger}"')


def test_long_two_line_prompt_is_appended_over_several_requests(
    tmp_path: Path,
) -> None:
    line = " ".join(
        f"Every lane writes its closing row, part {n:05d}." for n in range(900)
    )
    words = f"{line}\n{line}"
    assert len(words) > 65536  # more than one append request takes

    rows, appends = _send(tmp_path, words)

    assert len(appends) > 1
    assert sum(len(a.splitlines()) for a in appends) == len(rows)
    # The message row is cut to fit one request and says so; it keeps its effect.
    assert "truncated=yes" in _inbox_cells(rows)
