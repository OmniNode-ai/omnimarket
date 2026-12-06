# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f6, items 1 and 2 (AC128): no stored docs link redirects.

Failure modes this file catches:
* a stored link differs from the address the measurement ended on, even by a
  trailing slash (inference.net/models answers 308 to /models/), so the
  customer's first click is a hop;
* Sakana's docs link is dropped or left unmeasured: console.sakana.ai/models
  answers 404 to curl's default agent but 200 to a browser agent
  (2026-12-06), so the row records the browser-agent measurement and stays.

The record is ``data/byok_catalog_doc_links_2026-12-06.tsv``; no network here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.routing.byok_catalog_providers import (
    load_byok_catalog_providers,
)

pytestmark = pytest.mark.unit

_FILE = Path(__file__).parent / "data" / "byok_catalog_doc_links_2026-12-06.tsv"
_STORED = ("keep", "follow")


def _rows() -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in _FILE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            fields = line.split("\t")
            rows[fields[0]] = fields
    return rows


def test_no_stored_link_differs_from_its_final_address_even_by_a_slash() -> None:
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    rows = _rows()
    differing = [
        (pid, shipped[pid], row[5])
        for pid, row in rows.items()
        if row[6] in _STORED and shipped.get(pid) is not None and shipped[pid] != row[5]
    ]
    assert differing == []
    assert sum(1 for r in rows.values() if r[6] in _STORED) >= 200  # not an empty pass


def test_a_keep_verdict_means_the_written_link_is_the_final_one() -> None:
    bad = [pid for pid, r in _rows().items() if r[6] == "keep" and r[1] != r[5]]
    assert bad == []


def test_sakana_docs_link_is_measured_live_and_kept() -> None:
    row = _rows()["sakana"]
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    assert row[2] == "200"
    assert row[4] == "200"
    assert row[6] == "keep"
    assert shipped["sakana"] == "https://console.sakana.ai/models" == row[5]
