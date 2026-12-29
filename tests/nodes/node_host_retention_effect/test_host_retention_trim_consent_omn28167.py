# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A trim class on a root the archive consent names is not refused; a class that removes an entry still is (OMN-28167).

The recorded case: a dry run of a trim rule on a lab host's lane run root was refused as a plain delete, although a
trim rule removes no entry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import host_retention_trim
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeClosure,
    entry,
    make_ports,
    results_class,
    run,
)
from tests.nodes.node_host_retention_effect.test_host_retention_trim_omn26044 import (
    RUN,
    git,
    lane_run,
    pass_over,
    trim_class,
)

pytestmark = pytest.mark.unit


def consented_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(home))
    root = home / ".local" / "state" / "omni" / "remote-lanes"
    root.mkdir(parents=True)
    return root


def test_a_trim_class_on_a_consented_root_runs_and_removes_no_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = consented_root(tmp_path, monkeypatch)
    old = entry(root, "lane-omega", days=10)

    result = run(
        tmp_path,
        {"age_classes": [trim_class(root)]},
        ports=make_ports(closure=FakeClosure({"omega": NOW - 10 * DAY})),
    )

    assert result.refusals == ()
    assert result.status == "ok"
    assert old.exists()


def test_a_class_that_removes_an_entry_is_still_refused_beside_a_trim_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = consented_root(tmp_path, monkeypatch)
    row = ModelHostRetention.model_validate(
        {
            "name": "pool-a",
            "docker_timeout_seconds": 5,
            "age_classes": [trim_class(root), results_class(root, keep_days=7)],
        }
    )

    refusals = row.consent_refusals({str(root): "remote-lane-state"})

    assert len(refusals) == 1
    assert refusals[0].startswith("receipts-a:")
    assert "a plain delete is refused" in refusals[0]


def test_the_handler_refuses_the_removing_class_and_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = consented_root(tmp_path, monkeypatch)
    old = entry(root, "lane-omega", days=10)

    result = run(
        tmp_path,
        {"age_classes": [trim_class(root), results_class(root, keep_days=7)]},
        ports=make_ports(closure=FakeClosure({"omega": NOW - 10 * DAY})),
    )

    refused = [r for r in result.refusals if "a plain delete is refused" in r]
    assert [r.split(":")[0] for r in refused] == ["receipts-a"]
    assert old.exists()


def test_a_trim_class_on_a_consented_root_trims_a_finished_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = consented_root(tmp_path, monkeypatch)
    # A test cannot set a ctime, so the trim reads the modification time alone here.
    monkeypatch.setattr(host_retention_trim, "changed_at", lambda info: info.st_mtime)
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    clone = tmp_path / "clone"
    git(tmp_path, "clone", str(origin), str(clone))
    (clone / ".gitignore").write_text(".onex_state/\n")
    git(clone, "add", "-A")
    git(clone, "commit", "-m", "one")
    git(clone, "push", "origin", "HEAD:main")
    git(clone, "fetch", "origin")
    copy = lane_run(root, clone, RUN)

    result = pass_over(tmp_path, root)

    assert result.status == "ok", (result.errors, result.refusals)
    assert [p.name for p in copy.iterdir()] == [".onex_state"]
    context = root / f"{RUN}.ctx"
    assert not (context / "ledger").exists()
    assert (context / "run.out").exists()


def test_a_dry_run_refuses_a_removing_class_that_protects_names_beside_a_trim_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = consented_root(tmp_path, monkeypatch)
    old = entry(root, "lane-omega", days=10)
    removing = {
        **results_class(root, keep_days=7),
        "protected_name_patterns": ["keep-.*"],
    }

    result = run(
        tmp_path,
        {"age_classes": [trim_class(root), removing]},
        ports=make_ports(closure=FakeClosure({"omega": NOW - 10 * DAY})),
        dry_run=True,
    )

    refused = [r for r in result.refusals if "a plain delete is refused" in r]
    assert [r.split(":")[0] for r in refused] == ["receipts-a"]
    assert old.exists()
