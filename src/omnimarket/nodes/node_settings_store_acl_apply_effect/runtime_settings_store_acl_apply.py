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
    ModelSettingsStoreSecretStoreLocation,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.handlers.handler_settings_store_acl_apply import (
    ADMIN_PASSWORD_SECRET,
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


def build_handler(
    contract_path: Path = _CONTRACT,
    *,
    secret_store: ModelSettingsStoreSecretStoreLocation | None = None,
    admin_path: str | None = None,
) -> HandlerSettingsStoreAclApply:
    """The handler with the contract's adapters; the secret store is the overlay's location when one is given.

    With none, ``HandlerSecretStore`` reads the ``secret_store`` block of the host's onex_home config, as before.
    """
    adapters = yaml.safe_load(contract_path.read_text(encoding="utf-8"))["acl_apply"][
        "adapters"
    ]
    store_handler = HandlerSecretStore(
        overlay=ModelSecretStoreOverlay.model_validate(secret_store.model_dump())
        if secret_store is not None
        else None
    )
    secrets = _import(adapters["secrets"])(
        store_handler=store_handler,
        folder=adapters["secret_folder"],
        read_paths={ADMIN_PASSWORD_SECRET: admin_path} if admin_path else None,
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


def read_overlay(path: Path) -> ModelSettingsStoreBootstrapOverlay:
    return ModelSettingsStoreBootstrapOverlay.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def store_inputs_from_overlay(path: Path) -> dict[str, str]:
    """Where the store is and the login names, read through the overlay's typed model; none is written in code."""
    inputs = read_overlay(path).bootstrap
    return {
        "ONEX_SETTINGS_STORE_ADDRESS": inputs.address,
        "ONEX_SETTINGS_STORE_PORT": str(inputs.port),
        "ONEX_SETTINGS_STORE_DATABASE": inputs.database,
        "ONEX_SETTINGS_STORE_KEY_PREFIX": inputs.key_prefix,
        "ONEX_SETTINGS_STORE_ADMIN_LOGIN": inputs.admin_login,
        "ONEX_SETTINGS_STORE_WRITER_LOGIN": inputs.writer_login,
        "ONEX_SETTINGS_STORE_READER_LOGIN": inputs.reader_login,
        "ONEX_SETTINGS_STORE_CACHE_LOGIN": inputs.cache_login,
        "ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN": inputs.cache_key_pattern,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bootstrap-file",
        type=Path,
        help="optional extra NAME=value inputs; the overlay's declared values win",
    )
    parser.add_argument(
        "--overlay-file",
        type=Path,
        help="the settings_store_bootstrap overlay; the store location, login names, cache key pattern and secret store are read through its model",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    bootstrap = read_bootstrap_file(args.bootstrap_file) if args.bootstrap_file else {}
    secret_store: ModelSettingsStoreSecretStoreLocation | None = None
    admin_path: str | None = None
    if args.overlay_file is not None:
        try:
            document = read_overlay(args.overlay_file)
        except ValidationError as error:
            sys.stderr.write(f"the overlay {args.overlay_file} is refused: {error}\n")
            return 2
        bootstrap.update(store_inputs_from_overlay(args.overlay_file))
        secret_store = document.secret_store
        admin_path = document.secret_refs.admin_path
    request = ModelSettingsStoreAclApplyRequest(
        bootstrap=bootstrap, dry_run=args.dry_run
    )
    try:
        result = asyncio.run(
            build_handler(secret_store=secret_store, admin_path=admin_path).handle(
                request
            )
        )
    except SettingsStoreAclInputMissingError as error:
        sys.stderr.write(f"{error}\n")
        return 2
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


__all__ = [
    "build_handler",
    "main",
    "read_bootstrap_file",
    "read_overlay",
    "store_inputs_from_overlay",
]
