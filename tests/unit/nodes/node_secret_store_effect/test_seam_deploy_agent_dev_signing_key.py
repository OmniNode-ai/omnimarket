# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: the dev deploy agent reads its key from the store, not an env file (OMN-27053).

The dev deploy agent lives in another repository; since OMN-27053 its systemd
unit reads ``DEPLOY_AGENT_HMAC_SECRET`` from the settings store key
``DEPLOY_AGENT_DEV_HMAC_SECRET`` through a host store reader and declares no
``EnvironmentFile=``.  The contract's ``env_file_deliveries`` block must be
empty: no entry may target a file the host drift settings-file check flags
(OMN-24239).  The ``generated_keys`` entry ``deploy_agent_dev_signing_key``
still stores key ``DEPLOY_AGENT_DEV_HMAC_SECRET``.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

STORE_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_secret_store_effect/contract.yaml"
)
DELIVERY_ID = "deploy_agent_dev_signing_key"
#: The store key name of the dev-only signing key the contract generates.
STORED_KEY = "DEPLOY_AGENT_DEV_HMAC_SECRET"

#: Host drift settings-file check globs (OMN-24239), home-relative.
#: ``*`` matches within one path segment (never crosses ``/``).
DRIFT_GLOBS = [
    ".omnibase/.env",
    ".omnibase/.env.*",
    ".omnibase/*.env",
    ".omnibase/*/*.env",
    ".omnibase/*/*/.env",
]

#: The one bootstrap file that is allowed.
ALLOWED_PATHS = {".omnibase/.env"}


def _contract() -> dict[str, Any]:
    return yaml.safe_load(STORE_CONTRACT.read_text(encoding="utf-8"))


def _matches_drift_glob(path: str, glob: str) -> bool:
    """Match *path* against *glob* where ``*`` never crosses ``/``."""
    path_parts = path.split("/")
    glob_parts = glob.split("/")
    return len(path_parts) == len(glob_parts) and all(
        fnmatch.fnmatchcase(part, pattern)
        for part, pattern in zip(path_parts, glob_parts, strict=True)
    )


def _matches_any_drift_glob(path: str) -> bool:
    return any(_matches_drift_glob(path, g) for g in DRIFT_GLOBS)


def _problems(raw: dict[str, Any]) -> list[str]:
    found: list[str] = []

    # (a) generated_keys entry still stores the expected key name.
    generated = raw.get("generated_keys", {}).get(DELIVERY_ID)
    if generated is None or generated.get("key") != STORED_KEY:
        found.append(
            f"generated_keys entry {DELIVERY_ID} is missing or its key is not {STORED_KEY}"
        )

    # (b) no env_file_deliveries entry targets a drift-flagged file.
    deliveries = raw.get("env_file_deliveries") or {}
    for delivery_id, delivery in deliveries.items():
        path = delivery.get("home_relative_path", "")
        if path in ALLOWED_PATHS:
            continue
        if _matches_any_drift_glob(path):
            found.append(
                f"delivery {delivery_id} targets {path} which matches a host drift glob"
            )

    # (c) the retired delivery id must be absent.
    if DELIVERY_ID in deliveries:
        found.append(
            f"retired delivery id {DELIVERY_ID} is still present in env_file_deliveries"
        )

    return found


def test_seam_holds() -> None:
    assert _problems(_contract()) == []


def test_failing_control_old_delivery_restored() -> None:
    """A copy of the contract that puts the old delivery back must be reported."""
    raw = _contract()
    raw["env_file_deliveries"] = {
        DELIVERY_ID: {
            "key_id": DELIVERY_ID,
            "home_relative_path": ".omnibase/deploy-agent-dev-signing-key.env",
            "env_name": "DEPLOY_AGENT_HMAC_SECRET",
            "mode": "0600",
        }
    }
    problems = _problems(raw)
    assert problems, "restored old delivery must be reported as a problem"


def test_failing_control_delivery_into_runners_docker_env() -> None:
    """A delivery into .omnibase/runners/docker/.env must be reported."""
    raw = _contract()
    raw["env_file_deliveries"] = {
        "some_other_key": {
            "key_id": "some_other_key",
            "home_relative_path": ".omnibase/runners/docker/.env",
            "env_name": "SOME_VAR",
            "mode": "0600",
        }
    }
    problems = _problems(raw)
    assert problems, "delivery into .omnibase/runners/docker/.env must be reported"
