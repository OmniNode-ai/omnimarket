# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The registry removal step, on planted builds: an old one goes; used, young and unread ones stay (OMN-28167).

Each store is a registry's file layout in a temporary folder, served by a local stand-in for the delete and head calls.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_registry_images import (
    RegistryRemovalReport,
    read_registry,
    remove_approved_images,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_registry_images import (
    ModelRegistryKeep,
    ModelRegistryStoreRemoval,
)

pytestmark = pytest.mark.unit

NOW = datetime(2030, 1, 30, tzinfo=UTC)
REPO = "team/app"


def digest_of(name: str) -> str:
    return "sha256:" + hashlib.sha256(name.encode()).hexdigest()


class Store:
    """One registry's files. A build is named here by a short word; its digest is that word's hash."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.v2 = root / "docker" / "registry" / "v2"
        self.manifests = self.v2 / "repositories" / REPO / "_manifests"
        self.deleted: list[str] = []
        self.deletes_allowed = True

    def _link(self, folder: Path, digest: str, days: float) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / "link"
        link.write_text(digest)
        when = NOW.timestamp() - days * 86400
        os.utime(link, (when, when))

    def plant(
        self, name: str, days: float, *, tag: bool = True, children: Sequence[str] = ()
    ) -> None:
        digest = digest_of(name)
        manifest: dict[str, Any] = {"schemaVersion": 2}
        if children:
            manifest["manifests"] = [{"digest": digest_of(c)} for c in children]
        hexed = digest.removeprefix("sha256:")
        data = self.v2 / "blobs" / "sha256" / hexed[:2] / hexed
        data.mkdir(parents=True, exist_ok=True)
        (data / "data").write_text(json.dumps(manifest))
        self._link(self.manifests / "revisions" / "sha256" / hexed, digest, days)
        if tag:
            self.tag(name, name, days)

    def tag(self, tag: str, name: str, days: float) -> None:
        self._link(self.manifests / "tags" / tag / "current", digest_of(name), days)

    def has(self, name: str) -> bool:
        hexed = digest_of(name).removeprefix("sha256:")
        return (self.manifests / "revisions" / "sha256" / hexed / "link").is_file()

    def delete(self, digest: str) -> bool:
        hexed = digest.removeprefix("sha256:")
        link = self.manifests / "revisions" / "sha256" / hexed / "link"
        if not link.is_file():
            return False
        link.unlink()
        for tag in (self.manifests / "tags").iterdir():
            current = tag / "current" / "link"
            if current.is_file() and current.read_text() == digest:
                current.unlink()
        self.deleted.append(digest)
        return True


def _handler(store: Store) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def _reply(self, code: int) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            hexed = self.path.rsplit(":", 1)[-1]
            link = store.manifests / "revisions" / "sha256" / hexed / "link"
            self._reply(200 if link.is_file() else 404)

        def do_DELETE(self) -> None:
            if not store.deletes_allowed:
                self._reply(405)
                return
            self._reply(202 if store.delete(self.path.rsplit("/", 1)[-1]) else 404)

    return Handler


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[dict[str, tuple[Store, str]]]:
    out: dict[str, tuple[Store, str]] = {}
    servers = []
    for name in ("primary", "copy"):
        store = Store(tmp_path / name)
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(store))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        out[name] = (store, f"http://127.0.0.1:{server.server_address[1]}")
    yield out
    for server in servers:
        server.shutdown()


class Host:
    """The commands the step runs: images in use, free space and garbage collection."""

    def __init__(self, in_use: Sequence[str] = ("elsewhere/other:1",)) -> None:
        self.in_use = list(in_use)
        self.in_use_reads: list[list[str]] = []
        self.free = [1000, 4000]
        self.reclaims = 0
        self.fail = ""

    def __call__(
        self, argv: Sequence[str], **_: Any
    ) -> subprocess.CompletedProcess[str]:
        command = argv[0]
        out = ""
        if command == "in-use":
            out = "\n".join(
                self.in_use_reads.pop(0) if self.in_use_reads else self.in_use
            )
        elif command == "free":
            out = str(self.free[min(self.reclaims, 1)])
        elif command == "gc":
            self.reclaims += 1
        return subprocess.CompletedProcess(
            list(argv), 1 if command == self.fail else 0, out, ""
        )


def _used() -> Host:
    return Host(in_use=[f"registry.invalid:30500/{REPO}:used"])


def _plant(stores: dict[str, tuple[Store, str]]) -> None:
    """The same builds in both stores: one old, one old and in use, and a newer one."""
    for store, _ in stores.values():
        store.plant("old", 30)
        store.plant("used", 40)
        store.plant("newest", 10)


def _tsv(path: Path, names: Sequence[str | tuple[str, str]]) -> str:
    """The list shape: a header, then one build per line; ``-`` is a build with no tag."""
    rows = ["repository\tlast_push\tmanifest_digest\ttags"]
    for entry in names:
        name, tags = entry if isinstance(entry, tuple) else (entry, entry)
        rows.append(f"{REPO}\t2030-01-01T00:00Z\t{digest_of(name)}\t{tags}")
    path.write_text("\n".join(rows) + "\n")
    return str(path)


def _run(
    tmp_path: Path,
    stores: dict[str, tuple[Store, str]],
    host: Host,
    *,
    store: str = "copy",
    listed: Sequence[str | tuple[str, str]] = ("old",),
    held: Sequence[str] = (),
    enabled: bool = True,
    dry_run: bool = False,
    sha: str = "",
    push_times_file: str = "",
    list_made_days_ago: float = 0,
) -> RegistryRemovalReport | None:
    approved = _tsv(tmp_path / "go.tsv", listed)
    removal = ModelRegistryStoreRemoval(
        delete_url=stores[store][1],
        store_root=str(stores[store][0].root),
        approved_list=approved,
        approved_sha256=sha or hashlib.sha256(Path(approved).read_bytes()).hexdigest(),
        space_argv=("free",),
        reclaim_argv=("gc",),
        held_list=_tsv(tmp_path / "held.tsv", held),
        push_times_file=push_times_file,
        list_made_at=NOW.timestamp() - list_made_days_ago * 86400
        if list_made_days_ago
        else 0,
        enabled=enabled,
    )
    rule = ModelRegistryKeep(
        primary_url=stores["primary"][1],
        copy_url=stores["copy"][1],
        newest_tags_per_repo=1,
        keep_days=3,
        in_use_argv=("in-use",),
        read_timeout_seconds=5,
        command_timeout_seconds=5,
        **{f"remove_{store}": removal},
    )
    return remove_approved_images(rule, run=host, now=lambda: NOW, dry_run=dry_run)


def _removed(*names: str) -> list[str]:
    return [f"{REPO}@{digest_of(n)}" for n in names]


def test_planted_old_goes_while_used_young_and_unread_stay(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    copy = stores["copy"][0]
    copy.plant("young", 1, tag=False)
    copy.plant("unread", 35)
    report = _run(
        tmp_path,
        stores,
        _used(),
        listed=("old", "used", ("young", "-"), "unread"),
        held=("unread",),
    )
    assert report is not None
    assert report.removed == _removed("old")
    assert dict(report.kept) == {
        "in_use": 1,
        "young": 1,
        "held_unread": 1,
        "not_in_store": 0,
    }
    assert not copy.has("old")
    assert all(copy.has(n) for n in ("used", "young", "unread", "newest"))
    assert stores["primary"][0].has("old")
    assert report.report()["freed_bytes"] == 3000
    assert report.errors == []


def test_removal_is_off_unless_the_deployment_enables_it(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    assert _run(tmp_path, stores, _used(), enabled=False) is None
    default = ModelRegistryStoreRemoval(
        delete_url="http://x",
        store_root="r",
        approved_list="l",
        approved_sha256="s",
        space_argv=("free",),
        reclaim_argv=("gc",),
    )
    assert default.enabled is False
    assert stores["copy"][0].deleted == stores["primary"][0].deleted == []


def test_each_build_is_checked_again_right_before_its_delete(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    """Unused while the pass works the list out, named by the cluster when its turn comes."""
    _plant(stores)
    host = Host(
        in_use=[f"registry.invalid/{REPO}:old", f"registry.invalid/{REPO}:used"]
    )
    unused = [f"registry.invalid/{REPO}:used"]
    host.in_use_reads = [unused, unused]
    report = _run(tmp_path, stores, host)
    assert report is not None
    assert report.removed == []
    assert report.kept["in_use"] == 1


def test_a_build_with_no_tag_is_removed_by_its_digest(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    stores["copy"][0].plant("untagged", 30, tag=False)
    report = _run(tmp_path, stores, _used(), listed=("old", ("untagged", "-")))
    assert report is not None
    assert sorted(report.removed) == sorted(_removed("old", "untagged"))


def test_the_primary_goes_only_after_the_copy(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    first = _run(tmp_path, stores, _used(), store="primary")
    assert first is not None
    assert first.removed == []
    assert first.kept["copy_not_removed_first"] == 1
    _run(tmp_path, stores, _used())
    second = _run(tmp_path, stores, _used(), store="primary")
    assert second is not None
    assert second.removed == _removed("old")


def test_both_stores_cannot_be_enabled_together() -> None:
    fields: dict[str, Any] = {
        "delete_url": "http://x",
        "store_root": "r",
        "approved_list": "l",
        "approved_sha256": "s",
        "space_argv": ("free",),
        "reclaim_argv": ("gc",),
        "enabled": True,
    }
    removal = ModelRegistryStoreRemoval(**fields)
    with pytest.raises(ValueError, match="one registry at a time"):
        ModelRegistryKeep(
            primary_url="http://p",
            copy_url="http://c",
            newest_tags_per_repo=1,
            keep_days=3,
            in_use_argv=("i",),
            read_timeout_seconds=1,
            command_timeout_seconds=1,
            remove_copy=removal,
            remove_primary=removal,
        )
    with pytest.raises(ValueError, match="untagged"):
        ModelRegistryStoreRemoval(
            **{**fields, "reclaim_argv": ("gc", "--delete-untagged")}
        )


@pytest.mark.parametrize("change", ["another_build", "another_tag"])
def test_a_list_longer_than_the_approved_one_stops_the_whole_pass(
    tmp_path: Path, stores: dict[str, tuple[Store, str]], change: str
) -> None:
    _plant(stores)
    copy = stores["copy"][0]
    if change == "another_build":
        copy.plant("another_old", 35)
    else:
        copy.tag("release", "old", 30)
    report = _run(tmp_path, stores, _used())
    assert report is not None
    assert report.refused == (
        "the list worked out now has 1 builds the approved list does not"
    )
    assert copy.deleted == []


def test_a_build_that_only_aged_since_the_list_stops_it_unless_its_time_is_given(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    """Pushed four days ago: young when a list was made two days ago, past the bar now, and on no list."""
    _plant(stores)
    copy = stores["copy"][0]
    copy.plant("aged", 4, tag=False)
    strict = _run(tmp_path, stores, _used())
    assert strict is not None
    assert strict.refused.startswith("the list worked out now has 1 builds")
    dated = _run(tmp_path, stores, _used(), list_made_days_ago=2)
    assert dated is not None
    assert dated.removed == _removed("old")
    assert copy.has("aged")


def test_fewer_builds_than_the_approved_list_is_no_stop(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    report = _run(tmp_path, stores, _used(), listed=("old", "used", "long_gone"))
    assert report is not None
    assert report.removed == _removed("old")
    assert report.kept["not_in_store"] == 1


def test_a_whole_repository_held_as_unread_stays(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    held = tmp_path / "whole.tsv"
    held.write_text(f"repository\tmanifest_digest\n{REPO}\n")
    approved = _tsv(tmp_path / "go.tsv", ("old",))
    removal = ModelRegistryStoreRemoval(
        delete_url=stores["copy"][1],
        store_root=str(stores["copy"][0].root),
        approved_list=approved,
        approved_sha256=hashlib.sha256(Path(approved).read_bytes()).hexdigest(),
        space_argv=("free",),
        reclaim_argv=("gc",),
        held_list=str(held),
        enabled=True,
    )
    rule = ModelRegistryKeep(
        primary_url=stores["primary"][1],
        copy_url=stores["copy"][1],
        newest_tags_per_repo=1,
        keep_days=3,
        in_use_argv=("in-use",),
        read_timeout_seconds=5,
        command_timeout_seconds=5,
        remove_copy=removal,
    )
    report = remove_approved_images(rule, run=_used(), now=lambda: NOW, dry_run=False)
    assert report is not None
    assert report.removed == []
    assert report.kept["held_unread"] == 1


def test_a_copy_judges_age_by_the_primary_push_times_when_given(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    times = tmp_path / "push.tsv"
    times.write_text(
        "repository\tmanifest_digest\tpushed\n"
        f"{REPO}\t{digest_of('old')}\t{NOW.timestamp() - 3600}\n"
    )
    report = _run(
        tmp_path,
        stores,
        _used(),
        listed=("old", "newest"),
        dry_run=True,
        push_times_file=str(times),
    )
    assert report is not None
    assert report.removed == _removed("newest")
    assert report.kept["young"] == 1


def test_an_index_and_its_platform_manifests_stay_while_one_is_in_use(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    copy = stores["copy"][0]
    copy.plant("amd", 50, tag=False)
    copy.plant("arm", 50, tag=False)
    copy.plant("multi", 50, children=("amd", "arm"))
    listed = ("old", "multi", ("amd", "-"), ("arm", "-"))
    pulled = Host(
        in_use=[
            f"registry.invalid/{REPO}@{digest_of('arm')}",
            f"registry.invalid/{REPO}:used",
        ]
    )
    kept = _run(tmp_path, stores, pulled, listed=listed)
    assert kept is not None
    assert kept.removed == _removed("old")
    assert all(copy.has(n) for n in ("multi", "amd", "arm"))
    gone = _run(tmp_path, stores, _used(), listed=listed)
    assert gone is not None
    assert gone.removed[0] == _removed("multi")[0]
    assert not any(copy.has(n) for n in ("multi", "amd", "arm"))


@pytest.mark.parametrize(
    ("sha", "fail", "refused"),
    [
        ("0" * 64, "", "approved list does not match its pinned SHA-256"),
        ("", "in-use", "images in use unread"),
        ("", "free", "free space unread"),
    ],
)
def test_a_reading_that_fails_removes_nothing(
    tmp_path: Path,
    stores: dict[str, tuple[Store, str]],
    sha: str,
    fail: str,
    refused: str,
) -> None:
    _plant(stores)
    host = _used()
    host.fail = fail
    report = _run(tmp_path, stores, host, sha=sha)
    assert report is not None
    assert report.refused == refused
    assert stores["copy"][0].deleted == []


def test_a_store_that_cannot_be_read_removes_nothing(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    hexed = digest_of("newest").removeprefix("sha256:")
    (stores["copy"][0].v2 / "blobs" / "sha256" / hexed[:2] / hexed / "data").unlink()
    report = _run(tmp_path, stores, _used())
    assert report is not None
    assert report.refused == "registry unread (FileNotFoundError)"
    assert stores["copy"][0].deleted == []


def test_a_registry_that_refuses_deletes_stops_the_step(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    stores["copy"][0].deletes_allowed = False
    report = _run(tmp_path, stores, _used())
    assert report is not None
    assert report.removed == []
    assert report.refused == "delete refused by the registry: HTTP 405"


def test_dry_run_names_what_would_go_and_deletes_nothing(
    tmp_path: Path, stores: dict[str, tuple[Store, str]]
) -> None:
    _plant(stores)
    host = _used()
    report = _run(tmp_path, stores, host, dry_run=True)
    assert report is not None
    assert report.removed == _removed("old")
    assert stores["copy"][0].deleted == []
    assert host.reclaims == 0


def test_the_listing_follows_the_catalogue_pages_a_registry_serves() -> None:
    """A registry of version 2.8 refuses a page above 1000 and names the next page in a Link header."""

    class Paged(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            code, value, link = 200, {}, ""
            if "n=100000" in self.path:
                code = 400
            elif self.path == "/v2/_catalog?n=1000":
                value = {"repositories": []}
                link = '</v2/_catalog?last=a&n=1000>; rel="next"'
            elif self.path.startswith("/v2/_catalog"):
                value = {"repositories": [REPO]}
            else:  # the repository whose last tag was removed
                code = 404
            body = json.dumps(value).encode()
            self.send_response(code)
            if link:
                self.send_header("Link", link)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Paged)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert read_registry(f"http://127.0.0.1:{server.server_address[1]}", 5) == []
    finally:
        server.shutdown()
