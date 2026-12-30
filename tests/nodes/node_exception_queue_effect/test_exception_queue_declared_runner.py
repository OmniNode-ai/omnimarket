"""The exception queue's runner comes from its contract, and an unsent class raises one alarm (OMN-27505 AC9).

Lab hosts recorded ``no-runner`` for repeated classes: the runner was read only from
``ONEX_EXCEPTION_RUNNER``, which no unit sets, and the emitters that call the emit handler directly read nothing.
The emit handler now resolves the runner itself: the variable first, else the installed script the contract's
``runner`` block declares. A class whose lane has stayed unsent for over an hour raises one alarm row.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_exception_queue_effect import handler
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_cli,
    create_handler_exception_emit,
    create_handler_exception_queue,
    create_handler_exception_queue_read,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionCliRequest,
    ModelExceptionEmitRequest,
    ModelExceptionEmitResult,
    ModelExceptionQueueReadRequest,
    ModelExceptionQueueRequest,
    ModelExceptionRow,
)

pytestmark = pytest.mark.unit

# Bound at import, before the suite's autouse fixture hides the host's installed runner.
_DECLARED_RUNNER_FILE = handler.declared_runner_file

CONTRACT = yaml.safe_load(
    Path(handler.__file__).with_name("contract.yaml").read_text(encoding="utf-8")
)
T0 = "2026-10-19T00:00:00Z"
CLS = "lab-fill-backlog-empty"


def _spec() -> dict[str, str]:
    return CONTRACT["runner"]


def _alarm_class() -> str:
    return CONTRACT["unsent_alarm"]["class"]


def _at(minutes: int) -> str:
    return f"2026-10-19T{minutes // 60:02d}:{minutes % 60:02d}:00Z"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory of this test with no runner variable, read as a real process reads it."""
    directory = tmp_path / "home"
    monkeypatch.setattr(handler, "declared_runner_file", _DECLARED_RUNNER_FILE)
    monkeypatch.setenv("HOME", str(directory))
    monkeypatch.delenv(_spec()["env"], raising=False)
    return directory


def _script(path: Path, seen: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import json, sys\n"
        f"open({str(seen)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('DETACHED lane=x')\n",
        encoding="utf-8",
    )
    return path


def _install(home: Path, seen: Path) -> Path:
    return _script(home / _spec()["default"].removeprefix("~/"), seen)


def _emit(
    state: Path, key: str, *, cls: str = CLS, now: str = T0
) -> ModelExceptionEmitResult:
    """A direct emit, as the bus binding, host alarm and overlay latch make it: no runner named."""
    row = ModelExceptionRow(
        cls, key, "source", "evidence", "tried", "fix", False, "OMN-30003"
    )
    return create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(state, row, now)
    )


def _command(state: Path, key: str, *extra: str) -> None:
    flags = {
        "state-dir": str(state),
        "class": CLS,
        "key": key,
        "source": "s",
        "evidence": "e",
        "tried": "t",
        "proposed-fix": "f",
        "ticket": "OMN-30003",
    }
    argv = ["emit", *(f"--{name}={value}" for name, value in flags.items()), *extra]
    create_handler_exception_cli().handle(ModelExceptionCliRequest(argv))


def _record(state: Path, cls: str = CLS) -> dict[str, Any]:
    records = json.loads((state / handler.MECHANIZE_FILE).read_text(encoding="utf-8"))
    record: dict[str, Any] = records[cls]
    return record


def _alarms(state: Path) -> list[dict[str, Any]]:
    listed = create_handler_exception_queue().handle(
        ModelExceptionQueueRequest(state, "orchestrator")
    )
    return [row for row in listed.rows if row["cls"] == _alarm_class()]


def test_exception_queue_declared_runner_starts_the_lane_with_no_variable(
    tmp_path: Path, home: Path
) -> None:
    seen = tmp_path / "argv.jsonl"
    _install(home, seen)
    state = tmp_path / "q"

    _emit(state, "host-a")
    second = _emit(state, "host-b")

    record = _record(state)
    assert record["sent"] is True, record
    assert not record["detail"].startswith("no-runner")
    assert second.mechanize == f"sent:mechanize-{CLS}"
    assert len(seen.read_text(encoding="utf-8").splitlines()) == 1


