# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door refuses a line whose step reads the dev runtime from the Docker dev copy (OMN-27827)."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import patch

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)

pytestmark = pytest.mark.unit

#: The step the reading lines carried, as recorded on the ticket.
RECORDED_STEP = (
    "read one run line of the change in the dev runtime logs on the omni-201 dev runtime "
    "(reach it by its address, because lab hosts do not resolve the name omni-201)"
)
#: A placeholder for the deployment's own reader: no cluster configuration lives in this repository.
READER = "example-kubectl -n example-namespace"


def _line(step: str) -> str:
    brief = f"kind: analysis\\nRead at: 2026-12-22T09:00:00Z\\n{step}"
    return "\t".join(("q-read", "OMN-12345", "omnimarket", "h", "-", brief, "sonnet"))


def _door(step: str) -> str:
    """What queue-load refuses a read-only line with ``step`` for, empty when it keeps the line."""
    kept, refused = split_lines(_line(step), require_read_at=True)
    assert bool(kept) != bool(refused)
    return "".join(r.reason for r in refused)


@pytest.mark.parametrize(
    "step",
    [
        RECORDED_STEP,
        "run docker logs --since 90m omninode-runtime and quote one line",
        "docker exec -it omninode-runtime env",
        "docker inspect omninode-runtime-effects",
        "read the dev runtime on omni-201",
    ],
)
def test_dev_runtime_docker_refused(step: str) -> None:
    reason = _door(step)
    assert "DEV-RUNTIME-DOCKER: line 3 " in reason


def test_dev_runtime_docker_refused_names_the_matched_text() -> None:
    reason = _door("then docker logs omninode-runtime | tail")
    assert "(docker logs omninode-runtime)" in reason


@pytest.mark.parametrize(
    "step",
    [
        f"{READER} logs deploy/omninode-runtime --since=90m",
        f"> {RECORDED_STEP}",
        f"```\\n{RECORDED_STEP}\\n```",
        "Evidence: docker logs omninode-runtime showed no line",
        "- Evidence: the omni-201 dev runtime logs were read at 02:40Z",
        "docker logs other-container",
    ],
)
def test_dev_runtime_k8s_read_places(step: str) -> None:
    assert _door(step) == ""


def _queue_load(
    tmp_path: Path, store: InMemoryFloorStateStore, verb: str, text: str
) -> int:
    source = tmp_path / f"{verb}.txt"
    source.write_text(text, encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for name in fill.VERBS:
        fill.add_arguments(sub.add_parser(name), name)
    argv = [verb, "--file", str(source), "--registry-root", str(tmp_path)]
    return fill.run_verb(
        parser.parse_args(argv),
        store=store,
        environ={},
        placement_check=lambda _line: pytest.fail(
            "The queue must reject a Docker dev read before calling placement"
        ),
    )


def test_dev_runtime_refusal_names_fix_from_the_queue_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    settings = (
        '{"max_running_lanes": 1, "runner": "/runner.py", "place_flags": ["--p"], '
        f'"secret_folder": "/folder", "secret_names": [], "dev_runtime_read_prefix": "{READER}"}}'
    )
    assert _queue_load(tmp_path, store, "queue-settings", settings) == 0
    capsys.readouterr()
    with patch.object(fill, "refusal_appender") as appender:
        assert (
            _queue_load(tmp_path, store, "queue-load", _line(RECORDED_STEP))
            == fill.EXIT_LINE_REFUSED
        )
    appender.return_value.assert_called_once()
    lane, ticket, reason = appender.return_value.call_args.args
    assert (lane, ticket) == ("q-read", "OMN-12345")
    assert READER in reason
    said = capsys.readouterr()
    assert f"`{READER} logs deploy/omninode-runtime --since=<window>`" in (
        said.out + said.err
    )


def test_dev_runtime_refusal_names_fix_shape_and_setting_when_unset() -> None:
    reason = _door(RECORDED_STEP)
    assert "logs deploy/omninode-runtime --since=<window>`" in reason
    assert "dev_runtime_read_prefix" in reason
