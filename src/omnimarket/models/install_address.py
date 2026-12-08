# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The onex install address, in one place (OMN-25070 0.0.4, item A2).

Every sentence that tells a person to run the installer again uses these. A test
holds the value equal to ``install_url`` in packages/omninode-onex/installer.json
and fails when a second copy of the address appears anywhere in src.
"""

from __future__ import annotations

#: The address the installer is fetched from.
INSTALL_URL = "https://dev.omninode.ai/install.sh"

#: The line a person runs to install onex, or to install it again.
INSTALL_LINE = f"curl -fsSL {INSTALL_URL} | bash"

__all__ = ["INSTALL_LINE", "INSTALL_URL"]