def test_exception_queue_declared_runner_serves_the_emit_command(
    tmp_path: Path, home: Path
) -> None:
    seen = tmp_path / "argv.jsonl"
    _install(home, seen)

    _command(tmp_path / "q", "host-a")
    _command(tmp_path / "q", "host-b")

    assert _record(tmp_path / "q")["sent"] is True
    assert len(seen.read_text(encoding="utf-8").splitlines()) == 1


def test_exception_queue_declared_runner_yields_to_the_environment_override(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared_seen = tmp_path / "declared.jsonl"
    override_seen = tmp_path / "override.jsonl"
    _install(home, declared_seen)
    override = _script(tmp_path / "override.py", override_seen)
    monkeypatch.setenv(_spec()["env"], str(override))

    _emit(tmp_path / "q", "host-a")
    _emit(tmp_path / "q", "host-b")

    assert override_seen.exists()
    assert not declared_seen.exists()


def test_exception_queue_declared_runner_absent_names_the_missing_setting(
    tmp_path: Path, home: Path
) -> None:
    state = tmp_path / "q"

    _emit(state, "host-a")
    second = _emit(state, "host-b")

    record = _record(state)
    assert record["sent"] is False
    for named in (_spec()["env"], "runner.default"):
        assert named in record["detail"], record
        assert named in second.mechanize


def test_exception_queue_declared_runner_is_not_used_with_no_dispatch(
    tmp_path: Path, home: Path
) -> None:
    seen = tmp_path / "argv.jsonl"
    _install(home, seen)

    _command(tmp_path / "q", "host-a", "--no-dispatch")
    _command(tmp_path / "q", "host-b", "--no-dispatch")

    assert not seen.exists()
    assert _record(tmp_path / "q")["detail"] == "no-dispatch"


@pytest.mark.parametrize(("minutes", "expected"), [(59, 0), (60, 0), (61, 1)])
def test_exception_queue_declared_runner_unsent_class_alarms_after_an_hour(
    tmp_path: Path, home: Path, minutes: int, expected: int
) -> None:
    state = tmp_path / "q"
    _emit(state, "host-a")
    _emit(state, "host-b")

    _emit(state, "host-c", cls="another-class", now=_at(minutes))

    assert len(_alarms(state)) == expected


def test_exception_queue_declared_runner_alarm_is_raised_once_across_retries(
    tmp_path: Path, home: Path
) -> None:
    state = tmp_path / "q"
    _emit(state, "host-a")
    _emit(state, "host-b")
    _emit(state, "host-c", now=_at(30))  # a retry must not restart the hour

    for minutes in (61, 62, 200):
        _emit(state, f"host-{minutes}", now=_at(minutes))

    (alarm,) = _alarms(state)
    assert alarm["key"] == f"class={CLS}"
    assert alarm["decision"] is False
    assert _spec()["env"] in alarm["evidence"]


def test_exception_queue_declared_runner_alarm_fires_from_the_queue_read(
    tmp_path: Path, home: Path
) -> None:
    """A class that stops being emitted still alarms: the queue read sweeps it."""
    state = tmp_path / "q"
    _emit(state, "host-a")
    _emit(state, "host-b")
    reader = create_handler_exception_queue_read()

    reader.handle(ModelExceptionQueueReadRequest(state, now=_at(59)))
    assert _alarms(state) == []
    reader.handle(ModelExceptionQueueReadRequest(state, now=_at(61)))
    reader.handle(ModelExceptionQueueReadRequest(state, now=_at(62)))

    assert len(_alarms(state)) == 1


def test_exception_queue_declared_runner_alarm_closes_when_the_lane_is_sent(
    tmp_path: Path, home: Path
) -> None:
    state = tmp_path / "q"
    _emit(state, "host-a")
    _emit(state, "host-b")
    _emit(state, "host-c", now=_at(61))
    assert len(_alarms(state)) == 1

    _install(home, tmp_path / "argv.jsonl")
    _emit(state, "host-d", now=_at(62))

    assert _record(state)["sent"] is True
    assert _alarms(state) == []
