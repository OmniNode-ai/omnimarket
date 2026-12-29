# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily tick ends as failed, and says why, when the work record does not accept its versions row (OMN-28582).

The report program is replaced by two printed version lines. The append command is a stand-in that keeps what it was
given and answers as each case says. The tick, the shared appender and the delivery decision are the real ones, and each
run is given its whole environment by the test.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes_tick as tick,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    CONTRACT_PATH,
)

pytestmark = pytest.mark.unit

_LINES = (
    "rsd_arm_outcomes now 2026-12-28T00:00:00Z",
    "rsd=2 tickets=1 | jobs=1",
    "rsd versions verdict | verdict=none",
)

_STAND_IN = """\
import json, pathlib, sys, time

here = pathlib.Path(__file__).parent
argv = sys.argv[1:]
with (here / "appended.jsonl").open("a") as held:
    held.write(json.dumps({"argv": argv, "rows": sys.stdin.read()}) + "\\n")
behaviour = json.loads((here / "behaviour.json").read_text())
asked = argv[argv.index("--request-id") + 1]
printed = behaviour.get("raw", "").encode()
for override in [behaviour.get("receipt"), *behaviour.get("more_receipts", [])]:
    if override is None:
        continue
    receipt = {
        "request_id": asked,
        "status": "accepted",
        "exit_code": behaviour.get("exit", 0),
        "message": "appended",
        "ledger_lines": [],
        "ledger_host": "a-ledger-host",
        "duration_ms": 1,
    } | override
    if receipt["request_id"] == "ASKED":
        receipt["request_id"] = asked
    printed += (json.dumps(receipt, ensure_ascii=False) + "\\n").encode()
if behaviour.get("cut_after") is not None:
    # keep the bytes up to the first one of this text, and one byte of it
    printed = printed[: printed.index(behaviour["cut_after"].encode()) + 1]
stream = sys.stderr if behaviour.get("on_stderr") else sys.stdout
stream.buffer.write(printed)
stream.flush()
sys.stderr.write(behaviour.get("stderr", ""))
sys.stderr.flush()
time.sleep(behaviour.get("hang", 0))
sys.exit(behaviour.get("exit", 0))
"""


def _environ(tmp_path: Path, **behaviour: Any) -> dict[str, str]:
    """A whole environment for one run: the stand-in command and the host name, nothing inherited."""
    script = tmp_path / "append.py"
    script.write_text(_STAND_IN, encoding="utf-8")
    behaviour.setdefault("receipt", {})
    (tmp_path / "behaviour.json").write_text(json.dumps(behaviour), encoding="utf-8")
    return {
        "ONEX_LEDGER_BUS_APPEND_COMMAND": shlex.join([sys.executable, str(script)]),
        "ONEX_LEDGER_HOST_NAME": "a-host",
    }


def _sent(tmp_path: Path) -> list[dict[str, Any]]:
    kept = tmp_path / "appended.jsonl"
    if not kept.exists():
        return []
    return [json.loads(line) for line in kept.read_text("utf-8").splitlines()]


def _asked_id(tmp_path: Path) -> str:
    argv = _sent(tmp_path)[-1]["argv"]
    return str(argv[argv.index("--request-id") + 1])


def _tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environ: dict[str, str],
    *,
    lines: Sequence[str] = _LINES,
    report_code: int = 0,
) -> tuple[int, dict[str, Any]]:
    """One pass of the tick; answers its exit code and what last-run.json then holds."""

    def report(argv: Sequence[str]) -> int:
        print("\n".join(lines))
        return report_code

    monkeypatch.setattr(tick, "run_report", report)
    code = tick.main(
        ["--omni-home", str(tmp_path / "omni"), "--state-dir", str(tmp_path / "state")],
        stdout=io.StringIO(),
        environ=environ,
    )
    record = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert record["exit_code"] == code
    return code, record


def _report_file(tmp_path: Path) -> Path:
    relpath = contract_section(CONTRACT_PATH, "scheduled_report")["report_relpath"]
    return tmp_path / "omni" / str(relpath)


def _assert_failed(
    tmp_path: Path, code: int, record: dict[str, Any], state: str
) -> None:
    """A row not delivered: the declared exit code, the state with its reason, and the report kept."""
    assert code == 1
    assert record["delivery"]["state"] == state
    assert record["delivery"]["reason"]
    assert record["report"] == str(_report_file(tmp_path))
    assert _report_file(tmp_path).read_text("utf-8").splitlines() == list(_LINES)


