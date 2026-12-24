# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_dev_identity_provision_effect <verb> --lane <lane>``.

``run``    create the dev user if needed, store its generated password, sign in, then ask the runtime (over the ``--lane``
           bus) to create the probe tenant.
``probe``  read only: the admin credential present is the ready answer; nothing is written and nothing is called.
``lookup`` read one named dev user (``--username`` required) by an exact username read; the answer is user_found or user_absent.
``delete`` delete one named dev user (``--username`` required) and read it back gone; the overlay user and every protected
           username are refused, and a user that is not in the realm answers user_absent.

``run --tenant-id <uuid>`` (OMN-26476) binds the named ``--username`` to that EXISTING tenant instead of creating a probe tenant:
the run reads the tenant over the ``--lane`` bus, sets the user's tenant attributes and signs in; it then reads the audience and
the three tenant claims back out of the token (names are printed, the token never is). It needs ``--username`` with its own
``--email`` and ``--password-key-id``.

``run --user-only --read-role <role>`` (OMN-25103) creates the named ``--username`` (with its own ``--email`` and
``--password-key-id``) with that realm role and NO tenant: no probe tenant is asked for and no tenant is read or bound.

With no identity flag the overlay's user is provisioned. ``--username`` names another user, which then needs its own
``--email`` and ``--password-key-id`` (a key id the secret store node declares in its ``generated_keys``). An existing user is
refused unless ``--reset-existing`` is given, and a user in the overlay's ``protected_usernames`` is refused unless
``--allow-protected`` is given. A ``run`` deletes the user it created when it ends in any typed failure, and after a success
only with ``--disposable``; a user that existed before the run and a protected username are never deleted by a run.

Exit codes: 0 the run provisioned or the probe was ready; 1 a typed failure; 3 a deployment fact is
missing (INDETERMINATE).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from pydantic import ValidationError

from omnimarket.handlers.delegation_scenario_settings import SecretStoreSettingsReader
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.nodes.node_dev_identity_provision_effect.adapters import (
    BusTenantProvisioner,
    BusTenantReader,
    StoreKeyGenerator,
    UrllibIdentityTransport,
)
from omnimarket.nodes.node_dev_identity_provision_effect.handlers.handler_dev_identity_provision import (
    HandlerDevIdentityProvision,
)
from omnimarket.nodes.node_dev_identity_provision_effect.models.model_dev_identity_provision import (
    ModelDevIdentityProvisionCommand,
)
from omnimarket.nodes.node_dev_identity_provision_effect.models.model_tenant_binding import (
    ModelTenantBinding,
)
from omnimarket.nodes.node_dev_identity_provision_effect.models.model_tenant_provision_wire import (
    ModelTenantProvisionTopics,
    ModelTenantReadTopics,
)
from omnimarket.nodes.node_dev_identity_provision_effect.overlay import (
    NODE_NAME,
    load_overlay,
)

_CONTRACT_PATH = Path(__file__).resolve().parent / "contract.yaml"


def load_tenant_provision_topics(
    contract_path: Path = _CONTRACT_PATH,
) -> ModelTenantProvisionTopics:
    """The runtime command's topics and wait, as the contract's ``tenant_provision_runtime`` block declares them."""
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return ModelTenantProvisionTopics.model_validate(
        document["tenant_provision_runtime"]
    )


def load_tenant_read_topics(
    contract_path: Path = _CONTRACT_PATH,
) -> ModelTenantReadTopics:
    """The runtime read command's topics and wait, as the contract's ``tenant_read_runtime`` block declares them."""
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return ModelTenantReadTopics.model_validate(document["tenant_read_runtime"])


def load_tenant_binding(contract_path: Path = _CONTRACT_PATH) -> ModelTenantBinding:
    """The audience, attribute and claim names the bind mode sets and checks, from the contract's ``tenant_binding`` block."""
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return ModelTenantBinding.model_validate(document["tenant_binding"])


def _open_lane_bus(lane: str) -> Any:
    return open_lane_bus(
        bus="kafka", lane=lane, kafka_bootstrap=None, root=workspace_root(os.environ)
    )


def _run(args: argparse.Namespace) -> int:
    overlay = load_overlay()
    handler = HandlerDevIdentityProvision(
        overlay=overlay,
        transport=UrllibIdentityTransport(),
        settings_store=SecretStoreSettingsReader(overlay=overlay.secret_store),
        key_generator=StoreKeyGenerator(overlay=overlay.secret_store),
        tenant_provisioner=BusTenantProvisioner(
            open_bus=lambda: _open_lane_bus(args.lane),
            topics=load_tenant_provision_topics(),
        ),
        tenant_reader=BusTenantReader(
            open_bus=lambda: _open_lane_bus(args.lane),
            topics=load_tenant_read_topics(),
        ),
        tenant_binding=load_tenant_binding(),
        contract_path=_CONTRACT_PATH,
    )
    result = asyncio.run(
        handler.handle(
            ModelDevIdentityProvisionCommand(
                lane=args.lane,
                write=args.verb in ("run", "delete"),
                username=args.username,
                email=args.email,
                password_key_id=args.password_key_id,
                reset_existing=args.reset_existing,
                allow_protected=args.allow_protected,
                disposable=args.disposable,
                lookup_user=args.verb == "lookup",
                delete_user=args.verb == "delete",
                tenant_id=args.tenant_id,
                user_only=args.user_only,
                read_role=args.read_role,
            )
        )
    )
    sys.stdout.write(
        f"outcome={result.outcome.value} ok={result.ok} realm={result.realm} "
        f"lane={result.lane} user={result.user_name or ''} user_id={result.user_id or ''} "
        f"cleanup={result.cleanup.value if result.cleanup else ''} "
        f"tenant_id={result.tenant_id or ''} tenant_slug={result.tenant_slug or ''} "
        f"audience={result.token_audience or ''} "
        f"claims_verified={','.join(result.claims_verified or [])} "
        f"detail={result.detail}\n"
    )
    return 0 if result.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE_NAME, description=__doc__)
    parser.add_argument("verb", choices=("run", "probe", "lookup", "delete"))
    parser.add_argument("--lane", required=True)
    parser.add_argument("--username")
    parser.add_argument("--email")
    parser.add_argument("--password-key-id")
    parser.add_argument("--reset-existing", action="store_true")
    parser.add_argument("--allow-protected", action="store_true")
    parser.add_argument("--disposable", action="store_true")
    parser.add_argument(
        "--tenant-id",
        type=UUID,
        help="bind the named --username to this EXISTING tenant (no probe tenant is created)",
    )
    parser.add_argument(
        "--user-only",
        action="store_true",
        help="create the named --username with --read-role and no tenant (needs --email and --password-key-id)",
    )
    parser.add_argument("--read-role", help="the realm role a --user-only run grants")
    try:
        return _run(parser.parse_args(list(sys.argv[1:] if argv is None else argv)))
    except (NodeOverlayError, ValidationError, ValueError, OSError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
