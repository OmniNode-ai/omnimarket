# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Provisioning ratchet: refuse a change whose declared store keys read NOT_FOUND (OMN-27465).

A change contract may carry ``provisioning:``, a list of ``{key, read_command}``.
The read command answers exactly ``FOUND`` or ``NOT_FOUND`` on its first output
line and never prints the value. This check runs each read through an injected
runner and refuses unless every key answers ``FOUND``. An answer that is neither
is UNREADABLE and refuses too: a read that cannot prove presence is not a pass.
The output of a read is classified and dropped, never kept or echoed.

Exit codes of ``main``: 0 every declared key FOUND (or none declared), 1 refused.
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import yaml

from omnimarket.models.model_provisioning_cell import (
    EnumProvisioningAnswer,
    ModelProvisioningKey,
    ModelProvisioningRead,
    ModelProvisioningVerdict,
)

_READ_TIMEOUT_SECONDS = 60


def read_cell(contract: Mapping[str, object]) -> tuple[ModelProvisioningKey, ...]:
    """The contract's declared keys; absent or empty is no keys, malformed raises."""
    cell = contract.get("provisioning")
    if not cell:
        return ()
    if not isinstance(cell, list):
        raise ValueError("provisioning must be a list of {key, read_command}")
    keys: list[ModelProvisioningKey] = []
    for entry in cell:
        if not isinstance(entry, dict) or set(entry) != {"key", "read_command"}:
            raise ValueError("each provisioning entry is exactly {key, read_command}")
        keys.append(
            ModelProvisioningKey(key=entry["key"], read_command=entry["read_command"])
        )
    return tuple(keys)


def classify(read: ModelProvisioningRead) -> EnumProvisioningAnswer:
    lines = read.stdout.strip().splitlines()
    word = lines[0].strip() if len(lines) == 1 else ""
    if read.exit_code == 0 and word == EnumProvisioningAnswer.FOUND:
        return EnumProvisioningAnswer.FOUND
    if read.exit_code == 0 and word == EnumProvisioningAnswer.NOT_FOUND:
        return EnumProvisioningAnswer.NOT_FOUND
    return EnumProvisioningAnswer.UNREADABLE


def check_provisioning(
    contract: Mapping[str, object],
    runner: Callable[[str], ModelProvisioningRead],
) -> ModelProvisioningVerdict:
    answered = tuple(
        k.model_copy(update={"answer": classify(runner(k.read_command))})
        for k in read_cell(contract)
    )
    return ModelProvisioningVerdict(keys=answered)


def run_read_command(command: str) -> ModelProvisioningRead:
    """Run one read command on this host. A failure to run is a failed read."""
    try:
        done = subprocess.run(
            shlex.split(command),
            capture_output=True,
            text=True,
            timeout=_READ_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ModelProvisioningRead(exit_code=127)
    return ModelProvisioningRead(exit_code=done.returncode, stdout=done.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    refused = 0
    for name in list(sys.argv[1:] if argv is None else argv):
        document = yaml.safe_load(Path(name).read_text(encoding="utf-8")) or {}
        verdict = check_provisioning(document, run_read_command)
        for key in verdict.refused_keys:
            sys.stderr.write(f"{name}: store key {key} is not provisioned\n")
            refused = 1
    return refused


if __name__ == "__main__":
    raise SystemExit(main())
