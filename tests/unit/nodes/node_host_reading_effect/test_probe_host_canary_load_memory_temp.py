# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host canary row carries each pooled host's load, available memory and temperature (OMN-21718).

A pooled host that drops off the network leaves nothing off that host saying what its load, memory or
temperature were. The canary's typed result now carries ``load1``, ``mem_available_gb`` and
``max_temp_c``; the typed reading and the row carry them as ``load1``, ``mem_avail_gb`` and
``max_temp_c`` per host. A host that reports none says ``none``, never zero.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.models.model_host_reading import EnumCanaryEnding, ModelCanaryRun
from omnimarket.nodes.node_host_reading_effect.handlers.probe_host_canary import (
    classify,
)
from tests.nodes.node_host_reading_effect.host_reading_support import overlay
from tests.unit.nodes.node_host_reading_effect.test_probe_host_canary import (
    POOLED,
    CanaryWorld,
    _read,
)

pytestmark = pytest.mark.unit

NONCE = "n-1"
WRAPPER_END = "EXAMPLE-WRAPPER-END"


def _run(body: dict[str, object]) -> ModelCanaryRun:
    settings = overlay().canary
    assert settings is not None
    line = f"{settings.result_marker} {json.dumps({'nonce': NONCE, **body})}\n"
    return ModelCanaryRun(
        exit_code=0,
        stdout=line + f"{settings.wrapper_end_marker}\n",
        stderr="lab-run: h-a: admitted (h-a:cores=8,slots=4)\n",
    )


def test_classify_carries_the_three_readings_of_a_typed_host() -> None:
    settings = overlay().canary
    assert settings is not None
    reading = classify(
        settings,
        "h-a",
        NONCE,
        _run(
            {
                "free_disk_gb": 50.0,
                "load1": 1.25,
                "mem_available_gb": 31.5,
                "max_temp_c": 61.0,
            }
        ),
    )
    assert reading.ending is EnumCanaryEnding.TYPED
    assert reading.load1 == 1.25
    assert reading.mem_avail_gb == 31.5
    assert reading.max_temp_c == 61.0


def test_classify_reads_none_for_a_reading_the_host_did_not_give_never_zero() -> None:
    settings = overlay().canary
    assert settings is not None
    reading = classify(
        settings,
        "h-a",
        NONCE,
        _run(
            {
                "free_disk_gb": 50.0,
                "load1": 0.0,
                "mem_available_gb": None,
                "max_temp_c": None,
            }
        ),
    )
    assert reading.ending is EnumCanaryEnding.TYPED
    # a measured load of zero is a reading; an absent one is none
    assert reading.load1 == 0.0
    assert reading.mem_avail_gb is None
    assert reading.max_temp_c is None


def test_classify_of_an_older_canary_result_without_the_keys_reads_none() -> None:
    settings = overlay().canary
    assert settings is not None
    reading = classify(settings, "h-a", NONCE, _run({"free_disk_gb": 50.0}))
    assert reading.ending is EnumCanaryEnding.TYPED
    assert reading.load1 is None
    assert reading.mem_avail_gb is None
    assert reading.max_temp_c is None


def test_a_host_that_did_not_end_typed_carries_no_readings() -> None:
    settings = overlay().canary
    assert settings is not None
    run = ModelCanaryRun(exit_code=-9, stderr="lab-run: h-a: admitted (h-a:slots=4)\n")
    reading = classify(settings, "h-a", NONCE, run)
    assert reading.load1 is None
    assert reading.mem_avail_gb is None
    assert reading.max_temp_c is None


def test_the_row_names_every_pooled_host_in_each_of_the_three_cells() -> None:
    # The real backend runs CANARY_SOURCE for real on this machine through a shell route.
    cells = _read(CanaryWorld("real"))[2]
    for cell in ("load1", "mem_avail_gb", "max_temp_c"):
        assert cell in cells, cells
        entries = dict(item.split(":", 1) for item in cells[cell].split(","))
        assert set(entries) == set(POOLED), (cell, cells[cell])
    for host in POOLED:
        # load and memory are real numbers on a Linux host; a temperature may be none, never 0
        assert float(cells_value(cells, "load1", host)) >= 0
        assert float(cells_value(cells, "mem_avail_gb", host)) > 0
        temp = cells_value(cells, "max_temp_c", host)
        assert temp == "none" or float(temp) > 0


def cells_value(cells: dict[str, str], cell: str, host: str) -> str:
    return dict(item.split(":", 1) for item in cells[cell].split(","))[host]


def test_the_row_says_none_for_a_host_that_gave_no_reading() -> None:
    # The in-memory backend's typed answer carries no reading keys: every cell says none per host.
    cells = _read(CanaryWorld("memory"))[2]
    for cell in ("load1", "mem_avail_gb", "max_temp_c"):
        assert cells[cell] == ",".join(f"{host}:none" for host in POOLED), cells
