# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the broker of the door's lane from the lane declaration.

The declaration is the `config/lab/ci_bus_lanes.yaml` file when the runtime holds one: under the config root the
door's overlay names, else where the shared resolver finds it. A runtime that holds no such file reads the
`ci_bus_lanes` record of the settings store it declares, the store the door's own overlay comes from (OMN-26445).
The same lane loader judges both.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import SecretStr

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    document_from_store,
)
from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_lane_broker_request import (
    ModelLaneBrokerRequest,
)

if TYPE_CHECKING:
    from omnibase_infra.cli.model_delegate_lane_selection import (
        ModelDelegateLaneSelection,
    )
    from omnibase_infra.event_bus.model_lane_client_transport import (
        ModelLaneClientTransport,
    )

_SASL_ENVIRONMENT = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")
_LANE_RECORD_ID = "ci_bus_lanes"


class HandlerLaneBrokerResolve:
    """The broker and client transport of one lane, with the host's credential."""

    def handle(self, request: ModelLaneBrokerRequest) -> ModelNodeBroker:
        """A lane file that is there is read; the store's record answers only when it is not.

        `config_root`'s lane file is read directly, whatever root the runtime exports: a runtime that serves other
        nodes may export one whose lane of the same name is another broker.
        """
        environ = request.environ
        if not _lane_file_present(request.config_root, environ):
            record = _stored_declaration(environ)
            if record is not None:
                with tempfile.TemporaryDirectory() as scratch:
                    declaration = Path(scratch) / f"{_LANE_RECORD_ID}.yaml"
                    declaration.write_text(yaml.safe_dump(record), encoding="utf-8")
                    return _broker_from_file(request.lane, declaration, environ)
        if request.config_root is None:
            return _broker_from_shared_resolver(request.lane, environ)
        from omnibase_infra.cli.delegate_lane import LANE_DECLARATION_RELATIVE_PATH

        declaration = Path(request.config_root) / LANE_DECLARATION_RELATIVE_PATH
        return _broker_from_file(request.lane, declaration, environ)


def _workspace(environ: Mapping[str, str]) -> str:
    return environ.get("OMNIBASE_PATH") or environ.get("OMNI_HOME", "")


def _lane_file_present(config_root: str | None, environ: Mapping[str, str]) -> bool:
    from omnibase_infra.cli.delegate_lane import (
        LANE_DECLARATION_RELATIVE_PATH,
        DelegateLaneSelectionError,
        resolve_lane_declaration_path,
    )

    if config_root is not None:
        return (Path(config_root) / LANE_DECLARATION_RELATIVE_PATH).is_file()
    workspace = _workspace(environ)
    try:
        resolve_lane_declaration_path(Path(workspace) if workspace else None)
    except DelegateLaneSelectionError:
        return False
    return True


def _stored_declaration(environ: Mapping[str, str]) -> object | None:
    store = declared_store_from_inputs(_LANE_RECORD_ID, environ)
    return None if store is None else document_from_store(store, _LANE_RECORD_ID)


def _login(environ: Mapping[str, str]) -> dict[str, str]:
    return {name: environ.get(name, "") for name in _SASL_ENVIRONMENT}


def _broker_from_shared_resolver(
    lane: str, environ: Mapping[str, str]
) -> ModelNodeBroker:
    from omnibase_infra.cli.delegate_lane_credentials import resolve_lane_binding

    selection, transport = resolve_lane_binding(
        lane, environ={"OMNIBASE_PATH": _workspace(environ), **_login(environ)}
    )
    return _broker(lane, selection, transport, environ)


def _broker_from_file(
    lane: str, declaration: Path, environ: Mapping[str, str]
) -> ModelNodeBroker:
    from omnibase_infra.cli.delegate_lane_credentials import (
        resolve_lane_client_transport_for,
    )
    from omnibase_infra.cli.model_delegate_lane_selection import (
        ModelDelegateLaneSelection,
    )
    from omnibase_infra.doctor.delegation_doctor_support import default_onex_home
    from omnibase_infra.nodes.node_chain_canary_effect.lane_transport import (
        load_lane_transport,
    )

    declared = load_lane_transport(declaration, lane)
    selection = ModelDelegateLaneSelection(
        lane=declared.lane,
        bootstrap_servers=declared.bootstrap_servers,
        security_protocol=declared.security_protocol,
        sasl_mechanism=declared.sasl_mechanism,
        declared_in=declaration,
    )
    transport = resolve_lane_client_transport_for(
        lane_target=selection, onex_home=default_onex_home(), environ=_login(environ)
    )
    return _broker(lane, selection, transport, environ)


def _broker(
    lane: str,
    selection: ModelDelegateLaneSelection,
    transport: ModelLaneClientTransport | None,
    environ: Mapping[str, str],
) -> ModelNodeBroker:
    if transport is not None:
        return ModelNodeBroker(
            kind="kafka",
            lane=lane,
            bootstrap_servers=transport.bootstrap_servers,
            security_protocol=transport.security_protocol,
            sasl_mechanism=transport.sasl_mechanism,
            sasl_username=transport.sasl_username,
            sasl_password=transport.sasl_password,
        )
    login = _login(environ)
    username, password = (login.get(name, "").strip() for name in _SASL_ENVIRONMENT)
    return ModelNodeBroker(
        kind="kafka",
        lane=lane,
        bootstrap_servers=selection.bootstrap_servers,
        security_protocol=selection.security_protocol,
        sasl_mechanism=selection.sasl_mechanism,
        sasl_username=username or None,
        sasl_password=SecretStr(password) if password else None,
    )
