# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The chat messages one delegation attempt sends (OMN-26640).

It moved here from ``port_local_delegation_dispatch`` with OMN-28794, which
keeps the port file's logic within the architecture ratchet while the shrink
path's recombined answer stops carrying a raw record there.
"""

from __future__ import annotations


class HandlerChatMessages:
    """The system turn when there is one, then the user turn."""

    def handle(self, system_prompt: str | None, prompt: str) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return messages