def test_an_accepted_row_ends_the_run_with_exit_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path))
    assert code == 0
    delivery = record["delivery"]
    assert delivery["state"] == "accepted"
    assert delivery["reason"]
    assert delivery["requested_id"] == _asked_id(tmp_path)
    assert delivery["effective_id"] == _asked_id(tmp_path)
    (sent,) = _sent(tmp_path)
    assert sent["argv"][sent["argv"].index("--host") + 1] == "a-host"


def test_a_run_without_an_environment_argument_reads_the_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = _environ(tmp_path)
    for name in list(os.environ):
        monkeypatch.delenv(name)
    for name, value in declared.items():
        monkeypatch.setenv(name, value)

    def report(argv: Sequence[str]) -> int:
        print("\n".join(_LINES))
        return 0

    monkeypatch.setattr(tick, "run_report", report)
    state = tmp_path / "state"
    code = tick.main(
        ["--omni-home", str(tmp_path / "omni"), "--state-dir", str(state)],
        stdout=io.StringIO(),
    )
    record = json.loads((state / "last-run.json").read_text("utf-8"))
    assert record["delivery"]["state"] == "accepted", record["delivery"]
    assert code == 0
    (sent,) = _sent(tmp_path)
    assert sent["argv"][sent["argv"].index("--host") + 1] == "a-host"


def test_a_repeated_row_ends_the_run_with_exit_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(tmp_path, receipt={"status": "duplicate"})
    code, record = _tick(tmp_path, monkeypatch, environ)
    assert code == 0
    assert record["delivery"]["state"] == "duplicate"


def test_a_refused_row_ends_the_run_as_failed_with_the_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    environ = _environ(
        tmp_path,
        exit=65,
        receipt={"status": "refused", "message": "the row has no ticket cell"},
    )
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "refused")
    assert "the row has no ticket cell" in record["delivery"]["reason"]
    assert "refused" in capsys.readouterr().err


def test_no_command_ends_the_run_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, record = _tick(tmp_path, monkeypatch, {"ONEX_LEDGER_HOST_NAME": "a-host"})
    _assert_failed(tmp_path, code, record, "no_command")
    assert not record["delivery"]["requested_id"]


def test_no_host_name_ends_the_run_as_failed_and_nothing_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(tmp_path)
    del environ["ONEX_LEDGER_HOST_NAME"]
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "no_host_name")
    assert _sent(tmp_path) == []


def test_a_report_without_version_lines_ends_the_run_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = ("rsd_arm_outcomes now 2026-12-28T00:00:00Z",)
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path), lines=lines)
    assert code == 1
    assert record["delivery"]["state"] == "no_version_lines"
    assert _sent(tmp_path) == []


def test_a_failed_report_keeps_its_own_exit_code_and_attempts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path), report_code=2)
    assert code == 2
    assert record["delivery"]["state"] == "not_attempted"
    assert record["report"] is None
    assert _sent(tmp_path) == []


