# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-declared ``state_io`` codec of node_function_generation_reducer (OMN-28423).

The runtime loads the row before ``handle``, then calls :meth:`StateIoCodec.flush` for the
row the handler staged and writes it under its own compare-and-set; a lost race runs the
handler again against the winning row. Exemplar: the codec of node_lab_fill_unit_reducer.
"""

from __future__ import annotations

from omnimarket.models.function_generation import ModelGenerationRow

_STAGED: dict[str, str] = {}


def stage_row(row: ModelGenerationRow) -> None:
    """Hold the row the handler decided until the runtime takes it."""
    _STAGED[row.job_key] = row.model_dump_json()


class StateIoCodec:
    """encode, decode and the post-handle flush bridge."""

    def encode(self, state: ModelGenerationRow) -> bytes:
        return state.model_dump_json().encode("utf-8")

    def decode(self, raw: bytes | str) -> ModelGenerationRow:
        return ModelGenerationRow.model_validate_json(raw)

    def flush(self, cid: str) -> str | None:
        """The row the handler staged for ``cid`` this dispatch, or None."""
        return _STAGED.pop(cid, None)


__all__: list[str] = ["StateIoCodec", "stage_row"]
