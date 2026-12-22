# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit whose live limits are not the ones its merged unit file declares is drift (OMN-28045).

On 2026-12-22 a lab host ran its runner pool at MemoryHigh=20G twelve hours after 36G merged. The jobs held 19.8 GB of
it, so the pool re-read 2.2 GB/s of file pages from disk and every job on the host waited, while every runner read as up.
"""

import subprocess
from pathlib import Path

import pytest

from omnimarket.handlers.handler_host_shell import measure_script, parse_measurement
from omnimarket.models.model_host_profile import (
    EnumDriftKind,
    ModelHostDriftCheckRequest,
    ModelHostDriftCheckResult,
    ModelHostProfile,
    ModelProfileLimitUnit,
)
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from tests.unit.nodes.node_host_drift_check_effect.test_host_drift_check import (
    FakeMeasurement,
    load_host,
    matching,
)

UNIT = "runners.slice"
GIB = 1024**3
MERGED = "MemoryHigh=36G\nMemoryMax=40G\nMemorySwapMax=0\nCPUWeight=25\n"


def _profile() -> ModelHostProfile:
    return load_host("host-a").model_copy(
        update={
            "limit_units": (
                ModelProfileLimitUnit(
                    unit=UNIT, declared_path="$OMNI_HOME/infra/runners.slice"
                ),
            )
        }
    )


def _rows(tag: str, text: str) -> str:
    return "".join(f"{tag}\t{UNIT}\t{line}\n" for line in text.splitlines())


def _check(output: str) -> ModelHostDriftCheckResult:
    profile = _profile()
    seen = parse_measurement(profile, output)
    measured = matching(profile).model_copy(
        update={
            "declared_limits": seen.declared_limits,
            "live_limits": seen.live_limits,
            "errors": seen.errors,
        }
    )
    return HandlerHostDriftCheck(FakeMeasurement(measured)).handle(
        ModelHostDriftCheckRequest(profile=profile)
    )


def _live(high: int, maximum: int) -> str:
    return f"MemoryHigh={high * GIB}\nMemoryMax={maximum * GIB}\nMemorySwapMax=0\nCPUWeight=25\n"


def test_unit_limits_merged_and_not_installed_are_drift() -> None:
    result = _check(_rows("D", MERGED) + _rows("M", _live(20, 24)))
    assert result.ok is False
    assert [(f.kind, f.subject) for f in result.findings] == [
        (
            EnumDriftKind.UNIT_LIMIT_DIFFERS,
            f"{UNIT} MemoryHigh: live {20 * GIB}, declared {36 * GIB}",
        ),
        (
            EnumDriftKind.UNIT_LIMIT_DIFFERS,
            f"{UNIT} MemoryMax: live {24 * GIB}, declared {40 * GIB}",
        ),
    ]


def test_unit_limits_as_merged_are_in_sync() -> None:
    assert _check(_rows("D", MERGED) + _rows("M", _live(36, 40))).ok is True


def test_unit_limits_the_host_does_not_report_are_drift() -> None:
    result = _check(_rows("D", MERGED) + _rows("M", "CPUWeight=25\n"))
    assert [f.subject.split(":")[0] for f in result.findings] == [
        f"{UNIT} MemoryHigh",
        f"{UNIT} MemoryMax",
        f"{UNIT} MemorySwapMax",
    ]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        (MERGED, {"MemoryHigh", "MemoryMax", "MemorySwapMax", "CPUWeight"}),
        (
            "# MemoryHigh=20G was the former value\n[Slice]\nMemoryAccounting=yes\n",
            None,
        ),
        (None, None),
    ],
)
def test_the_unit_limits_script_reads_the_file_or_says_it_could_not(
    tmp_path: Path, declared: str | None, expected: set[str] | None
) -> None:
    """The real script lines under bash, with a systemctl that answers for the host."""
    unit_file = tmp_path / "infra" / "runners.slice"
    unit_file.parent.mkdir()
    if declared is not None:
        unit_file.write_text(declared, encoding="utf-8")
    fake = tmp_path / "bin" / "systemctl"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\nprintf 'MemoryHigh={20 * GIB}\\n'\n", encoding="utf-8")
    fake.chmod(0o755)
    profile = _profile().model_copy(update={"registry_root": str(tmp_path)})
    script = "set -euo pipefail\n" + "\n".join(
        line for line in measure_script(profile).splitlines() if UNIT in line
    )
    done = subprocess.run(
        ["bash", "-c", script],
        env={"PATH": f"{fake.parent}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    seen = parse_measurement(profile, done.stdout)
    assert seen.live_limits == {UNIT: {"MemoryHigh": str(20 * GIB)}}
    if expected is None:
        assert seen.declared_limits == {}
        assert seen.errors == (f"{UNIT} declared limits unreadable",)
    else:
        assert set(seen.declared_limits[UNIT]) == expected
        assert seen.declared_limits[UNIT]["MemoryHigh"] == str(36 * GIB)
        assert seen.errors == ()


def test_a_host_that_declares_no_limit_unit_reads_none() -> None:
    assert "systemctl show" not in measure_script(load_host("host-a"))
