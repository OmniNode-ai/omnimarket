# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image registry's tag keep rule names only what another copy is proven to hold (OMN-28167)."""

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

from omnimarket.nodes.node_lab_disk_hygiene_effect import runtime_lab_disk_hygiene_tick
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_lab_disk_hygiene import (
    HandlerLabDiskHygiene,
    load_deployment_overlay,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.registry_keep import (
    RegistryTag,
    in_use_names,
    plan_registry_keep,
    read_registry,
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


def test_same_digest_in_another_repository_is_not_a_second_copy() -> None:
    tags = [_tag("new", 1), _tag("old", 20)]
    other = RegistryTag("team/other", "t-old", "old", NOW - timedelta(days=20))
    plan = _plan(tags, copy=[tags[0], other])
    assert plan.remove_from_primary == []
    assert plan.kept.get("no_second_copy") == 1


def _census(_url: str, _seconds: float) -> list[RegistryTag]:
    return _tags()


def _wired_handler(
    tmp: Path, *, rule: ModelRegistryKeep, census: Any, in_use_out: str = ""
) -> tuple[HandlerLabDiskHygiene, list[list[str]]]:
    """The handler as the tick holds it, with every engine command recorded."""
    (tmp / "census.yaml").write_text("lanes: {}\n")
    argv_log: list[list[str]] = []

    def engine(argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        argv_log.append(argv)
        out = ""
        if argv[:2] == ["docker", "version"]:
            out = "29.8.1\n"
        elif argv == list(rule.in_use_argv):
            out = in_use_out
        return subprocess.CompletedProcess(argv, 0, out, "")

    handler = HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml", registry_keep=rule),
        run=engine,
        disk_free=lambda _: 1,
        which=lambda name: name,
        now=lambda: NOW,
        hostname=lambda: "registry-host",
        registry_census=census,
    )
    return handler, argv_log


def _handler_run(
    tmp: Path,
    *,
    rule: ModelRegistryKeep,
    census: Any,
    in_use_out: str = "",
    dry_run: bool = True,
) -> tuple[Any, list[list[str]]]:
    handler, argv_log = _wired_handler(
        tmp, rule=rule, census=census, in_use_out=in_use_out
    )
    result = handler.handle(ModelLabDiskHygieneRequest(tmp, dry_run=dry_run))
    return result, argv_log


def _tags() -> list[RegistryTag]:
    return [_tag("new", 1), _tag("old", 20)]


def test_handler_uses_the_in_use_list(tmp_path: Path) -> None:
    result, _ = _handler_run(
        tmp_path,
        rule=_rule(),
        census=_census,
        in_use_out="team/app:t-old\n",
    )
    assert result.registry_plan is not None
    assert result.registry_plan["remove_from_primary"] == []


def test_handler_reads_the_copy_separately(tmp_path: Path) -> None:
    def census(url: str, seconds: float) -> list[RegistryTag]:
        return _tags() if "primary" in url else [_tag("new", 1)]

    result, _ = _handler_run(tmp_path, rule=_rule(), census=census)
    assert result.registry_plan is not None
    assert result.registry_plan["remove_from_primary"] == []


def test_handler_reads_the_archive_list(tmp_path: Path) -> None:
    archive = tmp_path / "archive.txt"
    archive.write_text("old\n")
    result, _ = _handler_run(
        tmp_path,
        rule=_rule(archive_list=str(archive)),
        census=_census,
    )
    assert result.registry_plan is not None
    assert result.registry_plan["remove_from_copy"] == ["team/app:t-old"]


def test_handler_removes_nothing_from_the_engine(tmp_path: Path) -> None:
    result, argv_log = _handler_run(
        tmp_path, rule=_rule(), census=_census, dry_run=False
    )
    assert result.registry_plan is not None
    assert result.registry_plan["remove_from_primary"] == ["team/app:t-old"]
    assert all("team/app" not in element for argv in argv_log for element in argv)
    assert not any(
        "rmi" in argv or (argv[:2] == ["docker", "image"] and "rm" in argv)
        for argv in argv_log
    )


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


def test_overlay_keeps_registry_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        'census_path: census.yaml\nregistry_keep:\n  host: registry-host\n  primary_url: http://primary.invalid:5000\n  copy_url: http://copy.invalid:5000\n  newest_tags_per_repo: 1\n  keep_days: 7\n  in_use_argv: [list-images]\n  read_timeout_seconds: 5\n  archive_list: ""\n'
    )
    monkeypatch.setenv("OMNIMARKET_LAB_DISK_HYGIENE_OVERLAY", str(overlay))
    loaded = load_deployment_overlay()
    assert loaded is not None
    assert loaded.registry_keep == _rule()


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


def test_tick_prints_registry_plan_lists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The six-hourly tick's line is the only place its reading is seen, so it names the tags."""
    handler, _ = _wired_handler(tmp_path, rule=_rule(), census=_census)
    code = runtime_lab_disk_hygiene_tick.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")],
        handler=handler,
    )
    assert code == 0
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["registry_plan"]["remove_from_primary"] == ["team/app:t-old"]


def test_an_unreadable_archive_list_names_nothing_for_the_copy(tmp_path: Path) -> None:
    result, _ = _handler_run(
        tmp_path,
        rule=_rule(archive_list=str(tmp_path / "absent.txt")),
        census=_census,
    )
    assert result.registry_plan is None
    assert any("registry keep" in str(error) for error in result.errors)
