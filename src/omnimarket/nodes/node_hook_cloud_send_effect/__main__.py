# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook cloud sender by hand (OMN-27000): ``python -m omnimarket.nodes.node_hook_cloud_send_effect``.

``once`` runs one drain cycle with the store's settings and prints its outcome; ``status`` prints the
spool depth, whether the spool accepts, the parked count and the last cycle recorded. The resident
sender is the registry unit ``hook-cloud-send`` (``runtime_hook_cloud_send_tick``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
    default_spool_dir,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
    bootstrap_file_document,
    live_store_document,
)
from omnimarket.nodes.node_hook_cloud_send_effect.models.model_hook_cloud_send import (
    EnumHookCloudSendState,
)
from omnimarket.nodes.node_hook_cloud_send_effect.runtime_hook_cloud_send_tick import (
    STATUS_FILENAME,
    build,
    emit,
    write_status,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_hook_cloud_send_effect")
    parser.add_argument("command", choices=("once", "status"))
    parser.add_argument("--spool-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    spool_dir = args.spool_dir or default_spool_dir(os.environ)
    if args.command == "status":
        spool = CloudSpool(spool_dir)
        status_path = spool_dir / STATUS_FILENAME
        last = (
            json.loads(status_path.read_text(encoding="utf-8"))
            if status_path.exists()
            else None
        )
        parked = len(list(spool.parked_dir.glob("*.json")))
        parked -= len(list(spool.parked_dir.glob("*.reason.json")))
        status = {
            "spool": str(spool_dir),
            "accepting": spool.accepting(),
            "depth": spool.depth(),
            "parked": parked,
            "last": last,
        }
        sys.stdout.write(json.dumps(status, sort_keys=True) + "\n")
        return 0
    spool, handler = build(spool_dir)
    source = HookCloudSettingsSource(live_store_document, bootstrap_file_document)
    current = source.read()
    outcome = handler.drain_once(current)
    write_status(spool, current, source.source, outcome)
    emit(outcome)
    return 0 if outcome.state is not EnumHookCloudSendState.RETRY else 1


if __name__ == "__main__":
    sys.exit(main())
