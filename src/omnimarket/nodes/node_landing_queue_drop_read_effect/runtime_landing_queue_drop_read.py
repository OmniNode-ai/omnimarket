# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one queue drop read: a request on stdin, the filled live reads on stdout (OMN-27679).

The reads go to GitHub as the reader App the contract's ``github_identity`` block declares.
"""

from __future__ import annotations

import sys
from importlib import resources
from typing import TextIO, cast

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.resolution.resolver_handler import resolve_handler

from omnimarket.github_landing.github_landing_transport import (
    UrllibGithubLandingTransport,
)
from omnimarket.handlers.github_app_installation_token import github_credential
from omnimarket.nodes.node_landing_queue_drop_read_effect.handlers.handler_landing_queue_drop_read import (
    GITHUB_PROTOCOL,
    HandlerLandingQueueDropRead,
)
from omnimarket.nodes.node_landing_queue_drop_read_effect.models.model_landing_queue_drop_read import (
    ModelLandingQueueDropReadRequest,
    ModelQueueDropReadLimits,
)

NODE = "node_landing_queue_drop_read_effect"
_READ_OPERATION = "read_merge_group_runs"


def read_limits() -> ModelQueueDropReadLimits:
    """The limits the contract declares."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelQueueDropReadLimits.model_validate(yaml.safe_load(text)["read_limits"])


class _ReaderContainer:
    """The part of the container the handler uses: the read limits and a reader transport per repository."""

    def __init__(self) -> None:
        self.limits = read_limits()

    def get_service(
        self, protocol_type: object, service_name: str | None = None
    ) -> object:
        if protocol_type is not GITHUB_PROTOCOL:
            raise LookupError(f"no service for {protocol_type}")
        return self

    def for_repository(self, repository: str) -> UrllibGithubLandingTransport:
        declared = resources.files(f"omnimarket.nodes.{NODE}").joinpath("contract.yaml")
        with resources.as_file(declared) as contract_path:
            credential = github_credential(
                contract_path, _READ_OPERATION, repo=repository
            )
        return UrllibGithubLandingTransport(credential.token)


def run_once(source: TextIO, sink: TextIO, container: object | None = None) -> int:
    """Resolve the handler the contract names and run one read."""
    request = ModelLandingQueueDropReadRequest.model_validate_json(source.read())
    handler_class = resolve_handler(
        f"{HandlerLandingQueueDropRead.__module__}:{HandlerLandingQueueDropRead.__name__}"
    )
    handler = cast(
        HandlerLandingQueueDropRead,
        handler_class(cast(ModelONEXContainer, container or _ReaderContainer())),
    )
    sink.write(handler.handle(request).model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(run_once(sys.stdin, sys.stdout))
