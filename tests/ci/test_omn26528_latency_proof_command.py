# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OMN-26528 latency proof delays every call SQLite may sync with.

Which call a SQLite build uses to sync depends on the interpreter: a build that
syncs with fdatasync is not delayed by an fsync-only injection, and the test
under it then passes without any latency.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26528.yaml"
_PROOF_ID = "dod-omn26528-integration-proof"
_SYNC_CALLS = {"fsync", "fdatasync"}


def _proof_argv() -> list[str]:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    (item,) = [i for i in contract["dod_evidence"] if i["id"] == _PROOF_ID]
    (check,) = item["checks"]
    return shlex.split(check["check_value"])


@pytest.mark.unit
def test_latency_proof_traces_and_delays_both_sync_calls() -> None:
    argv = _proof_argv()
    options = dict(
        argv[i + 1].split("=", 1) for i, word in enumerate(argv) if word == "-e"
    )

    assert "strace" in argv
    assert set(options["trace"].split(",")) == _SYNC_CALLS
    calls, _, delay = options["inject"].partition(":")
    assert set(calls.split(",")) == _SYNC_CALLS
    assert delay == "delay_enter=10ms"
