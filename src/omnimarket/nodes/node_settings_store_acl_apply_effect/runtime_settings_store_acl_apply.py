# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command entry: apply (or dry-run) the settings store logins from a host bootstrap file.

uv run python -m omnimarket.nodes.node_settings_store_acl_apply_effect --bootstrap-file <file> [--dry-run]

The adapters come from the node's contract (``acl_apply.adapters``); the handler never constructs them.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_settings_store_bootstrap_overlay import (
    ModelSettingsStoreBootstrapOverlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.handlers.handler_settings_store_acl_apply import (
    HandlerSettingsStoreAclApply,
    SettingsStoreAclInputMissingError,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.models.model_settings_store_acl_apply_request import (
    ModelSettingsStoreAclApplyRequest,
)

_CONTRACT = Path(__file__).with_name("contract.yaml")


def _import(dotted: str) -> Any:
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def build_handler(contract_path: Path = _CONTRACT) -> HandlerSettingsStoreAclApply:
    adapters = yaml.safe_load(contract_path.read_text(encoding="utf-8"))["acl_apply"][
        "adapters"
    ]
    secrets = _import(adapters["secrets"])(
        store_handler=HandlerSecretStore(), folder=adapters["secret_folder"]
    )
    return HandlerSettingsStoreAclApply(
        client_factory=_import(adapters["valkey_client_factory"]), secrets=secrets
    )


def read_bootstrap_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        name, _, value = text.partition("=")
        values[name.strip()] = value.strip()
    return values


def store_inputs_from_overlay(path: Path) -> dict[str, str]:
    """Where the store is, read through the overlay's typed model; the address is never written in code."""
    document = ModelSettingsStoreBootstrapOverlay.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    inputs = document.bootstrap
    return {
        "ONEX_SETTINGS_STORE_ADDRESS": inputs.address,
        "ONEX_SETTINGS_STORE_PORT": str(inputs.port),
        "ONEX_SETTINGS_STORE_DATABASE": inputs.database,
        "ONEX_SETTINGS_STORE_KEY_PREFIX": inputs.key_prefix,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap-file", type=Path, required=True)
    parser.add_argument(
        "--overlay-file",
        type=Path,
        help="the settings_store_bootstrap overlay; its store address, port, database and key prefix are read through its model",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    bootstrap = read_bootstrap_file(args.bootstrap_file)
    if args.overlay_file is not None:
        try:
            bootstrap.update(store_inputs_from_overlay(args.overlay_file))
        except ValidationError as error:
            sys.stderr.write(f"the overlay {args.overlay_file} is refused: {error}\n")
            return 2
    request = ModelSettingsStoreAclApplyRequest(
        bootstrap=bootstrap, dry_run=args.dry_run
    )
    try:
        result = asyncio.run(build_handler().handle(request))
    except SettingsStoreAclInputMissingError as error:
        sys.stderr.write(f"{error}\n")
        return 2
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


__all__ = ["build_handler", "main", "read_bootstrap_file", "store_inputs_from_overlay"]
