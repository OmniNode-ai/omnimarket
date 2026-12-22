# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render step of an apply: manifest on stdin, rendered manifest on stdout (OMN-28109).

    kubectl kustomize <dir> \\
      | python -m omnimarket.nodes.node_runtime_resources_render_compute.runtime_render --environment lab \\
      | kubectl apply -f -

This reads what the handler is not allowed to: each named node's contract and the settings store's ``runtime_resources``
record, from the store the process's ONEX_SETTINGS_STORE_* inputs declare; with none declared, the contract defaults
stand alone. A declared store that does not answer refuses. A refusal writes nothing to stdout and exits 1.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from importlib import resources
from typing import TYPE_CHECKING

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.models.runtime_resources import (
    ModelNodeResources,
    ModelRuntimeResourcesRenderRequest,
    ModelRuntimeResourcesSettings,
    RuntimeResourcesRefusedError,
)
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
    annotated_node,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "runtime_resources"
_NODE_PACKAGE = "omnimarket.nodes."


def contract_default(module: str) -> ModelNodeResources:
    """The ``runtime_resources`` block of the named node's contract."""
    if (
        not module.startswith(_NODE_PACKAGE)
        or not module[len(_NODE_PACKAGE) :].isidentifier()
    ):
        raise RuntimeResourcesRefusedError(
            f"{module!r} is not a node of {_NODE_PACKAGE}*"
        )
    try:
        text = (
            resources.files(module)
            .joinpath("contract.yaml")
            .read_text(encoding="utf-8")
        )
    except (ModuleNotFoundError, FileNotFoundError):
        raise RuntimeResourcesRefusedError(f"{module}: no node contract") from None
    block = yaml.safe_load(text).get("runtime_resources")
    if block is None:
        raise RuntimeResourcesRefusedError(
            f"{module}: its contract declares no runtime_resources"
        )
    return ModelNodeResources.model_validate(block)


def build_request(
    manifest: str,
    environment: str,
    *,
    environ: Mapping[str, str] | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelRuntimeResourcesRenderRequest:
    """The handler's request for ``manifest``: overrides from the given store, else the one the process's inputs declare, else none."""
    overrides = load_store_setting(
        OVERLAY_ID,
        ModelRuntimeResourcesSettings,
        environ,
        store=store,
        default=ModelRuntimeResourcesSettings({}),
    )
    named = {
        module
        for document in yaml.safe_load_all(manifest)
        if (module := annotated_node(document)) is not None
    }
    return ModelRuntimeResourcesRenderRequest(
        manifest=manifest,
        environment=environment,
        defaults={module: contract_default(module) for module in sorted(named)},
        overrides=overrides,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_render", description=__doc__)
    parser.add_argument(
        "--environment", required=True, help="the store's environment key, such as lab"
    )
    args = parser.parse_args(argv)
    handler = HandlerRuntimeResourcesRender()
    try:
        request = build_request(sys.stdin.read(), args.environment)
        result = handler.handle(request)
    except (
        Exception
    ) as exc:  # a pipe into kubectl apply must receive nothing on any failure
        sys.stderr.write(f"runtime_render: refused: {type(exc).__name__}: {exc}\n")
        return 1
    sys.stdout.write(result.manifest)
    sys.stderr.write(
        f"runtime_render: filled={result.filled} overridden={list(result.overridden)}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
