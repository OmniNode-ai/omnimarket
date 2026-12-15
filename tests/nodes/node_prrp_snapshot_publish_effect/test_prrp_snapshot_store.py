# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The variables snapshot in the settings store: the publisher writes it, the fetch step reads it (OMN-25070).

A collaborator's GitHub login gets 403 on the organisation Actions variables, so the runner-placement hook
cannot build its own snapshot and a local file older than 24 hours refuses every workflow commit. The
publisher's twelve-hourly tick (a login that can read the variables) also writes the trimmed snapshot to the
settings store under the declared overlay ``prrp_variables_snapshot``; the fetch step puts a fresh store record in
the hook's file when that file is missing or stale. No secret goes in: only runner label variables are kept.
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_prrp_variables_snapshot_overlay import (
    ModelPrrpVariablesSnapshotOverlay,
)
from omnimarket.nodes.node_prrp_snapshot_publish_effect.handlers.handler_prrp_snapshot_fetch import (
    HandlerPrrpSnapshotFetch,
)
from omnimarket.nodes.node_prrp_snapshot_publish_effect.handlers.handler_prrp_snapshot_publish import (
    HandlerPrrpSnapshotPublish,
)
from omnimarket.nodes.node_prrp_snapshot_publish_effect.models import (
    ModelPrrpSnapshotFetchRequest,
    ModelPrrpSnapshotHost,
    ModelPrrpSnapshotPublishRequest,
)

pytestmark = pytest.mark.unit

DESTINATION = ".omninode/prrp/variables-snapshot.json"
# The gate as it really writes: every variable of the scope, a credential-shaped one among them.
GATE_WITH_EXTRA = """\
    import argparse, json
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--write-variables-snapshot", required=True)
    args = parser.parse_args()
    org = args.repo.split("/")[0]
    body = {
        "schema": 1,
        "captured_at": "2026-10-14T12:00:00Z",
        "visibility": {args.repo: "private"},
        "scopes": {
            "org:" + org: {
                "RUNNER": "[\\"self-hosted\\"]",
                "DEPLOY_TOKEN": "hunter2",
                "OMNI_FLEET_RUNS_ON_JSON": "[\\"lab\\"]",
            },
            "repo:" + args.repo: {},
        },
    }
    open(args.write_variables_snapshot, "w").write(json.dumps(body))
"""


def _script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _stamp(age_hours: float) -> str:
    return (NOW - timedelta(hours=age_hours)).strftime(STAMP)


def _record(age_hours: float) -> dict[str, Any]:
    return {
        "schema": 1,
        "captured_at": _stamp(age_hours),
        "visibility": {"OmniNode-ai/example_repo": "private"},
        "scopes": {
            "org:OmniNode-ai": {"OMNI_INFRA_FLEET_RUNS_ON_JSON": '["self-hosted"]'},
            "repo:OmniNode-ai/example_repo": {},
        },
    }


def _fetch_request(path: Path) -> ModelPrrpSnapshotFetchRequest:
    return ModelPrrpSnapshotFetchRequest(destination=path, max_age_hours=24.0)


def _fetch(store: Mapping[str, Any] | Exception, path: Path) -> Any:
    calls: list[int] = []

    def read_store() -> Mapping[str, Any]:
        calls.append(1)
        if isinstance(store, Exception):
            raise store
        return store

    handler = HandlerPrrpSnapshotFetch(read_store=read_store, now=lambda: NOW)
    result = handler.handle(_fetch_request(path))
    return result, len(calls)


def _publish_request(tmp_path: Path) -> ModelPrrpSnapshotPublishRequest:
    (tmp_path / "repos.yaml").write_text(
        "repositories:\n  - {name: infra, repo: OmniNode-ai/example_repo}\n"
    )
    (tmp_path / "home").mkdir()
    return ModelPrrpSnapshotPublishRequest(
        gate_script=_script(tmp_path / "gate.py", GATE_WITH_EXTRA),
        repos_file=tmp_path / "repos.yaml",
        hosts=(ModelPrrpSnapshotHost(name="here", target="here", local=True),),
        state_dir=tmp_path / "state",
        home=tmp_path / "home",
        destination=DESTINATION,
        python=Path(sys.executable),
    )


# ---- the hook's side: a stale local file is replaced by a fresh store record, never kept ----------------


def test_a_stale_local_file_with_a_fresh_store_record_is_replaced_and_passes(
    tmp_path: Path,
) -> None:
    local = tmp_path / "variables-snapshot.json"
    local.write_text(json.dumps(_record(30)))
    result, _ = _fetch(_record(2), local)
    assert result.outcome == "fetched"
    assert json.loads(local.read_text())["captured_at"] == _stamp(2)


def test_a_stale_local_file_with_a_stale_store_record_is_refused_and_left_as_it_was(
    tmp_path: Path,
) -> None:
    local = tmp_path / "variables-snapshot.json"
    local.write_text(json.dumps(_record(30)))
    before = local.read_text()
    result, _ = _fetch(_record(25), local)
    assert result.outcome == "refused"
    assert "stale" in result.detail
    assert local.read_text() == before


def test_a_missing_local_file_is_written_from_a_fresh_store_record(
    tmp_path: Path,
) -> None:
    local = tmp_path / "prrp" / "variables-snapshot.json"
    result, _ = _fetch(_record(1), local)
    assert result.outcome == "fetched"
    assert local.is_file()


