# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Environment and diagnostics for behavior checks executed by the verifier."""

from __future__ import annotations

import re
from collections.abc import Mapping

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    ModelCommandCheckFailure,
)

_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")

_PYTEST_COUNT = r"\d+ (?:subtests )?[a-z]+"
# The closing count line, with or without its "=" padding.
_PYTEST_SUMMARY = re.compile(
    rf"^=*\s*(?P<counts>no tests ran|{_PYTEST_COUNT}(?:, {_PYTEST_COUNT})*)"
    r" in \d+(?:\.\d+)?s(?: \([^)]*\))?\s*=*$"
)
# The progress row. At -qq pytest prints no count line, only this.
_PYTEST_PROGRESS = re.compile(r"^(?:\S+\.py )?(?P<marks>[.FEsxXR]+)\s+\[\s*\d+%\]$")
_NOT_EXECUTED = frozenset({"skipped", "deselected", "warning", "warnings"})


def pytest_ran_no_test(stdout: str, stderr: str) -> str | None:
    """The line showing a pytest run executed no test, or None (OMN-8474).

    pytest exits 0 when every selected test is skipped. None when the output
    shows any executed test, and when it shows no pytest result at all: only a
    positive reading of "nothing ran" refuses a green exit.
    """
    nothing_ran: str | None = None
    for raw in _ANSI_ESCAPE.sub("", stdout + "\n" + stderr).splitlines():
        line = raw.strip()
        if summary := _PYTEST_SUMMARY.match(line):
            counts = summary.group("counts")
            executed = counts != "no tests ran" and any(
                count.split()[-1] not in _NOT_EXECUTED for count in counts.split(", ")
            )
        elif progress := _PYTEST_PROGRESS.match(line):
            executed = set(progress.group("marks")) != {"s"}
        else:
            continue
        if executed:
            return None
        nothing_ran = line
    return nothing_ran


def scrub_database_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """Tests provision their database; the caller cannot select it implicitly.

    Include libpq's PG* selectors and database URL aliases as well as the
    POSTGRES_* and DSN variables that caused the original host-dependent proof.
    Copy rather than mutating the verifier's own service configuration.
    """
    return {
        key: value
        for key, value in environment.items()
        if not (
            key.upper().startswith(("POSTGRES_", "PG"))
            or "DSN" in key.upper()
            or key.upper()
            in {"DATABASE_URL", "DB_URL", "ONEX_DATABASE_TOPOLOGY_PROFILE"}
            or key.upper().endswith(("_DATABASE_URL", "_DB_URL"))
        )
    }


def scrub_broker_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """A behaviour check builds its own broker settings; it never borrows the verifier's.

    The dev runtime carries its Kafka login (``KAFKA_*`` and the prefixed
    ``*_KAFKA_*`` aliases) in its environment. A product test that reads the broker
    config from the environment saw that login beside its own settings and refused
    the mix, so a test that passes in CI read FAILED under the hosted verifier
    (OMN-26725). Copy rather than mutating the verifier's own configuration.
    """
    return {
        key: value
        for key, value in environment.items()
        if not (
            key.upper().startswith("KAFKA_")
            or "_KAFKA_" in key.upper()
            or "SASL" in key.upper()
        )
    }


def command_failure(
    exit_code: int, stdout: str, stderr: str
) -> ModelCommandCheckFailure:
    """Read pytest's short summary and first error from BOTH output streams.

    These are diagnostics only: the exit code always decides failure, even
    when a runner emits no recognizable test summary or a forged banner.
    """
    lines = _ANSI_ESCAPE.sub("", stdout + "\n" + stderr).splitlines()
    test_ids: list[str] = []
    first_error: str | None = None
    for line in lines:
        match = re.match(r"^(?:FAILED|ERROR)\s+(\S+)", line.strip())
        if match and match.group(1) not in test_ids:
            test_ids.append(match.group(1))
        error = re.match(r"^E\s+(.+)", line)
        if first_error is None and error:
            first_error = error.group(1).strip()
    if first_error is None:
        first_error = next(
            (line.strip() for line in stderr.splitlines() if line.strip()), None
        )
    return ModelCommandCheckFailure(
        exit_code=exit_code,
        failing_test_ids=tuple(test_ids),
        first_error_line=first_error,
    )
