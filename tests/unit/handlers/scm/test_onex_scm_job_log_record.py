# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm job-log`` answers from the red-facts record first (OMN-23832).

A job with a record answers with the failing step and lines and opens no bus, so it spends no
GitHub read. A job with no record and no cached log answers a typed ``not_cached`` that names the
filler's next tick. A lane that asks for a window or a step reads the raw log as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NoReturn

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.handlers.scm import scm_cli
from omnimarket.models.model_github_gateway_io import (
    DEFAULT_LOG_TAIL_BYTES,
    MAX_LOG_TAIL_BYTES,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
    RedFactsStore,
)
from omnimarket.nodes.node_job_log_filler_effect.models.model_red_facts import (
    ModelRedFactsRecord,
)
from tests.unit.handlers.scm import test_onex_scm_command as bus_fixture

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
FAILING_TEST = "FAILED tests/nodes/x.py::test_y - AssertionError: no"


@pytest.fixture
def store_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RedFactsStore:
    overlay = tmp_path / "filler-overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "github_owner": "OmniNode-ai",
                "watcher_state_env": "UNUSED_WATCHER_STATE",
                "pr_classes": ["red"],
                "always_job_names": [],
                "max_reads_per_pass": 1,
                "reader_concurrency": 1,
                "reply_tail_bytes": 4096,
                "reply_timeout_seconds": 5,
                "reprobe_seconds": 1800,
                "red_facts_state_env": "RED_FACTS_STATE_DIR",
                "red_facts_subdir": "red-facts",
                "red_facts_tail_bytes": 65536,
                "red_facts_max_lines": 12,
                "red_facts_line_chars": 240,
                "filler_tick_seconds": 120,
                "default_profile": "inmemory",
                "profiles": {"inmemory": {"kind": "inmemory"}},
            }
        )
    )
    monkeypatch.setenv("ONEX_JOB_LOG_FILLER_OVERLAY", str(overlay))
    monkeypatch.setenv("RED_FACTS_STATE_DIR", str(tmp_path / "state"))
    return RedFactsStore(tmp_path / "state" / "red-facts")


def _record(job_id: int, head: str, text: str) -> ModelRedFactsRecord:
    return ModelRedFactsRecord(
        repo=REPO,
        pr_number=77,
        head_sha=head,
        check="Tests Gate",
        job_id=job_id,
        failing_step="Run pytest",
        digest_lines=(text,),
        digest_kind="log_lines",
        cache_path="/cache",
        log_total_bytes=10,
        recorded_at="2026-11-11T16:00:00Z",
    )


def _run(*args: str) -> Any:
    return CliRunner().invoke(
        scm_cli.scm_group, ["job-log", REPO, *args], catch_exceptions=False
    )


