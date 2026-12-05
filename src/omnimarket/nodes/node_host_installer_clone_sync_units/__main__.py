# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_host_installer_clone_sync_units < request.json``: run one request."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from omnibase_core.runtime.runtime_local import RuntimeLocal

from omnimarket.nodes.node_host_installer_clone_sync_units.models.model_clone_sync_units import (
    ModelCloneSyncUnitsRequest,
    ModelCloneSyncUnitsResult,
)


def run_request(request: ModelCloneSyncUnitsRequest) -> ModelCloneSyncUnitsResult:
    """Dispatch the typed request through the declared contract and its local event bus."""
    with TemporaryDirectory(prefix="host-clone-sync-unit-") as scratch:
        input_path = Path(scratch) / "request.json"
        input_path.write_text(request.model_dump_json(), encoding="utf-8")
        runtime = RuntimeLocal(
            workflow_path=Path(__file__).with_name("contract.yaml"),
            input_path=input_path,
            state_root=Path(scratch) / "runtime",
            backend_overrides={"event_bus": "inmemory"},
            timeout=600,
        )
        runtime.run()
        if runtime.handler_result is None:
            raise RuntimeError("clone sync installer runtime returned no result")
        return ModelCloneSyncUnitsResult.model_validate(runtime.handler_result)


def main() -> int:
    request = ModelCloneSyncUnitsRequest.model_validate_json(sys.stdin.read())
    result = run_request(request)
    sys.stdout.write(result.model_dump_json(indent=1) + "\n")
    sys.stderr.write(result.stderr)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
