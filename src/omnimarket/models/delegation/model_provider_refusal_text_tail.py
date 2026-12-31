# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: how a refused call's provider words cross the delegation bus."""

from __future__ import annotations

#: Ends the call step's error string, since only a string can carry the provider's
#: words to the orchestrator, which takes them off before anything reads the string.
PROVIDER_REFUSAL_TEXT_TAIL = " | provider_refusal_text="

__all__ = ["PROVIDER_REFUSAL_TEXT_TAIL"]
