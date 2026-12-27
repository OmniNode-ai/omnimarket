# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unused image goes early only when a registry answers for it (OMN-28167)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_lab_disk_hygiene import (
    HandlerLabDiskHygiene,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_deployment import (
    ModelLabDiskHygieneDeployment,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_request import (
    ModelLabDiskHygieneRequest,
)

pytestmark = pytest.mark.unit

NOW = datetime(2030, 1, 2, 12, 0, tzinfo=UTC)
OLD = "2030-01-01T00:00:00.000000001Z"  # 36 h before NOW
NEW = "2030-01-02T06:00:00Z"
HELD = "registry.example/app@sha256:" + "a" * 64


def _image(
    ident: str,
    created: str = OLD,
    digests: list[str] | None = None,
    tags: list[str] | None = None,
) -> str:
    return "\t".join(
        [ident, created, json.dumps(digests or []), json.dumps(tags or [])]
    )


class _Host:
    def __init__(
        self,
        images: list[str],
        used: tuple[str, ...] = (),
        answers: tuple[str, ...] = (HELD,),
        broken: str = "",
    ) -> None:
        self.images, self.used = images, used
        self.answers, self.broken = answers, broken
        self.calls: list[list[str]] = []
        self.names = {name for line in images for name in _names(line)}

    def _remove(self, names: list[str]) -> int:
        """As Docker 29 answers: a repository's last tag takes its digest name with it."""
        code = 0
        for name in names:
            if name not in self.names:
                code = 1  # No such image
                continue
            self.names.remove(name)
            repo = name.rsplit(":", 1)[0]
            if "@" not in name and not any(
                n.startswith(f"{repo}:") for n in self.names
            ):
                self.names = {n for n in self.names if not n.startswith(f"{repo}@")}
        return code

    def run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        out, code = "", 0
        if argv[1] == "version":
            out = "29.8.1\n"
        elif argv[1:3] == ["image", "ls"]:
            code = int(self.broken == "ls")
            out = "".join(f"{line.split(chr(9))[0]}\n" for line in self.images)
        elif argv[1:3] == ["image", "inspect"]:
            out = "\n".join(self.images)
        elif argv[1:3] == ["ps", "-aq"]:
            code = int(self.broken == "ps")
            out = "".join(f"c{i}\n" for i, _ in enumerate(self.used))
        elif argv[1:3] == ["inspect", "--format"] and argv[3] == "{{.Image}}":
            code = int(self.broken == "inspect")
            out = "" if code else "".join(f"{u}\n" for u in self.used)
        elif argv[1:3] == ["image", "rm"]:
            code = self._remove(argv[3:])
        elif argv[1:3] == ["manifest", "inspect"]:
            code = int(argv[-1] not in self.answers)
        return subprocess.CompletedProcess(argv, code, out, "refused" if code else "")

    @property
    def removals(self) -> list[list[str]]:
        return [c[3:] for c in self.calls if c[1:3] == ["image", "rm"]]


def _names(line: str) -> list[str]:
    _, _, digests, tags = line.split("\t")
    return [*json.loads(tags), *json.loads(digests)]


def _handle(tmp: Path, host: _Host, hours: int | None = 12, **request: Any) -> Any:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    return HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment(
            "census.yaml", registry_held_image_unused_hours=hours
        ),
        run=host.run,
        disk_free=lambda _: 1,
        which=lambda name: name,
        now=lambda: NOW,
    ).handle(ModelLabDiskHygieneRequest(tmp, **request))


def test_an_old_unused_image_a_registry_answers_for_is_removed_by_its_tags(
    tmp_path: Path,
) -> None:
    tags = ["registry.example/app:t1", "registry.example/app:t2"]
    host = _Host([_image("sha256:1", digests=[HELD], tags=tags)])
    result = _handle(tmp_path, host)
    # Naming the digest too makes Docker delete the image and then exit 1.
    assert host.removals == [tags]
    assert host.names == set()
    assert result.errors == ()
    assert result.removed_images == ("sha256:1",)


def test_an_old_unused_image_with_no_tag_is_removed_by_its_digest(
    tmp_path: Path,
) -> None:
    host = _Host([_image("sha256:1", digests=[HELD])])
    result = _handle(tmp_path, host)
    assert host.removals == [[HELD]]
    assert host.names == set()
    assert result.errors == ()
    assert result.removed_images == ("sha256:1",)


def test_unread_container_images_remove_no_image_early(tmp_path: Path) -> None:
    host = _Host(
        [_image("sha256:1", digests=[HELD])], used=("sha256:1",), broken="inspect"
    )
    result = _handle(tmp_path, host)
    assert host.removals == []
    assert result.removed_images == ()
    assert result.errors


@pytest.mark.parametrize(
    "line",
    [
        _image("sha256:1", tags=["built-here:latest"]),  # no registry holds it
        _image("sha256:1", created=NEW, digests=[HELD]),  # younger than the bar
        _image("sha256:1", digests=["gone.example/app@sha256:" + "b" * 64]),
    ],
)
def test_an_image_not_proven_held_or_too_young_is_left_to_the_longer_bar(
    tmp_path: Path, line: str
) -> None:
    host = _Host([line])
    result = _handle(tmp_path, host)
    assert host.removals == []
    assert result.removed_images == ()
    # The prune every host already runs is unchanged.
    prune = [c for c in host.calls if c[1:3] == ["image", "prune"]]
    assert prune[0][-1] == "until=48h"


def test_an_image_a_container_uses_is_kept(tmp_path: Path) -> None:
    host = _Host([_image("sha256:1", digests=[HELD])], used=("sha256:1",))
    _handle(tmp_path, host)
    assert host.removals == []


@pytest.mark.parametrize("broken", ["ls", "ps"])
def test_an_unreadable_engine_removes_no_image_early(
    tmp_path: Path, broken: str
) -> None:
    host = _Host([_image("sha256:1", digests=[HELD])], broken=broken)
    result = _handle(tmp_path, host)
    assert host.removals == []
    assert result.errors


def test_a_dry_run_lists_and_removes_nothing(tmp_path: Path) -> None:
    host = _Host([_image("sha256:1", digests=[HELD])])
    result = _handle(tmp_path, host, dry_run=True)
    assert host.removals == []
    assert result.removed_images == ("sha256:1",)


def test_no_declared_age_reads_no_image(tmp_path: Path) -> None:
    host = _Host([_image("sha256:1", digests=[HELD])])
    _handle(tmp_path, host, hours=None)
    assert [c for c in host.calls if c[1:3] == ["image", "ls"]] == []


def test_the_build_cache_size_is_the_declared_one(tmp_path: Path) -> None:
    (tmp_path / "census.yaml").write_text("lanes: {}\n")
    host = _Host([])
    HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml", build_cache_max_gb=7),
        run=host.run,
        disk_free=lambda _: 1,
        which=lambda name: name,
    ).handle(ModelLabDiskHygieneRequest(tmp_path))
    builder = [c for c in host.calls if c[1:3] == ["builder", "prune"]]
    assert builder[0][-1] == "7gb"


@pytest.mark.parametrize(
    "name", ["registry_held_image_unused_hours", "build_cache_max_gb"]
)
def test_a_value_of_zero_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match=name):
        ModelLabDiskHygieneDeployment("census.yaml", **{name: 0})
