# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The environment a host unit's process was started with by the host store reader (OMN-27589).

A registry unit that declares ``store_environment`` starts its module through the host store reader, which reads
each declared settings-store key and starts the module with those values in its environment; no file on the host
holds them. This is the one read of that environment for the lab rollout's host commands: the tick takes its store
keys from it, and the apply and check commands hand it to the tools they run (the deploy kubeconfig the port wrote
arrives in it as ``KUBECONFIG``).
"""

from __future__ import annotations

import os


def host_store_environment() -> dict[str, str]:
    """A copy of this process's environment, as the host store reader started it."""
    return dict(os.environ)


__all__: list[str] = ["host_store_environment"]
