# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime receipts of the dev build, for the closer's proof requests (OMN-26906).

The closer's proof rule holds a merged code ticket until a passing runtime receipt names a
revision containing the merge. The receipts are the dev lane's lab-pass receipts, read through
the reader ``node_merged_running_count_effect`` declares (``SourceLabPassReceipts``: the
lane-health projection, with its address and lane in the ``lab_pass_receipts`` overlay). A
reader that cannot be built or read yields ``None``, never an empty success.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

import yaml

from omnimarket.models.model_merged_running_count import ModelMrcEvidenceRead
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_lab_pass_receipts import (
    build_lab_pass_source,
)

OWN_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"


class ProtocolLabPassEvidence(Protocol):
    def read(self) -> ModelMrcEvidenceRead: ...


class LabPassRuntimeReceipts:
    """Each PASS lab-pass receipt of the declared lane as one runtime receipt at its revision."""

    def __init__(self, source: ProtocolLabPassEvidence | None, cause: str = "") -> None:
        self._source = source
        self.unread_cause = cause

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None:
        if self._source is None:
            return None
        read = self._source.read()
        if read.unread_cause:
            self.unread_cause = read.unread_cause
            return None
        seen: dict[str, ModelRuntimeReceipt] = {}
        for evidence in read.evidence:
            if evidence.merge_sha and evidence.merge_sha not in seen:
                seen[evidence.merge_sha] = ModelRuntimeReceipt(
                    kind=EnumRuntimeReceiptKind.LAB_PASS,
                    passed=True,
                    revision=evidence.merge_sha,
                    host=evidence.source,
                )
        return tuple(seen.values())


def build_runtime_receipts(environ: Mapping[str, str]) -> LabPassRuntimeReceipts:
    """The receipts reader from this node's contract ``runtime.lab_pass`` block and its overlay."""
    declared: dict[str, Any] = yaml.safe_load(OWN_CONTRACT.read_text(encoding="utf-8"))[
        "runtime"
    ]["lab_pass"]
    source, cause = build_lab_pass_source(declared, environ)
    return LabPassRuntimeReceipts(source, cause)
