# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI entrypoint of the installed-wheel import check (OMN-27052).

    python -m omnimarket.nodes.node_installed_wheel_import_check_effect.runtime_installed_wheel_import_check \\
        --root <repo checkout> --wheel <built .whl> --venv-python <clean venv>/bin/python

Gathers through the effect handler, decides through the compute handler, prints one
line per finding and exits 0 only when nothing failed.
"""

import argparse
import sys
from typing import Final

from omnimarket.nodes.node_installed_wheel_import_check_compute.handlers.handler_installed_wheel_import_check import (
    HandlerInstalledWheelImportCheck,
)
from omnimarket.nodes.node_installed_wheel_import_check_effect.handlers.handler_installed_wheel_import_gather import (
    HandlerInstalledWheelImportGather,
)
from omnimarket.nodes.node_installed_wheel_import_check_effect.models import (
    ModelInstalledWheelImportGatherRequest,
)

__all__ = ["main"]

_FAILED: Final[int] = 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--wheel", required=True)
    parser.add_argument("--venv-python", required=True)
    args = parser.parse_args(argv)
    facts = HandlerInstalledWheelImportGather().handle(
        ModelInstalledWheelImportGatherRequest(
            root=args.root, wheel=args.wheel, venv_python=args.venv_python
        )
    )
    result = HandlerInstalledWheelImportCheck().handle(facts)
    for finding in result.findings:
        level = "error" if finding.blocking else "warning"
        sys.stdout.write(
            f"::{level}::[{finding.rule}] {finding.location}: {finding.message}\n"
        )
    blocking = sum(1 for f in result.findings if f.blocking)
    sys.stdout.write(
        f"installed-wheel imports: {result.modules_checked} modules, "
        f"{blocking} blocking findings, {len(result.findings) - blocking} warnings\n"
    )
    return 0 if result.passed else _FAILED


if __name__ == "__main__":
    sys.exit(main())
