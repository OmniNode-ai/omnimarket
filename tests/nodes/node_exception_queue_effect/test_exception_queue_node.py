"""The exception queue and second-occurrence-becomes-code, in the node queue_status.py calls (OMN-17427).

Operator 2026-10-18 ~22:30Z: "need to make the process as mechanical as possible, where you only have to rule on the
exceptions instead of the rule." (5) Every detector and actor resolves its case in code or emits one typed exception
row (class, evidence, what it tried, proposed fix); the operator rules only on rows marked decision. (6) A second
exception of the same class makes the queue dispatch a lane to mechanize that class.
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_cli,
    create_handler_exception_emit,
    create_handler_exception_queue,
    create_handler_exception_queue_read,
    create_handler_exception_resolve,
)

ROOT = Path(__file__).resolve().parents[3]
NODE = "omnimarket.nodes.node_exception_queue_effect"
UNSENT_ALARM_CLASS = "mechanize-unsent"
handler = importlib.import_module(f"{NODE}.handler")
models = importlib.import_module(f"{NODE}.models")


def row(cls="lab-fill-backlog-empty", key="host-a", decision=False, **kw):
    fields = {
        "source": "throughput_tick",
        "evidence": "MISSING lab-fill-backlog | 14 free slots",
        "tried": "filled from the pillar backlog; it was spent",
        "proposed_fix": "queue the M4 board reds",
        "ticket": "OMN-30003",
        **kw,
    }
    return models.ModelExceptionRow(cls=cls, key=key, decision=decision, **fields)


def fake_runner(tmp_path: Path, code: int = 0) -> tuple[Path, Path]:
    seen = tmp_path / "runner-argv.jsonl"
    runner = tmp_path / "fake_runner.py"
    runner.write_text(
        "import json, sys\n"
        f"open({str(seen)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"print('DETACHED lane=x')\nsys.exit({code})\n"
    )
    return runner, seen


def emit(tmp_path, r, runner=None, now="2026-10-19T00:30:00Z"):
    return create_handler_exception_emit().handle(
        models.ModelExceptionEmitRequest(
            tmp_path / "q", r, now, runner, "orchestrator-bb1a"
        )
    )


def queue(tmp_path, audience):
    return create_handler_exception_queue().handle(
        models.ModelExceptionQueueRequest(tmp_path / "q", audience)
    )


def test_a_typed_exception_is_one_queue_row_and_dispatches_nothing_the_first_time(
    tmp_path,
):
    runner, seen = fake_runner(tmp_path)
    result = emit(tmp_path, row(), runner)
    assert (result.status, result.occurrence, result.mechanize) == ("appended", 1, "")
    rows = [
        json.loads(line)
        for line in (tmp_path / "q" / handler.QUEUE_FILE).read_text().splitlines()
    ]
    assert len(rows) == 1
    assert rows[0]["cls"] == "lab-fill-backlog-empty"
    assert rows[0]["id"] == result.id
    assert {"evidence", "tried", "proposed_fix", "decision", "source", "at"} <= set(
        rows[0]
    )
    assert not seen.exists()


def test_an_exception_missing_what_it_tried_or_its_proposed_fix_is_refused_not_queued(
    tmp_path,
):
    result = emit(tmp_path, row(tried="", proposed_fix=" "))
    assert result.status == "refused"
    assert "tried" in result.detail
    assert "proposed_fix" in result.detail
    assert not (tmp_path / "q" / handler.QUEUE_FILE).exists()
    assert emit(tmp_path, row(cls="Not A Slug")).status == "refused"


def test_the_same_open_case_reported_again_is_one_row_not_a_second_occurrence(tmp_path):
    runner, seen = fake_runner(tmp_path)
    emit(tmp_path, row(), runner)
    again = emit(tmp_path, row(), runner, now="2026-10-19T00:40:00Z")
    assert (again.status, again.occurrence) == ("repeat", 1)
    assert len((tmp_path / "q" / handler.QUEUE_FILE).read_text().splitlines()) == 1
    assert not seen.exists()


def test_the_second_occurrence_of_a_class_dispatches_one_mechanize_lane_through_the_runner(
    tmp_path,
):
    runner, seen = fake_runner(tmp_path)
    emit(tmp_path, row(key="host-a", ticket="OMN-30003"), runner)
    second = emit(
        tmp_path,
        row(key="host-b", ticket="OMN-30003"),
        runner,
        now="2026-10-19T00:50:00Z",
    )
    assert second.occurrence == 2
    assert second.mechanize == "sent:mechanize-lab-fill-backlog-empty"
    argv = [json.loads(line) for line in seen.read_text().splitlines()]
    assert len(argv) == 1
    assert argv[0][:2] == ["run", "--detach"]
    assert argv[0][argv[0].index("--lane") + 1] == "mechanize-lab-fill-backlog-empty"
    assert argv[0][argv[0].index("--ticket") + 1] == "OMN-30003"
    assert argv[0][argv[0].index("--parent") + 1] == "orchestrator-bb1a"
    brief = Path(argv[0][argv[0].index("--brief") + 1]).read_text()
    for needed in (
        "detector",
        "actor",
        "friction replay suite",
        "host-a",
        "host-b",
        "queue the M4 board reds",
    ):
        assert needed in brief
    third = emit(tmp_path, row(key="host-c"), runner, now="2026-10-19T01:00:00Z")
    assert (third.occurrence, third.mechanize) == (
        3,
        "already:mechanize-lab-fill-backlog-empty",
    )
    assert len(seen.read_text().splitlines()) == 1


def _mechanize_argv(tmp_path, ticket_text: str | None) -> list[str]:
    runner, seen = fake_runner(tmp_path)
    request = models.ModelExceptionEmitRequest(
        tmp_path / "q",
        row(key="host-a"),
        "2026-10-19T00:30:00Z",
        runner,
        "orchestrator-bb1a",
        **({} if ticket_text is None else {"ticket_text": ticket_text}),
    )
    emit_handler = create_handler_exception_emit()
    emit_handler.handle(request)
    second = emit_handler.handle(
        models.ModelExceptionEmitRequest(
            tmp_path / "q",
            row(key="host-b"),
            "2026-10-19T00:40:00Z",
            runner,
            "orchestrator-bb1a",
            **({} if ticket_text is None else {"ticket_text": ticket_text}),
        )
    )
    assert second.mechanize == "sent:mechanize-lab-fill-backlog-empty"
    return json.loads(seen.read_text().splitlines()[0])


def test_the_mechanize_lane_passes_the_class_its_ticket_names(tmp_path):
    argv = _mechanize_argv(tmp_path, "Title: x\n\nClass: factory-fix\n")
    assert argv[argv.index("--priority-class") + 1] == "factory-fix"


def test_a_mechanize_ticket_without_a_class_line_passes_no_class_and_none_is_fixed(
    tmp_path,
):
    # negative controls: no ticket text, no Class line and a class the contract does not list pass nothing
    for index, text in enumerate((None, "Title: x\n", "Class: process-fix\n")):
        (tmp_path / f"case{index}").mkdir()
        argv = _mechanize_argv(tmp_path / f"case{index}", text)
        assert "--priority-class" not in argv
    assert "process-fix" not in Path(handler.__file__).read_text()


def test_the_cli_reads_the_class_from_the_ticket_text_file(tmp_path):
    runner, seen = fake_runner(tmp_path)
    text = tmp_path / "ticket.txt"
    text.write_text("Title: x\nClass: factory-unblock\n")
    cli = create_handler_exception_cli()
    env_before = os.environ.get("ONEX_EXCEPTION_RUNNER")
    os.environ["ONEX_EXCEPTION_RUNNER"] = str(runner)
    try:
        for key in ("host-a", "host-b"):
            result = cli.handle(
                models.ModelExceptionCliRequest(
                    [
                        "emit",
                        "--state-dir",
                        str(tmp_path / "q"),
                        "--class",
                        "lab-fill-backlog-empty",
                        "--key",
                        key,
                        "--source",
                        "throughput_tick",
                        "--evidence",
                        "e",
                        "--tried",
                        "t",
                        "--proposed-fix",
                        "f",
                        "--ticket",
                        "OMN-30003",
                        "--ticket-text-file",
                        str(text),
                    ]
                )
            )
            assert result.code == 0
    finally:
        if env_before is None:
            os.environ.pop("ONEX_EXCEPTION_RUNNER")
        else:
            os.environ["ONEX_EXCEPTION_RUNNER"] = env_before
    argv = json.loads(seen.read_text().splitlines()[0])
    assert argv[argv.index("--priority-class") + 1] == "factory-unblock"


def test_a_refused_dispatch_is_retried_by_the_next_occurrence_and_shows_as_missing(
    tmp_path,
):
    (tmp_path / "bad").mkdir()
    bad, _ = fake_runner(tmp_path / "bad", code=2)
    emit(tmp_path, row(key="a"), bad)
    second = emit(tmp_path, row(key="b"), bad)
    assert second.mechanize.startswith("unsent:")
    lines = queue(tmp_path, "orchestrator").lines
    assert any(
        line.startswith("MISSING mechanize:lab-fill-backlog-empty") for line in lines
    )
    good, seen = fake_runner(tmp_path)
    assert (
        emit(tmp_path, row(key="c"), good).mechanize
        == "sent:mechanize-lab-fill-backlog-empty"
    )
    assert len(seen.read_text().splitlines()) == 1


def test_the_operator_sees_only_decision_rows_and_the_orchestrator_the_rest(tmp_path):
    emit(tmp_path, row(cls="credential-rotation", key="infisical-dev", decision=True))
    emit(tmp_path, row(cls="lab-fill-backlog-empty", key="host-a"))
    op = queue(tmp_path, "operator")
    assert [r["cls"] for r in op.rows] == ["credential-rotation"]
    assert op.lines[0].startswith("DECISION ")
    orch = queue(tmp_path, "orchestrator")
    assert [r["cls"] for r in orch.rows] == ["lab-fill-backlog-empty"]
    assert orch.lines[0].startswith("EXCEPTION ")


def test_a_resolved_row_leaves_the_queue_and_its_recurrence_counts_as_a_new_occurrence(
    tmp_path,
):
    runner, _seen = fake_runner(tmp_path)
    first = emit(tmp_path, row(key="host-a"), runner)
    done = create_handler_exception_resolve().handle(
        models.ModelExceptionResolveRequest(
            tmp_path / "q",
            first.id,
            "orchestrator-bb1a",
            "filled by hand",
            "2026-10-19T00:35:00Z",
        )
    )
    assert done.status == "resolved"
    assert queue(tmp_path, "orchestrator").rows == []
    again = emit(tmp_path, row(key="host-a"), runner)
    assert (again.status, again.occurrence) == ("appended", 2)
    assert again.mechanize.startswith("sent:")
    missing = create_handler_exception_resolve().handle(
        models.ModelExceptionResolveRequest(
            tmp_path / "q", "no-such-id", "x", "y", "2026-10-19T00:35:00Z"
        )
    )
    assert missing.status == "unknown-id"


def test_no_runner_never_dispatches_and_says_so(tmp_path):
    emit(tmp_path, row(key="a"))
    second = emit(tmp_path, row(key="b"))
    assert second.mechanize.startswith("unsent:no-runner: ")


def test_the_contract_names_the_handlers_and_their_topics():
    contract = yaml.safe_load(
        (
            ROOT / "src/omnimarket/nodes/node_exception_queue_effect/contract.yaml"
        ).read_text()
    )
    assert contract["handler"]["module"] == f"{NODE}.handler"
    ops = {
        h["operation"]: h["handler"]["name"]
        for h in contract["handler_routing"]["handlers"]
    }
    assert ops == {
        "emit": "HandlerExceptionEmit",
        "list": "HandlerExceptionQueue",
        "resolve": "HandlerExceptionResolve",
        "read": "HandlerExceptionQueueRead",
        "stop_event": "HandlerStopEvent",
        "open_stops": "HandlerOpenStops",
        "sync_ledger_holds": "HandlerAndonLedgerHolds",
    }
    assert contract["event_bus"]["subscribe_topics"] == [
        contract["runtime_dispatch"]["command_topic"],
        "onex.cmd.omnimarket.andon-ledger-holds-requested.v1",
    ]
    for h in contract["handler_routing"]["handlers"]:
        module = importlib.import_module(h["handler"]["module"])
        assert hasattr(module, h["handler"]["name"])


def test_the_cli_handler_emits_lists_and_resolves_through_the_node(
    tmp_path, monkeypatch, capsys
):
    runner, _seen = fake_runner(tmp_path)
    monkeypatch.setenv("ONEX_EXCEPTION_RUNNER", str(runner))
    cli = create_handler_exception_cli()
    common = [
        "--state-dir",
        str(tmp_path / "q"),
        "--source",
        "test",
        "--evidence",
        "e",
        "--tried",
        "t",
        "--proposed-fix",
        "p",
        "--ticket",
        "OMN-30003",
        "--parent",
        "orchestrator-test",
    ]

    def run(*argv):
        result = cli.handle(models.ModelExceptionCliRequest(list(argv)))
        capsys.readouterr()
        return result

    first = run("emit", "--class", "stale-clone", "--key", "a", *common)
    assert first.code == 0
    assert first.out.startswith("EXCEPTION-QUEUE appended ")
    second = run("emit", "--class", "stale-clone", "--key", "b", *common)
    assert "occurrence=2" in second.out
    assert "mechanize=sent:mechanize-stale-clone" in second.out
    refused = run(
        "emit",
        "--class",
        "stale-clone",
        "--key",
        "c",
        "--state-dir",
        str(tmp_path / "q"),
        "--source",
        "test",
        "--evidence",
        "e",
    )
    assert refused.code == 3
    assert "tried" in refused.out
    listed = run(
        "list", "--audience", "orchestrator", "--state-dir", str(tmp_path / "q")
    )
    assert listed.code == 0
    assert listed.out.count("EXCEPTION ") == 2
    op = run("list", "--audience", "operator", "--state-dir", str(tmp_path / "q"))
    assert op.out.strip() == "EXCEPTION-QUEUE operator decision=0"


def read(tmp_path):
    return create_handler_exception_queue_read().handle(
        models.ModelExceptionQueueReadRequest(tmp_path / "q")
    )


def test_the_queue_status_read_shows_the_queue_and_names_each_audiences_next_move(
    tmp_path,
):
    empty = read(tmp_path)
    assert empty.line == "exceptions decision=0 open=0 unmechanized=0"
    assert (empty.reasons, empty.actions) == ([], [])
    emit(tmp_path, row(cls="credential-rotation", key="dev", decision=True))
    emit(tmp_path, row(key="a"))
    emit(tmp_path, row(key="b"))
    full = read(tmp_path)
    assert full.line == "exceptions decision=1 open=2 unmechanized=1"
    assert any("decision row(s) await an operator ruling" in r for r in full.reasons)
    assert any("open exception row(s)" in r for r in full.reasons)
    assert any("lab-fill-backlog-empty" in r for r in full.reasons)
    assert any("/omni:operator-ruling" in a for a in full.actions)
    assert len(full.actions) == len(full.reasons) == 3


def test_an_unreadable_queue_is_a_line_not_a_crash_of_the_read(tmp_path):
    (tmp_path / "q").mkdir()
    (tmp_path / "q" / handler.QUEUE_FILE).write_text("{not json\n")
    assert read(tmp_path).line.startswith("exceptions unreadable: ")


def _ticket_of(seen: Path) -> str:
    argv = [json.loads(line) for line in seen.read_text().splitlines()]
    assert len(argv) == 1
    return argv[0][argv[0].index("--ticket") + 1]


def test_a_mechanize_lane_runs_under_the_ticket_its_class_rows_carry(tmp_path):
    runner, seen = fake_runner(tmp_path)
    emit(tmp_path, row(key="host-a", ticket="OMN-30001"), runner)
    second = emit(
        tmp_path,
        row(key="host-b", ticket="OMN-30001"),
        runner,
        now="2026-10-19T00:50:00Z",
    )
    assert second.mechanize == "sent:mechanize-lab-fill-backlog-empty"
    assert _ticket_of(seen) == "OMN-30001"
    brief = (
        tmp_path / "q" / "briefs" / "mechanize-lab-fill-backlog-empty.md"
    ).read_text()
    assert "OMN-30001" in brief
    assert "OMN-17427" not in brief.split("Authority:")[0]


def test_a_class_without_a_row_ticket_reuses_the_ticket_recorded_in_its_state(
    tmp_path,
):
    runner, seen = fake_runner(tmp_path)
    q = tmp_path / "q"
    q.mkdir()
    (q / handler.MECHANIZE_FILE).write_text(
        json.dumps({"lab-fill-backlog-empty": {"ticket": "OMN-30002", "sent": False}})
    )
    emit(tmp_path, row(key="host-a", ticket=""), runner)
    emit(tmp_path, row(key="host-b", ticket=""), runner, now="2026-10-19T00:50:00Z")
    assert _ticket_of(seen) == "OMN-30002"
    record = json.loads((q / handler.MECHANIZE_FILE).read_text())
    assert record["lab-fill-backlog-empty"]["ticket"] == "OMN-30002"
    assert record["lab-fill-backlog-empty"]["sent"] is True


def test_a_class_with_no_ticket_anywhere_is_never_sent_under_the_umbrella(tmp_path):
    runner, seen = fake_runner(tmp_path)
    emit(tmp_path, row(key="host-a", ticket=""), runner)
    second = emit(
        tmp_path, row(key="host-b", ticket=""), runner, now="2026-10-19T00:50:00Z"
    )
    assert second.mechanize.startswith("unsent:no-ticket")
    assert not seen.exists()


# ---- OMN-28092: the runner the contract declares ----

RUNNER_PATH = "skills/remote-lane/scripts/onex_remote_lane.py"


@pytest.fixture
def no_host_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test declares its own setting: no variable and an empty home."""
    monkeypatch.delenv("ONEX_EXCEPTION_RUNNER", raising=False)
    monkeypatch.delenv("OMNI_PLUGIN_ROOT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))


def _declared_row(
    key: str, cls: str = "lab-fill-backlog-empty", ticket: str = "OMN-30003"
) -> models.ModelExceptionRow:
    return models.ModelExceptionRow(
        cls=cls,
        key=key,
        source="fixture",
        evidence="evidence",
        tried="tried",
        proposed_fix="fix",
        ticket=ticket,
    )


def _declared_emit(
    tmp_path: Path, row: models.ModelExceptionRow, now: str = "2026-10-19T00:00:00Z"
) -> models.ModelExceptionEmitResult:
    return create_handler_exception_emit().handle(
        models.ModelExceptionEmitRequest(tmp_path / "q", row, now)
    )


def _record(tmp_path: Path, cls: str = "lab-fill-backlog-empty") -> dict[str, object]:
    records = json.loads((tmp_path / "q" / handler.MECHANIZE_FILE).read_text("utf-8"))
    return dict(records[cls])


def _plugin(root: Path) -> Path:
    """A plugin tree whose runner records its arguments and reports a detached lane."""
    seen = root / "argv.jsonl"
    runner = root / RUNNER_PATH
    runner.parent.mkdir(parents=True)
    runner.write_text(
        "import json, sys\n"
        f"open({str(seen)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('DETACHED lane=x')\n",
        encoding="utf-8",
    )
    return seen


def _alarms(tmp_path: Path) -> list[dict[str, object]]:
    listed = create_handler_exception_queue().handle(
        models.ModelExceptionQueueRequest(tmp_path / "q", "operator")
    )
    return [r for r in listed.rows if r["cls"] == UNSENT_ALARM_CLASS]


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_starts_the_lane_with_no_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _plugin(tmp_path / "plugin")
    monkeypatch.setenv("OMNI_PLUGIN_ROOT", str(tmp_path / "plugin"))
    _declared_emit(tmp_path, _declared_row("a"))
    second = _declared_emit(tmp_path, _declared_row("b"))
    assert second.mechanize == "sent:mechanize-lab-fill-backlog-empty"
    assert _record(tmp_path)["sent"] is True
    assert len(seen.read_text("utf-8").splitlines()) == 1


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_under_the_home_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    seen = _plugin(home / ".claude/plugins/marketplaces/omninode-internal/plugins/omni")
    monkeypatch.setenv("HOME", str(home))
    _declared_emit(tmp_path, _declared_row("a"))
    assert _declared_emit(tmp_path, _declared_row("b")).mechanize.startswith("sent:")
    assert seen.exists()


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_environment_override_stays_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = _plugin(tmp_path / "plugin")
    override = _plugin(tmp_path / "override")
    monkeypatch.setenv("OMNI_PLUGIN_ROOT", str(tmp_path / "plugin"))
    monkeypatch.setenv(
        "ONEX_EXCEPTION_RUNNER", str(tmp_path / "override" / RUNNER_PATH)
    )
    _declared_emit(tmp_path, _declared_row("a"))
    _declared_emit(tmp_path, _declared_row("b"))
    assert override.exists()
    assert not declared.exists()


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_missing_names_the_setting(
    tmp_path: Path,
) -> None:
    _declared_emit(tmp_path, _declared_row("a"))
    second = _declared_emit(tmp_path, _declared_row("b"))
    detail = str(_record(tmp_path)["detail"])
    assert second.mechanize == f"unsent:{detail}"
    assert detail.startswith("no-runner: ")
    assert "ONEX_EXCEPTION_RUNNER" in detail
    assert "OMNI_PLUGIN_ROOT" in detail


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_no_dispatch_starts_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _plugin(tmp_path / "plugin")
    monkeypatch.setenv("OMNI_PLUGIN_ROOT", str(tmp_path / "plugin"))
    for key in ("a", "b"):
        create_handler_exception_cli().handle(
            models.ModelExceptionCliRequest(
                [
                    "emit",
                    "--no-dispatch",
                    "--state-dir",
                    str(tmp_path / "q"),
                    "--class",
                    "lab-fill-backlog-empty",
                    "--key",
                    key,
                    "--source",
                    "s",
                    "--evidence",
                    "e",
                    "--tried",
                    "t",
                    "--proposed-fix",
                    "f",
                    "--ticket",
                    "OMN-30003",
                ]
            )
        )
    assert not seen.exists()


@pytest.mark.parametrize(("minutes", "expected"), [(59, 0), (61, 1)])
@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_unsent_alarm_after_one_hour(
    tmp_path: Path, minutes: int, expected: int
) -> None:
    _declared_emit(tmp_path, _declared_row("a"))
    _declared_emit(tmp_path, _declared_row("b"))
    later = f"2026-10-19T{minutes // 60:02d}:{minutes % 60:02d}:00Z"
    # Another class's emit: the class that stays unsent needs no further occurrence of its own.
    _declared_emit(tmp_path, _declared_row("c", cls="other-class"), now=later)
    assert len(_alarms(tmp_path)) == expected


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_alarm_is_raised_once(tmp_path: Path) -> None:
    _declared_emit(tmp_path, _declared_row("a"))
    _declared_emit(tmp_path, _declared_row("b"))
    for hour, key in ((2, "c"), (3, "d"), (4, "e")):
        _declared_emit(
            tmp_path, _declared_row(key), now=f"2026-10-19T{hour:02d}:00:00Z"
        )
    alarms = _alarms(tmp_path)
    assert len(alarms) == 1
    assert alarms[0]["key"] == "lab-fill-backlog-empty"
    assert "no-runner" in str(alarms[0]["evidence"])


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_alarm_dates_an_older_record(
    tmp_path: Path,
) -> None:
    """A record written before the alarm existed carries no ``unsent_since``; its ``at`` dates it."""
    _declared_emit(tmp_path, _declared_row("a"))
    _declared_emit(tmp_path, _declared_row("b"))
    path = tmp_path / "q" / handler.MECHANIZE_FILE
    records = json.loads(path.read_text("utf-8"))
    del records["lab-fill-backlog-empty"]["unsent_since"]
    path.write_text(json.dumps(records), encoding="utf-8")
    _declared_emit(
        tmp_path, _declared_row("c", cls="other-class"), now="2026-10-19T02:00:00Z"
    )
    assert len(_alarms(tmp_path)) == 1


@pytest.mark.usefixtures("no_host_setting")
def test_exception_queue_declared_runner_alarm_closes_when_the_lane_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declared_emit(tmp_path, _declared_row("a"))
    _declared_emit(tmp_path, _declared_row("b"))
    _declared_emit(
        tmp_path, _declared_row("c", cls="other-class"), now="2026-10-19T02:00:00Z"
    )
    assert len(_alarms(tmp_path)) == 1
    _plugin(tmp_path / "plugin")
    monkeypatch.setenv("OMNI_PLUGIN_ROOT", str(tmp_path / "plugin"))
    assert _declared_emit(
        tmp_path, _declared_row("d"), now="2026-10-19T03:00:00Z"
    ).mechanize.startswith("sent:")
    assert _alarms(tmp_path) == []
