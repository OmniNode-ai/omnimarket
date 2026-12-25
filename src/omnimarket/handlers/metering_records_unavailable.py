# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The metering readout's refusal when the evidence store cannot be read (moved out of the reader)."""

from __future__ import annotations


class MeteringRecordsUnavailableError(RuntimeError):
    """The local evidence database could not be read.

    Raised rather than returning an empty list, because "no delegation has ever
    run here" and "the evidence store is unreadable" are different answers and
    a metering readout that conflates them reports a confident zero for a
    broken install.

    ``str(error)`` is one plain onex sentence (OMN-26620 amendment 25, AC168). What SQLite
    said, and the database path, are in ``detail``, for ~/.onex/logs/onex.log and never for
    the screen. ``word`` names the sentence in tui_design.yaml.
    """

    def __init__(self, word: str, *, detail: str = "") -> None:
        from omnimarket.handlers.cli_failure import say

        super().__init__(say(word))
        self.word = word
        self.detail = detail


__all__ = ["MeteringRecordsUnavailableError"]
