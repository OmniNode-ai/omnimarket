# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image registry's tag keep rule names only what another copy is proven to hold (OMN-28167)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_lab_disk_hygiene import (
    HandlerLabDiskHygiene,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.registry_keep import (
    RegistryTag,
    plan_registry_keep,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_deployment import (
    ModelLabDiskHygieneDeployment,
    ModelRegistryKeep,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_request import (
    ModelLabDiskHygieneRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2030, 1, 30, tzinfo=UTC)


def _tag(digest: str, days: float, repo: str = "team/app") -> RegistryTag:
    return RegistryTag(repo, f"t-{digest}", digest, NOW - timedelta(days=days))


def _rule(**fields: Any) -> ModelRegistryKeep:
    return ModelRegistryKeep(
        **{
            "host": "registry-host",
            "primary_url": "http://primary.invalid:5000",
            "copy_url": "http://copy.invalid:5000",
            "newest_tags_per_repo": 1,
            "keep_days": 7,
            "in_use_argv": ("list-images",),
            "read_timeout_seconds": 5,
            **fields,
        }
    )


def _plan(primary: list[RegistryTag], **kwargs: Any) -> Any:
    fields: dict[str, Any] = {
        "copy": primary,
        "in_use": set(),
        "archived": set(),
        "rule": _rule(),
        "now": NOW,
        **kwargs,
    }
    return plan_registry_keep(primary, **fields)


def test_an_old_tag_beyond_the_newest_goes_from_the_primary_only_when_the_copy_has_it() -> (
    None
):
    tags = [_tag("new", 1), _tag("old", 20), _tag("unsynced", 30)]
    plan = _plan(tags, copy=tags[:2])
    assert [t.digest for t in plan.remove_from_primary] == ["old"]
    assert plan.kept == {"young": 1, "no_second_copy": 1}


def test_the_copy_loses_a_tag_only_when_an_archive_holds_its_digest() -> None:
    tags = [_tag("new", 1), _tag("old", 20)]
    assert _plan(tags).remove_from_copy == []
    plan = _plan(tags, archived={"old"})
    assert [t.digest for t in plan.remove_from_copy] == ["old"]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"in_use": {"old"}}, "in_use"),
        ({"in_use": {"team/app:t-old"}}, "in_use"),
        ({"rule": _rule(keep_days=40)}, "young"),
        ({"rule": _rule(newest_tags_per_repo=5)}, "newest"),
    ],
)
def test_a_tag_in_use_young_or_among_the_newest_is_kept(
    kwargs: dict[str, Any], reason: str
) -> None:
    plan = _plan([_tag("new", 1), _tag("old", 20)], **kwargs)
    assert plan.remove_from_primary == []
    assert reason in plan.kept


def test_a_digest_with_one_kept_tag_keeps_every_tag_of_it() -> None:
    tags = [
        _tag("new", 1),
        RegistryTag("team/app", "old-alias", "new", NOW - timedelta(days=20)),
    ]
    assert _plan(tags).remove_from_primary == []


def test_a_tag_of_unknown_age_is_kept() -> None:
    plan = _plan([_tag("new", 1), RegistryTag("team/app", "t", "d", None)])
    assert plan.remove_from_primary == []
    assert plan.kept["age_unknown"] == 1


def _handle(tmp: Path, *, host: str, in_use_code: int = 0) -> tuple[Any, list[str]]:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    read: list[str] = []
    tags = [_tag("new", 1), _tag("old", 20)]

    def census(url: str, seconds: float) -> list[RegistryTag]:
        read.append(url)
        return tags

    def engine(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        code = in_use_code if argv == ["list-images"] else 0
        out = "29.8.1\n" if argv[:2] == ["docker", "version"] else ""
        return subprocess.CompletedProcess(argv, code, out, "refused" if code else "")

    result = HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml", registry_keep=_rule()),
        run=engine,
        disk_free=lambda _: 1,
        which=lambda name: name,
        now=lambda: NOW,
        hostname=lambda: host,
        registry_census=census,
    ).handle(ModelLabDiskHygieneRequest(tmp))
    return result, read


def test_the_declared_host_reports_the_plan_and_no_other_host_reads(
    tmp_path: Path,
) -> None:
    result, read = _handle(tmp_path, host="registry-host")
    assert len(read) == 2
    assert result.registry_plan is not None
    assert result.registry_plan["remove_from_primary"] == ["team/app:t-old"]
    assert result.registry_plan["remove_from_copy"] == []
    other, unread = _handle(tmp_path, host="elsewhere")
    assert unread == []
    assert other.registry_plan is None


def test_an_unreadable_in_use_list_plans_nothing(tmp_path: Path) -> None:
    result, _ = _handle(tmp_path, host="registry-host", in_use_code=1)
    assert result.registry_plan is None
    assert result.errors


@pytest.mark.parametrize(
    "running",
    [
        "registry.invalid:30500/team/app:t-old",
        "registry.invalid:30500/team/app@sha256:old",
        "registry.invalid:30500/team/app:t-old@sha256:other",
    ],
)
def test_a_reference_naming_the_registry_host_still_counts_as_in_use(
    running: str,
) -> None:
    """What a cluster lists is the full reference; the registry's own listing carries no host."""
    tags = [
        _tag("new", 1),
        _tag("sha256:old", 20),
        RegistryTag("team/app", "t-old", "sha256:old", NOW - timedelta(days=20)),
    ]
    plan = _plan(tags, in_use={running})
    assert plan.remove_from_primary == []
