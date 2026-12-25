"""OMN-26566's lab-work integration proof names its bus lane.

`onex lab-work run` resolves to the shared kafka bus and refuses with "names
no broker" unless the command carries --bus-lane, so a proof item without it
cannot run on a lab host. The local Done gate then reads that item as failed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26566.yaml"
_ITEM = "dod-omn26566-integration-proof-lane"


def _lab_work_commands() -> dict[str, str]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for entry in document["dod_evidence"]:
        for check in entry.get("checks", []):
            if "lab-work run" in str(check.get("check_value", "")):
                found[entry["id"]] = " ".join(str(check["check_value"]).split())
    return found


def test_every_lab_work_proof_names_its_bus_lane() -> None:
    commands = _lab_work_commands()
    assert _ITEM in commands
    for item, command in commands.items():
        assert "--bus-lane dev" in command, item
