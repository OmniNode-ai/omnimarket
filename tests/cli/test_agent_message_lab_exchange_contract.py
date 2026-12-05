# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The AC3 lab proof is a command over the real bus, never a pytest run.

The work-ledger emit guard refuses a pytest process on purpose, so a pytest run of the
exchange can never pass. AC3's done item runs `onex agent-message send` then `read` with a
fresh token through `onex lab-work run --kind other`, and the grader exits non-zero when the
token never arrived.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _ROOT / "contracts" / "OMN-26583.yaml"
_PYTEST_EXCHANGE = (
    _ROOT / "tests" / "integration" / "test_agent_message_claude_codex_exchange.py"
)


def _ac3_lab_item() -> dict[str, Any]:
    contract = yaml.safe_load(_CONTRACT.read_text())
    items = [
        i
        for i in contract["dod_evidence"]
        if i["id"] == "dod-omn26583-ac3-lab-exchange"
        and i.get("execution_scope") == "local_done_gate"
        and not i.get("binds_ac")
    ]
    assert len(items) == 1, items
    return items[0]


def test_the_pytest_exchange_that_the_emit_guard_refuses_is_gone() -> None:
    assert not _PYTEST_EXCHANGE.exists()


def test_ac3_item_runs_send_then_read_over_lab_work_kind_other_not_pytest() -> None:
    command = _ac3_lab_item()["checks"][0]["check_value"]
    assert "onex lab-work run" in command
    assert "--kind other" in command
    assert command.index('"send"') < command.index('"read"')
    assert "pytest" not in command
    # The lab host runs only an allowlisted executable; `sh` is refused.
    assert command.split(" -- ", 1)[1].startswith("python3 ")


def test_ac3_criterion_text_is_unchanged() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text())
    (ac3,) = [
        a for r in contract["requirements"] for a in r["acceptance"] if a["id"] == "AC3"
    ]
    assert ac3["statement"].endswith(
        "the end-to-end run on the lab (pytest -m integration through lab-run) "
        "exits non-zero when either side receives nothing"
    )


def _run_grader(tmp_path: Path, *, delivers: bool) -> subprocess.CompletedProcess[str]:
    """Run the item's own script with a stub `onex`: one that keeps what is sent, one that does not."""
    command = _ac3_lab_item()["checks"][0]["check_value"]
    script = command[command.index("-- python3 -c ") + len("-- ") :]
    store = tmp_path / "sent.txt"
    stub = tmp_path / "onex"
    stub.write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        f'  send) {"" if delivers else ": # "}printf "%s\\n" "$*" >> "{store}" ;;\n'
        f'  read) [ -f "{store}" ] && cat "{store}"; exit 0 ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    env = {
        "PATH": "/usr/bin:/bin",
        "ONEX_BIN": str(stub),
        "PROOF_POLLS": "2",
        "PROOF_POLL_SECONDS": "0",
    }
    return subprocess.run(
        ["/bin/sh", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env=env,
    )


def test_grader_passes_when_the_token_sent_is_read_back(tmp_path: Path) -> None:
    """Known good, and the positive control for the known bad below."""
    result = _run_grader(tmp_path, delivers=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_grader_exits_nonzero_for_a_token_never_sent(tmp_path: Path) -> None:
    """Known bad: the read of a token nobody sent finds nothing and exits non-zero."""
    result = _run_grader(tmp_path, delivers=False)
    assert result.returncode != 0, result.stdout + result.stderr
