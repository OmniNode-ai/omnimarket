# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_onex_release_parts_effect.runtime_onex_release_parts`` (OMN-26620 AC238).

The release run's only way in to the node::

    write --folder <where the files are loaded>
    check-wheel <dist>
    try <dist> [--parts-folder <what write loaded>]

Exit 0 when the step holds. Exit 1 with the reason on stderr, so nothing is released.
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from packaging.requirements import InvalidRequirement

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.nodes.node_onex_release_parts_effect.handlers.handler_onex_release_parts_check_wheel import (
    HandlerOnexReleasePartsCheckWheel,
)
from omnimarket.nodes.node_onex_release_parts_effect.handlers.handler_onex_release_parts_write import (
    HandlerOnexReleasePartsWrite,
)
from omnimarket.nodes.node_onex_release_parts_effect.handlers.handler_onex_release_try import (
    HandlerOnexReleaseTry,
)
from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    BOUNDS,
    ReleaseRefusedError,
    one_line,
)
from omnimarket.nodes.node_onex_release_parts_effect.models.model_onex_release_parts import (
    ModelOnexPartsCheckWheelRequest,
    ModelOnexPartsWriteRequest,
    ModelOnexReleaseTryRequest,
)

#: The checkout that the release run builds from.
REPOSITORY = Path(__file__).resolve().parents[4]
PACKAGE_DIR = REPOSITORY / "packages/omninode-onex"
NOTES = Path(__file__).resolve().parents[1] / "node_onex_setup_effect/tui_design.yaml"


def release_container() -> ModelONEXContainer:
    """The three handlers of this node, bound where the release run begins."""
    container = ModelONEXContainer()

    async def bind() -> None:
        registry = container.service_registry
        for interface in (
            HandlerOnexReleasePartsWrite,
            HandlerOnexReleasePartsCheckWheel,
            HandlerOnexReleaseTry,
        ):
            await registry.register_instance(interface=interface, instance=interface())

    asyncio.run(bind())
    return container


def _say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    pypi = f"{service_endpoint_url('pypi.base_url')}/pypi"
    parser = argparse.ArgumentParser(description="The list of the parts of onex.")
    steps = parser.add_subparsers(dest="step", required=True)
    write = steps.add_parser("write", help="write the list of the parts")
    write.add_argument(
        "--folder", type=Path, required=True, help="where the files are loaded"
    )
    write.add_argument("--index-url", default=pypi)
    write.add_argument("--notes", type=Path, default=NOTES)
    check = steps.add_parser("check-wheel", help="the wheel holds the written list")
    check.add_argument("dist", type=Path)
    for step in (write, check):
        step.add_argument("--package-dir", type=Path, default=PACKAGE_DIR)
    tried = steps.add_parser("try", help="install and update to the new release")
    tried.add_argument("dist", type=Path)
    tried.add_argument("--index-url", default=pypi)
    tried.add_argument("--parts-folder", type=Path)
    tried.add_argument("--time-limit", type=float, default=BOUNDS["command_seconds"])
    tried.add_argument("--work", type=Path, help="kept; by default a folder that goes")
    return parser.parse_args(argv)


def _list_step(args: argparse.Namespace, bound: ModelONEXContainer) -> int:
    try:
        if args.step == "check-wheel":
            checked = ModelOnexPartsCheckWheelRequest(
                package_dir=args.package_dir, dist=args.dist
            )
            look = bound.get_service(HandlerOnexReleasePartsCheckWheel)
            _say(look.handle(checked).text)
        else:
            written = ModelOnexPartsWriteRequest(
                package_dir=args.package_dir,
                folder=args.folder,
                index_url=args.index_url,
                notes=args.notes,
            )
            write = bound.get_service(HandlerOnexReleasePartsWrite)
            _say(write.handle(written).text)
    except (
        ReleaseRefusedError,
        OSError,
        KeyError,
        ValueError,
        InvalidRequirement,
        subprocess.TimeoutExpired,
    ) as error:
        said = str(error) if isinstance(error, ReleaseRefusedError) else repr(error)
        sys.stderr.write(f"{one_line(said)}\n")
        return 1
    return 0


def _try_step(args: argparse.Namespace, bound: ModelONEXContainer) -> int:
    try:
        request = ModelOnexReleaseTryRequest(
            dist=args.dist,
            index_url=args.index_url,
            parts_folder=args.parts_folder,
            time_limit=args.time_limit,
            work=args.work,
        )
        attempt = bound.get_service(HandlerOnexReleaseTry)
        _say(attempt.handle(request, tell=_say).text)
    except (ReleaseRefusedError, OSError, KeyError, ValueError) as error:
        said = str(error) if isinstance(error, ReleaseRefusedError) else repr(error)
        sys.stderr.write(f"{said}\n")
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    step = _try_step if args.step == "try" else _list_step
    return step(args, release_container())


if __name__ == "__main__":
    sys.exit(main())
