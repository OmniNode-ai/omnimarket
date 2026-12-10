# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26725: a behaviour check run by the Done gate does not inherit the runtime's broker settings.

The dev runtime runs the hosted verifier with its own Kafka login in the environment
(``KAFKA_SASL_MECHANISM`` and its siblings). A product test that builds its own broker config
from the environment read that login beside its own ``PLAINTEXT`` setting and refused it, so a
ticket whose tests pass in CI read FAILED on dev and the Done write was refused. The database
selectors are already withheld from a behaviour check; the broker selectors are the same kind.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.behavior_check_execution import (
    scrub_broker_environment,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

BROKER_ENV = {
    "KAFKA_BOOTSTRAP_SERVERS": "broker:9092",
    "KAFKA_SASL_MECHANISM": "SCRAM-SHA-256",
    "KAFKA_SASL_USERNAME": "u",
    "KAFKA_SECURITY_PROTOCOL": "SASL_PLAINTEXT",
    "OMNIBASE_INFRA_SAVINGS_KAFKA_BOOTSTRAP_SERVERS": "broker:9092",
}


def test_scrub_drops_every_broker_selector_and_keeps_the_rest() -> None:
    kept = {"PATH": "/usr/bin", "HOME": "/root", "OMNI_HOME": "/x"}
    scrubbed = scrub_broker_environment({**BROKER_ENV, **kept})
    assert scrubbed == kept


def test_a_test_check_does_not_see_the_runtimes_broker_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in BROKER_ENV.items():
        monkeypatch.setenv(key, value)
    check = {
        "check_type": "test_passes",
        "check_value": 'test -z "$KAFKA_SASL_MECHANISM" && test -z "$KAFKA_BOOTSTRAP_SERVERS"',
    }
    ok, message = EvidenceCollector()._run_command_check(check, "OMN-26725")
    assert ok, message


def test_a_lab_work_item_keeps_the_verifiers_broker_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "onex"
    script.write_text(
        '#!/bin/sh\ntest "$KAFKA_SASL_MECHANISM" = SCRAM-SHA-256\n', encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("KAFKA_SASL_MECHANISM", "SCRAM-SHA-256")
    check = {
        "check_type": "test_passes",
        "check_value": "onex lab-work run --repo OmniNode-ai/omnimarket --kind test -- true",
    }
    ok, message = EvidenceCollector()._run_command_check(check, "OMN-26725")
    assert ok, message
