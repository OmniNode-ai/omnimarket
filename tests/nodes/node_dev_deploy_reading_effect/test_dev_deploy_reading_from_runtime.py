# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reading answers from what the dev runtime runs (OMN-28342): kept settings copy, base label, ready pod."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.model_reading import EnumReadingVerdict as V
from omnimarket.models.overlay_store.model_overlay_store import (
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_dev_deploy_reading_effect import (
    runtime_dev_deploy_reading as cli,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.adapters.adapter_lab_facts import (
    OnexDevDeploySource,
    registry_address,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    NODE_NAME,
    KeptCopyUnreadError,
    load_reading_overlay,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_dev_deploy_reading_effect.dev_deploy_effect_support import (
    document,
    overlay,
)
from tests.nodes.node_dev_deploy_reading_effect.test_dev_deploy_onex_dev_source import (
    RUNTIME,
    base_label,
    clone,
    hourly,
    namespace_answers,
)

__all__ = ["clone"]

pytestmark = pytest.mark.unit

WRITTEN = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)


def _keep(home: Path, overlay_id: str, content: dict[str, Any], at: datetime) -> None:
    FileOverlaySnapshot(home / ".local/state/onex/overlay-store").write(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            document=content,
            digest=document_digest(content),
            source_ref=f"{overlay_id}@test",
            loaded_at=at,
            loaded_by="test",
            revision=1,
        ),
        written_at=at,
    )


def _host(tmp_path: Path, *, written_at: datetime = WRITTEN) -> dict[str, str]:
    """A host that declares no settings store and keeps a copy of the record, bound one hour."""
    home = tmp_path / "home"
    _keep(
        home,
        "overlay_store_keep_list",
        {"kept": {NODE_NAME: {"stale_after_s": 3600, "on_stale": "read"}}},
        written_at,
    )
    _keep(home, NODE_NAME, document(), written_at)
    older = tmp_path / "roots" / NODE_NAME
    older.mkdir(parents=True)
    stale = document(publish={**document()["publish"], "lane": "the-older-file"})
    (older / "overlay.yaml").write_text(json.dumps(stale), encoding="utf-8")
    return {"HOME": str(home), "ONEX_SKILL_OVERLAY_ROOTS": str(older.parent)}


def _declare(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)


def test_reading_kept_record_is_taken_over_the_older_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _host(tmp_path)
    _declare(monkeypatch, env)
    got = load_reading_overlay(env, now=WRITTEN + timedelta(minutes=59))
    assert got.publish.lane == "dev-deploy-reading"


def test_reading_kept_record_past_its_bound_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _host(tmp_path)
    _declare(monkeypatch, env)
    with pytest.raises(KeptCopyUnreadError) as refused:
        load_reading_overlay(env, now=WRITTEN + timedelta(minutes=61))
    assert f"{env['HOME']}/.local/state/onex/overlay-store/{NODE_NAME}" in str(
        refused.value
    )


def test_reading_kept_record_absent_is_refused_and_no_file_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {**_host(tmp_path), "HOME": str(tmp_path / "empty")}
    _declare(monkeypatch, env)
    with pytest.raises(KeptCopyUnreadError, match="is absent"):
        load_reading_overlay(env, now=WRITTEN)


def test_reading_kept_record_absent_reads_unknown_from_the_command_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _declare(monkeypatch, {**_host(tmp_path), "HOME": str(tmp_path / "empty")})
    assert cli.main(["read"]) == 3
    events = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [e["body"]["verdict"] for e in events] == ["UNKNOWN"]
    assert events[0]["body"]["reasons"][0].startswith("settings-unread:the kept copy ")
    assert NODE_NAME in events[0]["body"]["reasons"][0]


def test_reading_base_commit_is_the_labels_not_the_tags(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"], tag="20261108T090017Z-deadbeef")
    result = hourly(clone, answers, InMemoryLedger())
    assert result.verdict is V.WORKING
    assert answers["labels_asked"] == [
        ("omninode/omninode-runtime", "20261108T090017Z-deadbeef")
    ]


@pytest.mark.parametrize(
    ("base", "cause"),
    [
        (None, "records no com.omninode.dev_build.runtime_base label"),
        (OSError("refused"), "labels are unread (OSError)"),
        ("team/omninode-runtime:20261108T080000Z-abcdef12", "names no omnibase"),
    ],
)
def test_reading_base_commit_absent_or_unread_is_unknown_with_the_cause(
    clone: dict[str, str], base: object, cause: str
) -> None:
    # The tag's 8 hex is a commit the clone holds: it is still never taken.
    answers = namespace_answers(clone["new"])
    answers["base"] = base
    result = hourly(clone, answers, InMemoryLedger())
    assert result.verdict is V.UNKNOWN
    assert cause in result.reasons[0]


def test_reading_base_commit_is_read_by_the_running_pods_digest() -> None:
    sha = "a" * 40
    image = "registry.test/team/omninode-runtime:20261108T090017Z-bbbbbbbb"
    digest = "registry.test/team/omninode-runtime@sha256:" + "1" * 64
    asked: list[tuple[str, str]] = []

    class Registry:
        def image_labels(self, repository: str, tag: str) -> dict[str, str]:
            asked.append((repository, tag))
            return {"com.omninode.dev_build.runtime_base": base_label(sha)}

    def run(argv: Sequence[str], _stdin: bytes | None, _timeout: int) -> Any:
        import subprocess

        from tests.nodes.node_dev_deploy_reading_effect.test_dev_deploy_onex_dev_source import (
            deploy_json,
            pod_json,
        )

        if argv[0] == "git":
            out = sha
        elif "pods" in argv:
            out = json.dumps({"items": [pod_json(image, digest=digest)]})
        else:
            out = deploy_json(image)
        return subprocess.CompletedProcess(list(argv), 0, out.encode(), b"")

    source = OnexDevDeploySource(
        overlay().deploy_agent,
        overlay().merges,
        {"TEST_CLONE": "/x"},
        run,
        lambda _url, _timeout: Registry(),
    )
    facts, reason = source.read_facts("build_context", "repo-a", "TEST_CLONE")
    assert reason is None
    assert facts is not None
    assert asked == [("team/omninode-runtime", "sha256:" + "1" * 64)]


def test_reading_base_commit_registry_answers_at_the_hosts_mirror(
    tmp_path: Path,
) -> None:
    mirrors = tmp_path / "registries.yaml"
    mirrors.write_text(
        'mirrors:\n  "registry.test:5000":\n    endpoint:\n      - "http://mirror.test:5000"\n',
        encoding="utf-8",
    )
    settings = overlay().deploy_agent.model_copy(
        update={"registry_mirrors_path": str(mirrors)}
    )
    assert registry_address(settings, "registry.test:5000") == "http://mirror.test:5000"
    assert registry_address(settings, "other.test") == "http://other.test"


def test_reading_ready_pod_that_is_not_ready_reads_not_serving(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    answers["ready"] = False
    result = hourly(clone, answers, InMemoryLedger())
    assert result.verdict is V.NOT_WORKING
    assert any(r.startswith("probe-") for r in result.reasons)


def test_reading_ready_pod_serves_and_no_address_is_asked(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    answers[RUNTIME] = OSError("connection refused")
    result = hourly(clone, answers, InMemoryLedger())
    assert result.verdict is V.WORKING
    assert answers["fetched"] == []


def test_reading_ready_pod_none_runs_the_read_tag_is_unknown(
    clone: dict[str, str],
) -> None:
    answers = namespace_answers(clone["new"])
    answers["pods"] = []
    result = hourly(clone, answers, InMemoryLedger())
    assert result.verdict is V.UNKNOWN
    assert any("no dev runtime pod runs" in r for r in result.reasons)
