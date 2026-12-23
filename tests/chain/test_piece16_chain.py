# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Piece 16 golden and error chain tests, at the path the ticket's falsifiers name (OMN-22982).

The tests are written once, in ``tests/chains/piece16/test_piece16_chain.py``; the contracts that
already name that file keep passing. This module collects the same tests under ``tests/chain/`` so
``pytest tests/chain/test_piece16_chain.py`` and its ``-k mutation`` selection run them.
"""

from __future__ import annotations

from tests.chains.piece16 import test_piece16_chain as _piece16_chain

globals().update(
    {
        name: value
        for name, value in vars(_piece16_chain).items()
        if not name.startswith("__")
    }
)
