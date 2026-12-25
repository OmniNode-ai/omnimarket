# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The leading characters of a known provider key (moved out of the secret command)."""

from __future__ import annotations

#: The leading characters a key for a known provider starts with. Checked only
#: on the terminal prompt, where a mistyped or mis-pasted value is the failure;
#: a piped value is a script's choice and is stored as given. A provider absent
#: here has no documented fixed prefix, so nothing is checked for it.
KNOWN_KEY_PREFIXES: dict[str, str] = {
    "openrouter": "sk-or-v1-",
    "anthropic": "sk-ant-",
}


__all__ = ["KNOWN_KEY_PREFIXES"]
