# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: a command payload goes through the contract's declared handler and models to a result payload.

The handler and both models are resolved from contract.yaml, as the runtime wiring does. The error leg: a command
naming a declared list that is not there raises and returns no empty, healthy-looking result.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

import omnimarket.nodes.node_quiet_job_report_effect as package

pytestmark = pytest.mark.unit


def _run(jobs_file: Path) -> dict[str, Any]:
    contract = yaml.safe_load(
        (Path(package.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    )
    declared = contract["handler"]
    module = importlib.import_module(declared["module"])
    handler = getattr(module, declared["class"])()
    module_name, model_name = declared["input_model"].rsplit(".", 1)
    model = getattr(importlib.import_module(module_name), model_name)
    command = model.model_validate_json(
        json.dumps(
            {
                "correlation_id": str(uuid4()),
                "now": "2026-12-23T23:00:00Z",
                "jobs_file": str(jobs_file),
            }
        )
    )
    result: dict[str, Any] = handler.handle(command).model_dump(mode="json")
    return result


def test_a_command_is_answered_with_the_findings(tmp_path: Path) -> None:
    jobs_file = tmp_path / "jobs.yaml"
    jobs_file.write_text(
        yaml.safe_dump(
            {
                "jobs": [
                    {
                        "name": "job",
                        "expected_interval_s": 60,
                        "quiet_after_s": 60,
                        "record_file": "job.json",
                    }
                ]
            }
        )
    )

    result = _run(jobs_file)

    assert result["findings"] == [
        {
            "job": "job",
            "reasons": ["unreadable-record"],
            "detail": "record not read: FileNotFoundError",
        }
    ]


def test_a_missing_declared_list_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _run(tmp_path / "absent.yaml")
