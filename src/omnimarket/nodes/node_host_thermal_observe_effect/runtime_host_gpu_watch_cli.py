# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Entry of the unit ``host-gpu-watch-systemd`` (OMN-18925): the graphics card watcher, operation ``gpu_watch``.

    python -m omnimarket.nodes.node_host_thermal_observe_effect.runtime_host_gpu_watch_cli --omni-home <root> --state-dir <dir>

``--once`` takes one sample and exits. ``--probe`` exits 0 after one status line without writing a file.
"""

from omnimarket.nodes.node_host_thermal_observe_effect.handlers.handler_host_gpu_watch import (
    run_unit,
)

if __name__ == "__main__":
    raise SystemExit(run_unit())
