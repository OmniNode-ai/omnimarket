# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line runtime for the secret store effect.

Without arguments, read one ModelSecretStoreRequest as JSON on stdin and write
the serialized result to stdout. For a host env file, use
``write-env-file --overlay-key <section.key> --folder <folder>``. The installed
overlay supplies the file's destination and permitted secret names. For a
multi-line file (a private key), use ``write-file --binding <id>``: the
contract's secret_files binding supplies the folder, key, encoding and path.
For the file a bus forwarder reads its logins from, use
``write-lane-credential-map --binding <id>`` (lane_credential_maps section). The
stored names come from the settings store record the binding names, or from the
document ``--names-file`` hands over (a pod with no settings store login).
Exit 0 on success and 3 on a refused or failed operation.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.secret_store.model_secret_store_request import (
    ModelSecretStoreRequest,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_lane_credential_map import (
    HandlerLaneCredentialMap,
    ReadLaneCredentialNames,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_env_file import (
    HandlerSecretEnvFile,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_file import (
    HandlerSecretFile,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_secret_store_effect.models.model_lane_credential_map import (
    ModelLaneCredentialMapRequest,
    ModelLaneCredentialNamesSetting,
    load_lane_credential_map_bindings,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_env_file import (
    ModelSecretEnvFileRequest,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_file import (
    ModelSecretFileRequest,
    load_secret_file_bindings,
)

_EXIT_NOT_OK = 3
_CONTRACT = Path(
    str(resources.files("omnimarket.nodes.node_secret_store_effect") / "contract.yaml")
)


def read_lane_credential_names(
    names_file: Path | None,
) -> ReadLaneCredentialNames:
    """Read the names from the document handed over, else from the settings store record."""

    def read(setting: str) -> ModelLaneCredentialNamesSetting:
        explicit = (
            None
            if names_file is None
            else yaml.safe_load(names_file.read_text(encoding="utf-8")) or {}
        )
        return load_store_setting(
            setting, ModelLaneCredentialNamesSetting, explicit=explicit
        )

    return read


def _write_lane_credential_map(binding: str, names_file: Path | None) -> int:
    try:
        request = ModelLaneCredentialMapRequest(binding=binding)
    except ValidationError:
        sys.stderr.write("invalid lane credential map request\n")
        return _EXIT_NOT_OK
    handler = HandlerLaneCredentialMap(
        store_handler=HandlerSecretStore(),
        home=Path("~").expanduser(),
        bindings=load_lane_credential_map_bindings(_CONTRACT),
        read_names=read_lane_credential_names(names_file),
    )
    result = asyncio.run(handler.handle(request))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.ok else _EXIT_NOT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest="command", required=True)
        write = commands.add_parser("write-env-file")
        write.add_argument("--overlay-key", required=True)
        write.add_argument("--folder", required=True)
        write_file = commands.add_parser("write-file")
        write_file.add_argument("--binding", required=True)
        write_map = commands.add_parser("write-lane-credential-map")
        write_map.add_argument("--binding", required=True)
        write_map.add_argument("--names-file", type=Path)
        selected = parser.parse_args(args)
        if selected.command == "write-lane-credential-map":
            return _write_lane_credential_map(selected.binding, selected.names_file)
        if selected.command == "write-file":
            try:
                file_request = ModelSecretFileRequest(binding=selected.binding)
            except ValidationError:
                sys.stderr.write("invalid file request\n")
                return _EXIT_NOT_OK
            file_handler = HandlerSecretFile(
                store_handler=HandlerSecretStore(),
                home=Path("~").expanduser(),
                bindings=load_secret_file_bindings(_CONTRACT),
            )
            file_result = asyncio.run(file_handler.handle(file_request))
            sys.stdout.write(file_result.model_dump_json() + "\n")
            return 0 if file_result.ok else _EXIT_NOT_OK
        try:
            env_request = ModelSecretEnvFileRequest(
                overlay_key=selected.overlay_key, folder=selected.folder
            )
        except ValidationError:
            sys.stderr.write("invalid env-file request\n")
            return _EXIT_NOT_OK
        env_result = asyncio.run(HandlerSecretEnvFile().handle(env_request))
        sys.stdout.write(env_result.model_dump_json() + "\n")
        return 0 if env_result.ok else _EXIT_NOT_OK

    request = ModelSecretStoreRequest.model_validate_json(sys.stdin.read())
    result = asyncio.run(HandlerSecretStore().handle(request))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.ok else _EXIT_NOT_OK


if __name__ == "__main__":
    raise SystemExit(main())
