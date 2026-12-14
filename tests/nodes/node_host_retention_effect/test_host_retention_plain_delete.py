# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: a host row that declares a plain delete for a lane run root the operator's consent names.

The operator's archive consent keeps ``lane_results`` roots from a plain delete. The operator's later consent names the run
folders of ended lanes as removable on the hosts that declare it. A class declares it with ``plain_delete_consent``; the
pass then removes a run folder no live process holds that is older than ``keep_days`` (at least 24 h), and keeps a held one
and a newer one. Every test has its control: the same class without the declaration is still refused.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    consent_archive_roots,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ProcessReferences,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelAgeClass,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    load_file_policy,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    entry,
    run,
)

pytestmark = pytest.mark.unit

CONSENT = "OPERATOR-CONSENT 2026-11-29T23:09:21Z"


def lane_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The lane receipts folder the cleanup policy archives, under a pinned home."""
    home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(home))
    root = home / ".local" / "state" / "omni" / "remote-lanes"
    root.mkdir(parents=True)
    assert str(root) in consent_archive_roots() or root.resolve() in {
        Path(p) for p in consent_archive_roots()
    }, "control: the folder is one the archive consent names"
    assert load_file_policy().entries
    return root


def plain_class(
    root: Path, *, consent: str | None, keep_days: float = 1
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": "lane-runs",
        "kind": "lane_results",
        "root": str(root),
        "keep_days": keep_days,
    }
    if consent is not None:
        fields["plain_delete_consent"] = consent
    return fields


def test_declared_plain_delete_removes_an_old_unheld_run_folder_and_keeps_held_and_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = lane_root(tmp_path, monkeypatch)
    old = entry(root, "lane-old", days=3)
    held = entry(root, "lane-held", days=3)
    new = entry(root, "lane-new", days=0.5)
    refs = ProcessReferences(directories=[held / "deeper"], blobs=[])

    result = run(
        tmp_path,
        {"age_classes": [plain_class(root, consent=CONSENT)]},
        refs=refs,
    )

    assert result.status == "ok", result.refusals
    assert not old.exists()
    assert held.exists(), "a folder a live process holds is kept"
    assert new.exists(), "a folder newer than keep_days is kept"
    assert [item.path for item in result.items] == [str(old)]


def test_control_a_row_without_the_declaration_is_refused_and_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = lane_root(tmp_path, monkeypatch)
    old = entry(root, "lane-old", days=3)

    result = run(tmp_path, {"age_classes": [plain_class(root, consent=None)]})

    assert result.status == "refused"
    assert result.items == ()
    assert old.exists()
    assert any("archive: true" in text for text in result.refusals), result.refusals


def test_the_declaration_needs_keep_days_of_at_least_one_day() -> None:
    fields = plain_class(Path("/x/remote-lanes"), consent=CONSENT, keep_days=0.5)

    with pytest.raises(ValidationError) as caught:
        ModelAgeClass.model_validate(fields)

    assert "plain_delete_consent" in str(caught.value)
    fields["keep_days"] = 1
    assert ModelAgeClass.model_validate(fields).plain_delete_consent == CONSENT


def test_the_declaration_and_archive_are_exclusive_and_only_for_lane_results() -> None:
    both = plain_class(Path("/x/remote-lanes"), consent=CONSENT)
    both["archive"] = True
    scratch = {
        **plain_class(Path("/x/scratch"), consent=CONSENT),
        "kind": "lane_scratch",
    }

    for bad in (both, scratch):
        with pytest.raises(ValidationError) as caught:
            ModelAgeClass.model_validate(bad)
        assert "plain_delete_consent" in str(caught.value)
