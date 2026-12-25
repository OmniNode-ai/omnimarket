"""OMN-26566's lab-work integration proof binds its workspace root.

`onex lab-work run` reads the lane declaration from a workspace root, bound to
$OMNIBASE_PATH. The runtime Done verifier does not set that variable, so a proof
item without --omnibase-path refuses with "no workspace root set".
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26566.yaml"


def _lab_work_commands() -> dict[str, str]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for entry in document["dod_evidence"]:
        for check in entry.get("checks", []):
            if "lab-work run" in str(check.get("check_value", "")):
                found[entry["id"]] = " ".join(str(check["check_value"]).split())
    return found


def test_every_lab_work_proof_passes_its_workspace_root() -> None:
    commands = _lab_work_commands()
    assert commands
    for item, command in commands.items():
        assert '--omnibase-path "$PWD"' in command, item
