# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image registry's tag keep rule names only what another copy is proven to hold, and removes nothing (OMN-28167)."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers import (
    handler_registry_images,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_registry_images import (
    HandlerRegistryImages,
    RegistryTag,
    in_use_names,
    plan_registry_keep,
    read_registry,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_registry_images import (
    ModelRegistryImagesRequest,
    ModelRegistryKeep,
)

pytestmark = pytest.mark.unit

NOW = datetime(2030, 1, 30, tzinfo=UTC)


def _tag(digest: str, days: float, repo: str = "team/app") -> RegistryTag:
    return RegistryTag(repo, f"t-{digest}", digest, NOW - timedelta(days=days))


def _rule(**fields: Any) -> ModelRegistryKeep:
    return ModelRegistryKeep(
        **{
            "primary_url": "http://primary.invalid:5000",
            "copy_url": "http://copy.invalid:5000",
            "newest_tags_per_repo": 1,
            "keep_days": 7,
            "in_use_argv": ("list-images",),
            "read_timeout_seconds": 5,
            "command_timeout_seconds": 5,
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


def _handle(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rule: ModelRegistryKeep,
    in_use_out: str = "",
    in_use_code: int = 0,
    copy: list[RegistryTag] | None = None,
) -> tuple[Any, list[list[str]]]:
    argv_log: list[list[str]] = []
    tags = [_tag("new", 1), _tag("old", 20)]

    def census(url: str, seconds: float) -> list[RegistryTag]:
        return copy if copy is not None and "copy" in url else tags

    def engine(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv_log.append(list(argv))
        return subprocess.CompletedProcess(list(argv), in_use_code, in_use_out, "")

    monkeypatch.setattr(handler_registry_images, "read_registry", census)
    monkeypatch.setattr(handler_registry_images, "run_command", engine)
    monkeypatch.setattr(handler_registry_images, "utc_now", lambda: NOW)
    result = HandlerRegistryImages().handle(ModelRegistryImagesRequest(rule))
    return result, argv_log


def test_the_operation_lists_by_tag_and_runs_no_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, argv_log = _handle(monkeypatch, rule=_rule())
    assert result.plan["remove_from_primary"] == ["team/app:t-old"]
    assert result.plan["remove_from_copy"] == []
    assert result.removal is None
    assert argv_log == [["list-images"]]


def test_an_unreadable_in_use_list_plans_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _ = _handle(monkeypatch, rule=_rule(), in_use_code=1)
    assert result.plan is None
    assert result.errors


def test_the_operation_uses_the_in_use_list(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = _handle(monkeypatch, rule=_rule(), in_use_out="team/app:t-old\n")
    assert result.plan["remove_from_primary"] == []


def test_the_operation_reads_the_copy_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _ = _handle(monkeypatch, rule=_rule(), copy=[_tag("new", 1)])
    assert result.plan["remove_from_primary"] == []


def test_the_operation_reads_the_archive_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "archive.txt"
    archive.write_text("old\n")
    result, _ = _handle(monkeypatch, rule=_rule(archive_list=str(archive)))
    assert result.plan["remove_from_copy"] == ["team/app:t-old"]


def test_an_unreadable_archive_list_plans_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = _handle(
        monkeypatch, rule=_rule(archive_list=str(tmp_path / "absent.txt"))
    )
    assert result.plan is None
    assert any("registry keep" in error for error in result.errors)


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


def test_same_digest_in_another_repository_is_not_a_second_copy() -> None:
    tags = [_tag("new", 1), _tag("old", 20)]
    other = RegistryTag("team/other", "t-old", "old", NOW - timedelta(days=20))
    plan = _plan(tags, copy=[tags[0], other])
    assert plan.remove_from_primary == []
    assert plan.kept.get("no_second_copy") == 1


class _FakeRegistry(BaseHTTPRequestHandler):
    requests: list[tuple[str, str]] = []

    def log_message(self, *args: Any) -> None:
        pass

    def _send(self, payload: dict[str, Any], digest: str = "") -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if digest:
            self.send_header("Docker-Content-Digest", digest)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _handle(self) -> None:
        type(self).requests.append((self.command, self.path))
        path = self.path.split("?")[0]
        if path == "/v2/_catalog":
            self._send({"repositories": ["team/app"]})
        elif path == "/v2/team/app/tags/list":
            self._send({"tags": ["v1"]})
        elif path == "/v2/team/app/manifests/v1":
            self._send({"config": {"digest": "cfg-1"}}, digest="sha256:header-digest")
        elif path == "/v2/team/app/blobs/cfg-1":
            self._send({"created": "2030-01-01T00:00:00Z"})
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self) -> None:
        self._handle()

    def do_HEAD(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()


def _serve() -> tuple[ThreadingHTTPServer, str]:
    _FakeRegistry.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeRegistry)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_registry_reader_only_reads() -> None:
    server, url = _serve()
    try:
        read_registry(url, 5)
    finally:
        server.shutdown()
    assert _FakeRegistry.requests
    assert all(method == "GET" for method, _ in _FakeRegistry.requests)


def test_registry_reader_takes_digest_from_header() -> None:
    server, url = _serve()
    try:
        tags = read_registry(url, 5)
    finally:
        server.shutdown()
    assert [t.digest for t in tags] == ["sha256:header-digest"]


def test_untagged_in_use_reference_protects_latest_but_digest_does_not() -> None:
    assert "team/app:latest" in in_use_names({"registry.invalid:30500/team/app"})
    assert "team/app:latest" not in in_use_names(
        {"registry.invalid:30500/team/app@sha256:x"}
    )
    tags = [
        _tag("new", 1),
        RegistryTag("team/app", "latest", "old", NOW - timedelta(days=20)),
    ]
    assert (
        _plan(tags, in_use={"registry.invalid:30500/team/app"}).remove_from_primary
        == []
    )
    assert [
        t.ref
        for t in _plan(
            tags, in_use={"registry.invalid:30500/team/app@sha256:other"}
        ).remove_from_primary
    ] == ["team/app:latest"]
