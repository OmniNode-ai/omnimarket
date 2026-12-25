# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The provisioning ratchet refuses a change whose declared store keys read NOT_FOUND.

Every refusal is paired with a control that must stay green, so the check is
told apart from one that refuses everything. The read command answers one
word, ``FOUND`` or ``NOT_FOUND``, and the check never echoes what it read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.provisioning_probe import (
    check_provisioning,
    main,
    read_cell,
)
from omnimarket.models.model_provisioning_cell import (
    EnumProvisioningAnswer,
    ModelProvisioningRead,
)

pytestmark = pytest.mark.unit


def _contract(*keys: tuple[str, str]) -> dict[str, object]:
    return {
        "ticket_id": "OMN-1",
        "provisioning": [{"key": k, "read_command": c} for k, c in keys],
    }


def _runner(answers: dict[str, ModelProvisioningRead]):
    def run(command: str) -> ModelProvisioningRead:
        return answers[command]

    return run


FOUND = ModelProvisioningRead(exit_code=0, stdout="FOUND\n")
NOT_FOUND = ModelProvisioningRead(exit_code=0, stdout="NOT_FOUND\n")


def test_refuses_key_the_store_answers_not_found() -> None:
    contract = _contract(("pool/token", "read-a"))
    verdict = check_provisioning(contract, _runner({"read-a": NOT_FOUND}))
    assert not verdict.passed
    assert verdict.refused_keys == ("pool/token",)


def test_control_accepts_key_the_store_holds() -> None:
    contract = _contract(("pool/token", "read-a"))
    verdict = check_provisioning(contract, _runner({"read-a": FOUND}))
    assert verdict.passed
    assert verdict.refused_keys == ()


def test_one_missing_key_among_held_keys_refuses_only_that_key() -> None:
    contract = _contract(("a", "read-a"), ("b", "read-b"))
    verdict = check_provisioning(
        contract, _runner({"read-a": FOUND, "read-b": NOT_FOUND})
    )
    assert not verdict.passed
    assert verdict.refused_keys == ("b",)


def test_unreadable_answer_refuses_because_presence_is_not_proven() -> None:
    contract = _contract(("a", "read-a"))
    broken = ModelProvisioningRead(exit_code=1, stdout="")
    verdict = check_provisioning(contract, _runner({"read-a": broken}))
    assert not verdict.passed
    assert verdict.keys[0].answer is EnumProvisioningAnswer.UNREADABLE


def test_a_command_that_prints_a_value_is_unreadable_and_never_echoed() -> None:
    contract = _contract(("a", "read-a"))
    leaky = ModelProvisioningRead(exit_code=0, stdout="s3cr3t-value\n")
    verdict = check_provisioning(contract, _runner({"read-a": leaky}))
    assert not verdict.passed
    assert "s3cr3t-value" not in verdict.model_dump_json()


def test_change_declaring_no_keys_passes_without_running_a_read() -> None:
    def never(command: str) -> ModelProvisioningRead:
        raise AssertionError("no read may run for a change with no provisioning")

    assert check_provisioning({"ticket_id": "OMN-1"}, never).passed
    assert check_provisioning({"ticket_id": "OMN-1", "provisioning": []}, never).passed


def test_malformed_cell_is_refused_not_skipped() -> None:
    bad = {"ticket_id": "OMN-1", "provisioning": [{"key": "a"}]}
    with pytest.raises(ValueError, match="exactly"):
        read_cell(bad)


def _write(tmp_path: Path, command: str) -> str:
    path = tmp_path / "OMN-1.yaml"
    path.write_text(
        f'ticket_id: OMN-1\nprovisioning:\n  - key: pool/token\n    read_command: "{command}"\n'
    )
    return str(path)


def test_main_refuses_a_real_read_that_answers_not_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([_write(tmp_path, "echo NOT_FOUND")]) == 1
    assert "pool/token is not provisioned" in capsys.readouterr().err


def test_main_control_passes_a_real_read_that_answers_found(tmp_path: Path) -> None:
    assert main([_write(tmp_path, "echo FOUND")]) == 0


def test_main_refuses_a_command_that_cannot_run(tmp_path: Path) -> None:
    assert main([_write(tmp_path, "no-such-binary-omn27465")]) == 1