def test_a_fresh_local_file_is_kept_and_the_store_is_not_read(tmp_path: Path) -> None:
    local = tmp_path / "variables-snapshot.json"
    local.write_text(json.dumps(_record(3)))
    result, reads = _fetch(_record(1), local)
    assert result.outcome == "kept-local"
    assert reads == 0


def test_an_unreadable_store_is_refused_naming_the_cause(tmp_path: Path) -> None:
    result, _ = _fetch(ConnectionError("broker down"), tmp_path / "s.json")
    assert result.outcome == "refused"
    assert "broker down" in result.detail
    assert not (tmp_path / "s.json").exists()


def test_a_store_record_dated_ahead_is_refused(tmp_path: Path) -> None:
    result, _ = _fetch(_record(-3), tmp_path / "s.json")
    assert result.outcome == "refused"
    assert "future" in result.detail


def test_a_store_record_holding_a_non_runner_variable_is_refused(
    tmp_path: Path,
) -> None:
    record = _record(1)
    record["scopes"]["org:OmniNode-ai"]["DEPLOY_TOKEN"] = "hunter2"
    result, _ = _fetch(record, tmp_path / "s.json")
    assert result.outcome == "refused"
    assert not (tmp_path / "s.json").exists()


# ---- the publisher's side: the trimmed snapshot goes to the store under the declared name ---------------


def test_the_publisher_writes_the_trimmed_snapshot_to_the_store_with_no_secret(
    tmp_path: Path,
) -> None:
    written: list[dict[str, Any]] = []

    def write_store(document: dict[str, Any]) -> str:
        written.append(document)
        return ""

    result = HandlerPrrpSnapshotPublish(write_store=write_store).handle(
        _publish_request(tmp_path)
    )
    assert result.exit_code == 0
    assert result.store == "written"
    (document,) = written
    assert "DEPLOY_TOKEN" not in json.dumps(document)
    assert "hunter2" not in json.dumps(document)
    assert document["scopes"]["org:OmniNode-ai"] == {
        "RUNNER": '["self-hosted"]',
        "OMNI_FLEET_RUNS_ON_JSON": '["lab"]',
    }
    assert document["visibility"] == {"OmniNode-ai/example_repo": "private"}
    ModelPrrpVariablesSnapshotOverlay.model_validate(document)
    # The file on the hosts is the gate's whole merge, as before; only the store's copy is trimmed.
    assert (tmp_path / "home" / DESTINATION).is_file()


def test_a_store_write_that_fails_fails_the_run_and_writes_no_heartbeat(
    tmp_path: Path,
) -> None:
    request = _publish_request(tmp_path)
    result = HandlerPrrpSnapshotPublish(
        write_store=lambda _document: "the store refused the write"
    ).handle(request)
    assert result.exit_code == 1
    assert result.store == "failed"
    assert any("settings store" in failure for failure in result.failures)
    assert (request.state_dir / "failure.json").is_file()
    assert not (request.state_dir / "heartbeat.json").exists()


def test_a_publisher_with_no_store_writer_reports_the_store_not_configured(
    tmp_path: Path,
) -> None:
    result = HandlerPrrpSnapshotPublish().handle(_publish_request(tmp_path))
    assert result.exit_code == 0
    assert result.store == "not-configured"


# ---- the declared name and its document model ------------------------------------------------------------


def test_the_store_name_is_declared_as_a_settable_setting_with_a_model() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    (row,) = [
        s
        for s in contract["settable_settings"]
        if s["overlay_id"] == "prrp_variables_snapshot"
    ]
    assert row["whole_document"] is True
    assert row["document_model"].endswith(":ModelPrrpVariablesSnapshotOverlay")


def test_the_overlay_model_refuses_a_variable_that_is_not_a_runner_label() -> None:
    record = _record(1)
    record["scopes"]["org:OmniNode-ai"]["API_KEY"] = "x"
    with pytest.raises(ValidationError):
        ModelPrrpVariablesSnapshotOverlay.model_validate(record)


# ---- the command line: the timer's run writes the store, the hook's `fetch` fills its file ---------------


def test_the_timers_cli_run_writes_the_store_and_says_so(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored_documents: list[dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_prrp_snapshot_publish_effect.__main__ import main

    request = _publish_request(tmp_path)
    table = tmp_path / "lab-hosts.yaml"
    table.write_text("hosts:\n  - {name: here, target: here, local: true}\n")
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
    code = main(
        [
            "--gate-script", str(request.gate_script),
            "--repos-file", str(request.repos_file),
            "--state-dir", str(request.state_dir),
            "--home", str(request.home),
            "--destination", DESTINATION,
        ]
    )  # fmt: skip
    assert code == 0
    assert "store=written" in capsys.readouterr().out
    assert len(stored_documents) == 1


def test_the_fetch_verb_refuses_with_exit_1_when_the_store_has_nothing_fresh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_prrp_snapshot_publish_effect.__main__ import main
    from omnimarket.nodes.node_prrp_snapshot_publish_effect.container import (
        container_prrp_snapshot_publish_effect as container,
    )

    monkeypatch.setattr(container, "read_store", lambda: _record(40))
    local = tmp_path / "variables-snapshot.json"
    assert main(["fetch", "--destination", str(local)]) == 1
    assert "REFUSED" in capsys.readouterr().err
    assert not local.exists()
    monkeypatch.setattr(
        container,
        "read_store",
        lambda: {**_record(0), "captured_at": datetime.now(UTC).strftime(STAMP)},
    )
    assert main(["fetch", "--destination", str(local)]) == 0
    assert json.loads(local.read_text())["schema"] == 1
