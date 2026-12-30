# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The record of who wrote the decisions fits the tree it describes (OMN-28694)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_lane_open_claim_compute.examples.put_body import main as put_body

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_EXAMPLES = Path(__file__).resolve().parent / "examples"
_RECORD: dict[str, Any] = json.loads((_EXAMPLES / "inventory.json").read_text("utf-8"))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _listed_files() -> list[tuple[Path, str]]:
    requests = [
        (_EXAMPLES / name, digest) for name, digest in _RECORD["request_files"].items()
    ]
    generated = [
        (_ROOT / entry["file"], entry["sha256"]) for entry in _RECORD["generated_files"]
    ]
    return requests + generated


@pytest.mark.parametrize(
    ("path", "digest"), _listed_files(), ids=lambda value: getattr(value, "name", "")
)
def test_one_open_claim_per_lane_inventory_digest_fits_its_file(
    path: Path, digest: str
) -> None:
    assert _digest(path) == digest


@pytest.mark.parametrize("body", _RECORD["bodies"], ids=lambda body: body["function"])
def test_one_open_claim_per_lane_inventory_body_is_its_kept_answer(
    body: dict[str, Any], tmp_path: Path
) -> None:
    answer = tmp_path / "answer.txt"
    answer.write_text(body["answer"], "utf-8")
    assert hashlib.sha256(answer.read_bytes()).hexdigest() == body["answer_sha256"]
    assert (
        put_body([str(_ROOT / body["file"]), body["function"], str(answer), "--check"])
        == 0
    )


def test_one_open_claim_per_lane_inventory_names_all_four_bodies() -> None:
    assert sorted(body["function"] for body in _RECORD["bodies"]) == [
        "admit",
        "complete_lane_admission",
        "plan_lane_checks",
        "prepare_lane_history",
    ]
