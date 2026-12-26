# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omninode-onex release refuses a wheel whose unconfigured delegate looks outside the machine (OMN-28288).

The lookup traces are the recorded ones of omnibase_infra tests/fixtures/omn19179/recorded_nss_lookups.json.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_check_probe_effect import (
    runtime_release_zero_provider as gate,
)

_RECORDED = json.loads(
    (
        Path(__file__).parents[2] / "fixtures/omn19179/recorded_nss_lookups.json"
    ).read_text()
)
_OUTBOUND = (
    "7 connect(3, {sa_family=AF_INET, sin_port=htons(443), "
    'sin_addr=inet_addr("1.1.1.1")}, 16) = 0\n'
)
_ENVELOPE = json.dumps(
    {"skill_name": "node_delegate_skill_orchestrator", "run_id": "r"}
)


def _evidence(tmp_path: Path, **overrides: str) -> Path:
    files = {
        "unconfigured.strace": _RECORDED["account_passwd"],
        "unconfigured.stdout": _ENVELOPE + "\n",
        "unconfigured.rc": "1\n",
        "outbound_control.strace": _OUTBOUND,
        "name_lookup_control.strace": _RECORDED["host_getaddrinfo"],
        "account_lookup_control.strace": _RECORDED["account_passwd"],
    }
    files.update({name.replace("__", "."): text for name, text in overrides.items()})
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return tmp_path


def _run(evidence: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = gate.main(["--evidence-dir", str(evidence)])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("account", ["account_passwd", "account_group"])
def test_a_candidate_that_reads_its_own_account_record_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], account: str
) -> None:
    code, out = _run(
        _evidence(tmp_path, unconfigured__strace=_RECORDED[account]), capsys
    )
    assert code == 0
    assert "zero-provider verdict: PASS" in out


@pytest.mark.parametrize("lookup", ["host_getaddrinfo", "host_gethostbyname"])
def test_a_candidate_that_makes_a_host_lookup_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lookup: str
) -> None:
    trace = _RECORDED["account_passwd"] + _RECORDED[lookup]
    code, out = _run(_evidence(tmp_path, unconfigured__strace=trace), capsys)
    assert code == 1
    assert "zero-provider verdict: REFUSED" in out
    assert "name_lookup" in out


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"unconfigured__strace": _OUTBOUND}, "external"),
        ({"unconfigured__rc": "0\n"}, "succeeded"),
        ({"unconfigured__stdout": "Traceback\n"}, "envelope"),
        ({"outbound_control__strace": ""}, "outbound_control"),
        (
            {"name_lookup_control__strace": _RECORDED["account_passwd"]},
            "name_lookup_control",
        ),
        (
            {"account_lookup_control__strace": _RECORDED["host_getaddrinfo"]},
            "account_lookup_control",
        ),
    ],
)
def test_an_unproven_or_outbound_run_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, str],
    reason: str,
) -> None:
    code, out = _run(_evidence(tmp_path, **overrides), capsys)
    assert code == 1
    assert reason in out


def test_missing_evidence_is_refused_as_unreadable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(tmp_path, capsys)
    assert code == 2
    assert "zero-provider verdict: REFUSED" in out
