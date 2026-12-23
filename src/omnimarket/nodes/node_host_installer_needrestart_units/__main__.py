# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_host_installer_needrestart_units < request.json``: run one request."""

import asyncio
import sys
from pathlib import Path

from omnimarket.nodes.node_host_installer_needrestart_units.models.model_needrestart_units import (
    ModelNeedrestartUnitsRequest,
)
from omnimarket.nodes.node_host_installer_needrestart_units.node import (
    NodeHostInstallerNeedrestartUnits,
)
from omnimarket.nodes.node_host_installer_needrestart_units.runtime_needrestart_units import (
    host_wiring,
    installer_container,
)


def main() -> int:
    request = ModelNeedrestartUnitsRequest.model_validate_json(sys.stdin.read())
    container = asyncio.run(installer_container(host_wiring(Path("/"))))
    result = NodeHostInstallerNeedrestartUnits(container).handle(request)
    sys.stdout.write(result.model_dump_json(indent=1) + "\n")
    sys.stderr.write(result.stderr)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
