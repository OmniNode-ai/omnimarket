# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render step of an apply: manifest on stdin, rendered manifest on stdout (OMN-28109).

    kubectl kustomize <dir> \\
      | python -m omnimarket.nodes.node_runtime_resources_render_compute.runtime_render --environment lab \\
      | kubectl apply -f -

This reads what the handler is not allowed to: each named node's contract and the settings store's ``runtime_resources``
record. A measured memory need without a default limit requires the environment's stored limit.
A refusal writes nothing to stdout and exits 1.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.runtime_resources import (
    ModelNodeResources,
    ModelRuntimeResourcesRenderRequest,
    ModelRuntimeResourcesSettings,
    RuntimeResourcesRefusedError,
)
from omnimarket.nodes.node_runtime_resources_render_compute.handlers.handler_runtime_resources_render import (
    HandlerRuntimeResourcesRender,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "runtime_resources"


def contract_default(module: str) -> ModelNodeResources:
    """The ``runtime_resources`` block of the named node's contract."""
    try:
        block = load_packaged_contract_section(
            HandlerRuntimeResourcesRender.node_name(module), OVERLAY_ID
        )
    except (ModuleNotFoundError, FileNotFoundError):
        raise RuntimeResourcesRefusedError(f"{module}: no node contract") from None
    except KeyError:
        raise RuntimeResourcesRefusedError(
            f"{module}: its contract declares no runtime_resources"
        ) from None
    return ModelNodeResources.model_validate(block)


def build_request(
    manifest: str,
    environment: str,
    *,
    environ: Mapping[str, str] | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelRuntimeResourcesRenderRequest:
    """Read the contracts first so a required limit cannot use an empty overlay."""
    defaults = {
        module: contract_default(module)
        for module in HandlerRuntimeResourcesRender.annotated_modules(manifest)
    }
    required = HandlerRuntimeResourcesRender.required_memory_keys(defaults, environment)
    if required:
        try:
            if store is None and environ is not None:
                store = declared_store_from_inputs(OVERLAY_ID, environ)
                if store is None:
                    raise NodeOverlayError("no settings store is declared")
            overrides = read_limits(OVERLAY_ID, ModelRuntimeResourcesSettings, store)
        except (LimitsUnreadError, NodeOverlayError) as exc:
            # A RootModel alone can only name "root", not the missing container keys.
            raise LimitsUnreadError(
                OVERLAY_ID, required, "required resource limits could not be read"
            ) from exc
    else:
        overrides = load_store_setting(
            OVERLAY_ID,
            ModelRuntimeResourcesSettings,
            environ,
            store=store,
            default=ModelRuntimeResourcesSettings({}),
        )
    return ModelRuntimeResourcesRenderRequest(
        manifest=manifest,
        environment=environment,
        defaults=defaults,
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
        result = handler.handle(build_request(sys.stdin.read(), args.environment))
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