def _no_bus(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []

    def refuse(_: dict[str, object]) -> NoReturn:
        opened.append("opened the bus")
        raise AssertionError("job-log opened the bus")

    monkeypatch.setattr(scm_cli, "_open_bus", refuse)
    return opened


def test_a_job_with_a_record_answers_the_failing_test_and_opens_no_bus(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_env.write(_record(9001, "a" * 40, FAILING_TEST))
    opened = _no_bus(monkeypatch)
    result = _run("--job-id", "9001")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout.strip().splitlines()[-1])
    assert answer["outcome"] == "completed"
    assert answer["source"] == "record"
    assert answer["result"]["status"] == "found"
    [record] = answer["result"]["records"]
    assert record["failing_step"] == "Run pytest"
    assert record["digest_lines"] == [FAILING_TEST]
    assert opened == []


def test_the_newest_record_of_a_job_answers(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = _record(9001, "a" * 40, "FAILED old")
    store_env.write(older)
    store_env.write(
        _record(9001, "b" * 40, "FAILED new").model_copy(
            update={"recorded_at": "2026-11-12T16:00:00Z"}
        )
    )
    _no_bus(monkeypatch)
    result = _run("--job-id", "9001")
    [record] = json.loads(result.stdout.strip().splitlines()[-1])["result"]["records"]
    assert record["digest_lines"] == ["FAILED new"]


def test_a_window_or_step_read_goes_to_the_raw_log(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_env.write(_record(9001, "a" * 40, FAILING_TEST))
    bus = bus_fixture.FakeBus()
    bus_fixture._install(monkeypatch, bus)
    result = _run("--job-id", "9001", "--offset-bytes", "0", "--length-bytes", "9")
    assert result.exit_code == 0, result.output
    assert len(bus.published) == 1  # the raw read asked the gateway


def test_a_job_with_no_record_reads_the_raw_tail(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = bus_fixture.FakeBus()
    bus_fixture._install(monkeypatch, bus)
    result = _run("--job-id", "12")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.strip().splitlines()[-1])["source"] == "bus"
    assert len(bus.published) == 1


def test_a_job_missing_from_the_cache_answers_not_cached_naming_the_next_tick(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_found(request: Any) -> dict[str, Any]:
        return {
            "operation": "not_found",
            "outcome": "not_found",
            "http_status": 404,
            "requested_operation": "job_log_tail",
            "repo": request.repo,
            "name": f"job {request.job_id}",
            "detail": "JOB-LOG-CACHE-MISS: no GitHub call made",
        }

    monkeypatch.setitem(bus_fixture._GATEWAY_RESULTS, "job_log_tail", not_found)
    bus = bus_fixture.FakeBus()
    bus_fixture._install(monkeypatch, bus)
    result = _run("--job-id", "48529112789")
    assert (
        result.exit_code == scm_cli.EXIT_FAILED
    )  # a miss still reads as a failed read
    answer = json.loads(result.stdout.strip().splitlines()[-1])
    assert answer["outcome"] == "failed"
    assert "JOB-LOG-CACHE-MISS" in answer["result"]["cause"]
    assert answer["result"]["status"] == "not_cached"
    assert answer["result"]["job_id"] == 48529112789
    assert answer["result"]["filler_tick_seconds"] == 120
    assert "next filler tick" in answer["result"]["reason"]
    assert "120 s" in answer["result"]["reason"]


def _published_payload(bus: Any) -> dict[str, Any]:
    [(_, envelope)] = bus.published
    payload: dict[str, Any] = envelope["payload"]
    return payload


@pytest.mark.parametrize(
    ("args", "tail_bytes"),
    [
        ((), None),
        (("--tail-bytes", "4096"), 4096),
        # A caller that stores the whole log asks for far more than the gateway's cap (the lane
        # budget wrapper adds 1 MiB): the request is clamped to the cap, never refused.
        (("--tail-bytes", "1048576"), MAX_LOG_TAIL_BYTES),
    ],
)
def test_a_job_log_request_builds_a_valid_gateway_request(
    store_env: RedFactsStore,
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    tail_bytes: int | None,
) -> None:
    bus = bus_fixture.FakeBus()
    bus_fixture._install(monkeypatch, bus)
    result = _run("--job-id", "12", *args)
    assert result.exit_code == 0, result.output
    payload = _published_payload(bus)
    ModelGithubGatewayRequest.model_validate(payload)
    if tail_bytes is None:
        assert (
            payload.get("tail_bytes", DEFAULT_LOG_TAIL_BYTES) == DEFAULT_LOG_TAIL_BYTES
        )
    else:
        assert payload["tail_bytes"] == tail_bytes


def test_a_window_above_the_cap_is_clamped_not_refused(
    store_env: RedFactsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = bus_fixture.FakeBus()
    bus_fixture._install(monkeypatch, bus)
    result = _run("--job-id", "12", "--offset-bytes", "0", "--length-bytes", "1048576")
    assert result.exit_code == 0, result.output
    payload = _published_payload(bus)
    ModelGithubGatewayRequest.model_validate(payload)
    assert payload["length_bytes"] == MAX_LOG_TAIL_BYTES
