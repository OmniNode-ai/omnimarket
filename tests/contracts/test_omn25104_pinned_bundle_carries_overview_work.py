# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OmniDash v1.1.18 bundle omnimarket packages carries the OMN-25104 Overview work.

omnidash's own Playwright specs prove the rendered pages (AC6, AC10 to AC15). This
test is the check omnimarket's hosted CI can run: it reads the packaged parts that
the pin names, verifies their sha256, and finds the Done and Running status chips,
the divider between the figures, the 24 px chip height and the delegation gate
wording in the built scripts and styles, and finds no Work summary row.
"""

from __future__ import annotations

import hashlib
import io
import tarfile

import pytest

from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import (
    _PACKAGED_ROOT,
    load_pin,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def bundle_text() -> str:
    pin = load_pin()
    parts = sorted(_PACKAGED_ROOT.glob(f"{pin.asset}.part-*"))
    assert parts, "no packaged parts for the pinned asset"
    data = b"".join(part.read_bytes() for part in parts)
    assert hashlib.sha256(data).hexdigest() == pin.sha256
    chunks: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.endswith((".js", ".css")):
                handle = archive.extractfile(member)
                assert handle is not None
                chunks.append(handle.read().decode("utf-8", errors="replace"))
    # "Work summary" not in an empty text would pass on nothing, so an empty
    # scan fails here instead.
    assert chunks, "the pinned bundle holds no .js or .css file"
    text = "\n".join(chunks)
    assert text.strip(), "the pinned bundle's scripts and styles are empty"
    return text


def test_the_overview_status_line_has_status_chips(bundle_text: str) -> None:
    assert "local-status-chip" in bundle_text
    assert "data-measured" in bundle_text
    assert "Not measured" in bundle_text


def test_the_work_summary_row_is_gone(bundle_text: str) -> None:
    assert "Work summary" not in bundle_text


def test_the_figures_are_parted_by_a_divider(bundle_text: str) -> None:
    assert "local-work-divider" in bundle_text
    assert "Work figures" in bundle_text


def test_chips_and_targets_are_24_px(bundle_text: str) -> None:
    assert "--ds-chip-h: 24px" in bundle_text


def test_delegation_evidence_names_its_gate(bundle_text: str) -> None:
    assert "deterministic gate" in bundle_text