def _short_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The append gets three seconds, so a stand-in that hangs is stopped."""

    def three_seconds(path: Path, name: str) -> dict[str, Any]:
        section = dict(contract_section(path, name))
        if name == "ledger_append":
            section["timeout_seconds"] = 3
        return section

    monkeypatch.setattr(tick, "contract_section", three_seconds)


def test_an_append_past_its_time_limit_is_an_unknown_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _short_time_limit(monkeypatch)
    environ = _environ(tmp_path, receipt=None, hang=30)
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert record["delivery"]["ended"] == "time_limit"
    assert "time_limit" in record["delivery"]["reason"]


@pytest.mark.parametrize("status", ["accepted", "duplicate"])
def test_a_receipt_printed_before_the_time_limit_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    _short_time_limit(monkeypatch)
    environ = _environ(tmp_path, receipt={"status": status}, hang=30)
    code, record = _tick(tmp_path, monkeypatch, environ)
    assert code == 0
    assert record["delivery"]["state"] == status
    assert record["delivery"]["ended"] == "time_limit"
    assert record["delivery"]["effective_id"] == _asked_id(tmp_path)


def test_a_refusal_printed_before_the_time_limit_is_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _short_time_limit(monkeypatch)
    message = "no ticket cell " + "n" * 900 + " end-mark"
    environ = _environ(
        tmp_path, receipt={"status": "refused", "message": message}, hang=30
    )
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "refused")
    assert record["delivery"]["receiver_text"] == message
    assert message in record["delivery"]["reason"]
    assert record["delivery"]["ended"] == "time_limit"


def test_an_append_command_that_dies_is_an_unknown_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(
        tmp_path, exit=1, receipt=None, stderr="asyncio.exceptions.CancelledError\n"
    )
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert record["delivery"]["ended"] == "exit"
    assert "CancelledError" in record["delivery"]["reason"]


def test_every_run_says_on_stderr_how_its_command_ended(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _short_time_limit(monkeypatch)
    _tick(tmp_path, monkeypatch, _environ(tmp_path))
    environ = _environ(tmp_path, receipt={"status": "refused"}, hang=30)
    _tick(tmp_path, monkeypatch, environ)
    lines = capsys.readouterr().err.splitlines()
    assert any("accepted" in line and "exit" in line for line in lines)
    assert any("refused" in line and "time_limit" in line for line in lines)


def test_the_contract_declares_the_host_variable_and_the_exit_code() -> None:
    section = contract_section(CONTRACT_PATH, "ledger_append")
    assert section["host_env"] == "ONEX_LEDGER_HOST_NAME"
    assert section["undelivered_exit_code"] == 1


_OTHER = "00000000-0000-4000-8000-000000000001"
_LONG = "é" * 1991 + " end-mark"


@pytest.mark.parametrize(
    ("behaviour", "state"),
    [
        ({"receipt": {"status": "queued"}}, "unknown_outcome"),
        ({"receipt": {"status": "pending"}, "exit": 65}, "unknown_outcome"),
        ({"receipt": {"status": "already-present"}}, "unknown_outcome"),
        ({"receipt": {"request_id": None}}, "unknown_outcome"),
        ({"receipt": {"request_id": _OTHER}}, "unknown_outcome"),
        (
            {"receipt": {"status": "refused", "request_id": _OTHER}, "exit": 65},
            "unknown_outcome",
        ),
        ({"receipt": {}, "more_receipts": [{"request_id": _OTHER}]}, "unknown_outcome"),
        ({"receipt": {"request_id": _OTHER}, "more_receipts": [{}]}, "unknown_outcome"),
        ({"receipt": {}, "on_stderr": True}, "unknown_outcome"),
        ({"receipt": None}, "unknown_outcome"),
        ({"receipt": None, "raw": "{not a receipt\n"}, "unknown_outcome"),
        ({"receipt": {"message": _LONG}, "cut_after": "é"}, "unknown_outcome"),
        ({"receipt": {}, "cut_after": "ledger_host"}, "unknown_outcome"),
    ],
)
def test_an_answer_that_is_not_ours_and_accepted_is_not_delivered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    behaviour: dict[str, Any],
    state: str,
) -> None:
    environ = _environ(tmp_path, **behaviour)
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, state)
    assert record["delivery"]["effective_id"] == ""


@pytest.mark.parametrize(
    "behaviour",
    [
        {"receipt": {"request_id": _OTHER}},
        {"receipt": None},
        {"receipt": {"message": _LONG}, "cut_after": "é"},
    ],
)
def test_the_same_answer_before_the_time_limit_is_still_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behaviour: dict[str, Any]
) -> None:
    _short_time_limit(monkeypatch)
    environ = _environ(tmp_path, hang=30, **behaviour)
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert record["delivery"]["ended"] == "time_limit"
    if "cut_after" not in behaviour and behaviour["receipt"]:
        assert _OTHER in record["delivery"]["reason"]
        assert _asked_id(tmp_path) in record["delivery"]["reason"]


@pytest.mark.parametrize(
    "behaviour",
    [
        {"exit": 75},
        {"exit": 1, "stderr": "Traceback (most recent call last):\n  CancelledError\n"},
    ],
)
def test_an_acceptance_counts_however_the_command_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behaviour: dict[str, Any]
) -> None:
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path, **behaviour))
    assert code == 0
    assert record["delivery"]["state"] == "accepted"
    assert record["delivery"]["ended"] == "exit"


def test_the_row_that_landed_under_an_earlier_id_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(tmp_path, receipt={"reused_request_id": _OTHER})
    code, record = _tick(tmp_path, monkeypatch, environ)
    assert code == 0
    assert record["delivery"]["requested_id"] == _asked_id(tmp_path)
    assert record["delivery"]["effective_id"] == _OTHER


def test_an_earlier_id_never_rescues_another_requests_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = {"request_id": _OTHER, "reused_request_id": _OTHER}
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path, receipt=receipt))
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert record["delivery"]["effective_id"] == ""


@pytest.mark.parametrize(
    ("receipt", "state"),
    [
        ({"status": "refused"}, "refused"),
        ({"status": "held-back"}, "unknown_outcome"),
        ({"request_id": _OTHER}, "unknown_outcome"),
    ],
)
def test_the_receivers_text_is_kept_whole(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receipt: dict[str, str],
    state: str,
) -> None:
    exit_code = 65 if state == "refused" else 0
    environ = _environ(tmp_path, receipt=receipt | {"message": _LONG}, exit=exit_code)
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, state)
    assert record["delivery"]["receiver_text"] == _LONG
    assert _LONG in record["delivery"]["reason"]


def test_a_command_that_cannot_be_parsed_is_an_unknown_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(tmp_path) | {"ONEX_LEDGER_BUS_APPEND_COMMAND": "send 'open"}
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert "No closing quotation" in record["delivery"]["reason"]
    lines = ("rsd_arm_outcomes now 2026-12-28T00:00:00Z",)
    code, record = _tick(tmp_path, monkeypatch, environ, lines=lines)
    assert record["delivery"]["state"] == "no_version_lines"


def test_a_command_that_cannot_start_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(tmp_path) | {
        "ONEX_LEDGER_BUS_APPEND_COMMAND": str(tmp_path / "absent")
    }
    code, record = _tick(tmp_path, monkeypatch, environ)
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert record["delivery"]["ended"] == "not_started"


def test_an_exception_of_the_append_leaves_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: object, rows: str, request_id: str) -> object:
        raise RuntimeError("the appender broke")

    monkeypatch.setattr(tick.CommandLedgerAppender, "append", broken)
    code, record = _tick(tmp_path, monkeypatch, _environ(tmp_path))
    _assert_failed(tmp_path, code, record, "unknown_outcome")
    assert "the appender broke" in record["delivery"]["reason"]


def test_a_later_refusal_replaces_the_record_of_an_accepted_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, first = _tick(tmp_path, monkeypatch, _environ(tmp_path))
    environ = _environ(tmp_path, receipt={"status": "refused"}, exit=65)
    _, second = _tick(tmp_path, monkeypatch, environ)
    assert first["delivery"]["state"] == "accepted"
    assert second["delivery"]["state"] == "refused"
    assert second["exit_code"] == 1


def test_a_report_that_raises_still_leaves_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def report(argv: Sequence[str]) -> int:
        raise RuntimeError("the report broke")

    monkeypatch.setattr(tick, "run_report", report)
    state = tmp_path / "state"
    with pytest.raises(RuntimeError):
        tick.main(
            ["--omni-home", str(tmp_path / "omni"), "--state-dir", str(state)],
            stdout=io.StringIO(),
            environ=_environ(tmp_path),
        )
    record = json.loads((state / "last-run.json").read_text("utf-8"))
    assert record["exit_code"] == 1
    assert record["delivery"]["state"] == "not_attempted"


@pytest.mark.parametrize(
    ("behaviour", "status", "message"),
    [
        ({"hang": 30}, "error", "append-command-failed:TimeoutExpired"),
        ({}, "accepted", "appended"),
        ({"receipt": {"status": "already-present"}}, "duplicate", "appended"),
        ({"receipt": {"status": "queued"}}, "error", "receipt-status-queued"),
        ({"exit": 1, "stderr": "boom"}, "error", "append-command-exit-1: boom"),
        ({"exit": 75}, "pending", "no receipt in time"),
        ({"exit": 65, "receipt": {"message": "n" * 500}}, "refused", "n" * 400),
    ],
)
def test_the_shared_appender_answers_its_other_callers_as_before(
    tmp_path: Path, behaviour: dict[str, Any], status: str, message: str
) -> None:
    environ = _environ(tmp_path, **behaviour)
    command = shlex.split(environ["ONEX_LEDGER_BUS_APPEND_COMMAND"])
    outcome = CommandLedgerAppender(command, "a-lane", "a-host", 3).append(
        "a row\n", _OTHER
    )
    assert (outcome.status, outcome.message) == (status, message)
