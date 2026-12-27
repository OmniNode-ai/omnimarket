# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed lab overlay documents of the cloud ingest first slice (OMN-25548).

``OVERLAY_DOCUMENTS_ROOT`` names the directory of the private settings repository that holds one
``<id>/overlay.yaml`` per node. A test that asks for a document and finds none there fails; it never skips.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

# No ONEX_ prefix on purpose: the suite strips that family from every test environment.
ROOT_ENV = "OVERLAY_DOCUMENTS_ROOT"
CHECKOUT_MARKER = "overlay_documents"
DOOR_OVERLAY = "node_gateway_batch_ingest_effect/overlay.yaml"
CLIENT_PROOF_OVERLAY = "gateway_batch_ingest_h051_forward_proof/overlay.yaml"


def load_document(relative: str) -> dict[str, Any]:
    """One committed overlay document as parsed YAML; a missing root or file fails the test."""
    root = os.environ.get(ROOT_ENV, "")
    if not root:
        pytest.fail(f"{ROOT_ENV} names no overlay documents directory", pytrace=False)
    path = Path(root) / relative
    if not path.is_file():
        pytest.fail(
            f"the overlay documents directory holds no {relative}", pytrace=False
        )
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{relative} is not a mapping"
    return document
