# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 16 (AC128): the generic catalogue's docs links work.

Failure modes this file catches:
* a docs link that answers 404, 403 or nothing is shown to a customer as "its
  docs are at <url>" (8 of the 244 rows, measured 2026-12-06);
* a docs link that only redirects is kept as written, so the customer's first
  click is a hop and the stored link rots when the redirect is removed;
* a provider whose docs name the page where a key is made (DeepSeek, Hugging
  Face) is sent to its docs home instead of that page;
* a row is added with no measurement, so nothing says its link works.

The measurement is ``data/byok_catalog_doc_links_2026-12-06.tsv``: one HEAD
request per link (public pages, no key); a link whose HEAD was not 2xx got one
GET of byte 0 (body dropped). Re-measure by the same method and replace the file
to bless a new list; the test fails on any row the file does not cover.

Docs read 2026-12-06 for the two key pages:
https://api-docs.deepseek.com/ ("apply for an API key" -> platform.deepseek.com/api_keys),
https://huggingface.co/docs/inference-providers/index ("token settings" ->
huggingface.co/settings/tokens).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.routing.byok_catalog_providers import (
    load_byok_catalog_providers,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    load_byok_plan_catalog,
)

pytestmark = pytest.mark.unit

_FILE = Path(__file__).parent / "data" / "byok_catalog_doc_links_2026-12-06.tsv"
_DEAD_NAMED_IN_AUDIT = (
    "evroc",
    "morph",
    "jad-ai",
    "inferx",
    "unbiased",
    "scx-ai",
    "scaleway",
    "daoxe",
    "routing-run",
)


def _measured() -> dict[str, dict[str, str]]:
    rows: dict[str, dict[str, str]] = {}
    for line in _FILE.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        provider, written, head, get, status, final, verdict = line.split("\t")
        rows[provider] = {
            "written": written,
            "head": head,
            "get": get,
            "status": status,
            "final": final,
            "verdict": verdict,
        }
    return rows


def test_the_measurement_covers_every_docs_link_the_list_ships() -> None:
    measured = _measured()
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    uncovered = [
        pid for pid, doc in shipped.items() if doc is not None and pid not in measured
    ]
    assert uncovered == []


def test_no_shipped_docs_link_is_one_the_measurement_found_dead() -> None:
    measured = _measured()
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    for pid, row in measured.items():
        if pid not in shipped or row["verdict"] != "drop_dead":
            continue
        assert shipped[pid] is None, (pid, row["written"], row["status"])
    for pid in _DEAD_NAMED_IN_AUDIT:
        assert measured[pid]["verdict"] == "drop_dead", pid
        if pid in shipped:  # a withheld provider is not on the list at all
            assert shipped[pid] is None, pid
    assert sum(pid in shipped for pid in _DEAD_NAMED_IN_AUDIT) >= 5


def test_a_redirecting_docs_link_is_stored_as_its_final_address() -> None:
    measured = _measured()
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    followed = [pid for pid, r in measured.items() if r["verdict"] == "follow"]
    assert len(followed) >= 40  # the measurement found 52; guards an empty pass
    for pid in followed:
        if pid in shipped:
            assert shipped[pid] == measured[pid]["final"], pid
    # Control: a link that answered in place is left exactly as written.
    for pid, row in measured.items():
        if row["verdict"] == "keep" and pid in shipped:
            assert shipped[pid] == row["written"], pid


def test_a_link_that_redirects_to_a_login_page_is_kept_as_written() -> None:
    measured = _measured()
    shipped = {p.id: p.doc for p in load_byok_catalog_providers().values()}
    for pid in ("siliconflow", "siliconflow-cn"):
        assert measured[pid]["verdict"] == "keep_login_redirect"
        assert "login" not in (shipped[pid] or "")


def test_a_provider_whose_docs_name_a_key_page_is_sent_to_it() -> None:
    measured = _measured()
    rows = load_byok_plan_catalog()
    assert (
        rows[("deepseek", "api")].key_page == "https://platform.deepseek.com/api_keys"
    )
    assert (
        rows[("huggingface", "api")].key_page
        == "https://huggingface.co/settings/tokens"
    )
    for pid in ("deepseek", "huggingface"):
        assert measured[f"{pid} key_page"]["verdict"] == "key_page_named_by_docs"
        # A row with no named key page still falls back to its docs link.
    assert rows[("agnes", "api")].key_page == _measured()["agnes"]["final"]


def test_the_picker_hint_names_the_key_page_and_never_a_dead_link() -> None:
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    hints = {p.provider: p.hint for p in setup_provider_traits().picker_providers()}
    assert "https://platform.deepseek.com/api_keys" in hints["deepseek"]
    assert hints["evroc"] == "Create a key with evroc."
    assert all("None" not in h for h in hints.values())
