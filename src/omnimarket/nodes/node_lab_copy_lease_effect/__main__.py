# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the lab copy lease command line as a module (python -m ...)."""

from __future__ import annotations

from omnimarket.nodes.node_lab_copy_lease_effect.runtime_lab_copy_lease import main

if __name__ == "__main__":
    raise SystemExit(main())
