# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line entry and composition root of the node shape ratchet (OMN-27106).

``python -m omnimarket.nodes.node_shape_ratchet_effect.runtime_shape_ratchet check --root . [--base-list-dir DIR]``
judges the node packages against the committed lists; ``write-lists`` creates a missing list and afterwards only
removes entries, which is how a mended node leaves its list. Exit 0 when every list holds, 1 when one does not.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import cast

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.container.model_registry_config import (
    create_default_registry_config,
)
from omnibase_core.nodes.node_finding_baseline_check_effect.handler_finding_baseline import (
    HandlerFindingBaseline,
)
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_shape_ratchet_effect.handlers.handler_shape_ratchet import (
    HandlerShapeRatchet,
)
from omnimarket.nodes.node_shape_ratchet_effect.models import (
    ModelShapeRatchetPolicy,
    ModelShapeRatchetRequest,
)
from omnimarket.nodes.node_shape_ratchet_effect.overlay import load_policy
from omnimarket.protocols.protocol_finding_baseline_compare import (
    ProtocolFindingBaselineCompare,
)

_COMPARE = cast("type[ProtocolFindingBaselineCompare]", ProtocolFindingBaselineCompare)


def build_container() -> ModelONEXContainer:
    """Register the list comparison and the node's handler; nothing is built at a call site."""
    container = ModelONEXContainer(enable_service_registry=False)
    registry = container.initialize_service_registry(
        create_default_registry_config().model_copy(
            update={"lazy_loading_enabled": False}
        )
    )
    run_coro_sync(registry.register_instance(ModelShapeRatchetPolicy, load_policy()))
    run_coro_sync(registry.register_instance(_COMPARE, HandlerFindingBaseline()))
    run_coro_sync(
        registry.register_instance(HandlerShapeRatchet, HandlerShapeRatchet(container))
    )
    return container


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node-shape-ratchet")
    parser.add_argument("command", choices=("check", "write-lists"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--base-list-dir", default=None)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    verdict = (
        build_container()
        .get_service(HandlerShapeRatchet)
        .handle(
            ModelShapeRatchetRequest(
                root=args.root,
                base_list_dir=args.base_list_dir,
                write_lists=args.command == "write-lists",
            )
        )
    )
    for error in verdict.errors:
        _say(f"cannot judge: {error}")
    for judged in verdict.lists:
        for entry in judged.new:
            _say(f"new break of {judged.rule}: {entry}")
        for entry in judged.stale:
            _say(f"gone, remove it from the {judged.rule} list (write-lists): {entry}")
        for entry in judged.raised:
            _say(f"{judged.rule} list holds an entry the merge base does not: {entry}")
        _say(f"{judged.rule}: {judged.found} found, {judged.listed} listed")
    _say(f"node-shape-ratchet: {verdict.files_read} modules read, ok={verdict.ok}")
    return 0 if verdict.ok else 1


if __name__ == "__main__":
    sys.exit(main())
