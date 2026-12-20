# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The per-backend delegation results read (OMN-27910): the SQL it sends, the rows it parses, the table and the named failures."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_delegation_backend_results_effect.handlers.reader_backend_results import (
    READ_MARKER,
    DelegationBackendResultsReader,
    parse_rows,
    render_table,
    results_sql,
)
from omnimarket.nodes.node_delegation_backend_results_effect.models import (
    ModelBackendResultRow,
    ModelBackendResultsRequest,
    ModelBackendResultsSettings,
)
from omnimarket.nodes.node_delegation_backend_results_effect.runtime_backend_results import (
    main,
)

pytestmark = pytest.mark.unit

SETTINGS = ModelBackendResultsSettings(
    ssh_host_env="TEST_LAB_SSH",
    remote_shell=("ssh",),
    remote_command=("kubectl", "exec", "-i", "pod-x", "--", "psql", "-X", "-tA"),
)
ENV = {"TEST_LAB_SSH": "user@lab"}

ROW_A = {
    "backend_id": "local-a",
    "model_name": "Model-A",
    "runs": 10,
    "accepted": 9,
    "rejected": 1,
    "not_routed": 0,
    "median_latency_ms": 4100.0,
    "tokens_per_second": 62.5,
    "last_seen": "2026-12-19T23:10:42Z",
}
ROW_B = {
    "backend_id": "local-b",
    "model_name": "",
    "runs": 3,
    "accepted": 0,
    "rejected": 3,
    "not_routed": 3,
    "median_latency_ms": None,
    "tokens_per_second": None,
    "last_seen": "2026-12-19T22:00:00Z",
}


def _answer(*rows: dict[str, object]) -> str:
    return (
        "BEGIN\n"
        + READ_MARKER
        + "\n"
        + "".join(f"R {json.dumps(r)}\n" for r in rows)
        + "COMMIT\n"
    )


class _Runner:
    def __init__(self, code: int, out: str, err: str = "") -> None:
        self.calls: list[tuple[list[str], int]] = []
        self._answer = (code, out, err)

    def __call__(self, argv: Sequence[str], timeout: int) -> tuple[int, str, str]:
        self.calls.append((list(argv), timeout))
        return self._answer


def test_sql_is_one_read_only_transaction_grouped_by_backend() -> None:
    sql = results_sql(
        ModelBackendResultsRequest(window_hours=6, data_sources=("real", "experiment"))
    )
    assert sql.startswith("BEGIN READ ONLY;")
    assert sql.rstrip().endswith("COMMIT;")
    assert f"SELECT '{READ_MARKER}';" in sql
    assert "GROUP BY backend_id" in sql
    assert "interval '6 hours'" in sql
    assert "data_source IN ('real', 'experiment')" in sql
    assert "percentile_cont(0.5)" in sql
    assert "tokens_output" in sql
    # A run no model answered is told from a rejected one by its model name or its backend id.
    assert "LIKE 'not routed%'" in sql
    assert "= 'none'" in sql
    assert "btrim(coalesce(backend_id, '')) = 'not routed'" in sql
    for verb in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER"):
        assert verb not in sql.upper().replace('"TIMESTAMP"', "")


@pytest.mark.parametrize("bad", ["real'; DROP TABLE x;--", "Real", "", "a b"])
def test_a_data_source_that_is_not_a_plain_name_is_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        ModelBackendResultsRequest(data_sources=(bad,))


@pytest.mark.parametrize("hours", [0, -1, 24 * 90 + 1])
def test_a_window_outside_the_bounds_is_refused(hours: int) -> None:
    with pytest.raises(ValidationError):
        ModelBackendResultsRequest(window_hours=hours)


def test_parse_reads_every_backend_row() -> None:
    parsed = parse_rows(_answer(ROW_A, ROW_B))
    assert not isinstance(parsed, str)
    assert [r.backend_id for r in parsed] == ["local-a", "local-b"]
    assert parsed[0].median_latency_ms == 4100.0
    assert parsed[1].tokens_per_second is None


def test_an_empty_window_is_an_answer_and_a_missing_marker_is_not() -> None:
    assert parse_rows(_answer()) == ()
    reason = parse_rows("BEGIN\nCOMMIT\n")
    assert isinstance(reason, str)
    assert "marker" in reason


def test_an_unparsable_row_is_named() -> None:
    reason = parse_rows(READ_MARKER + "\nR {not json}\n")
    assert isinstance(reason, str)
    assert reason.startswith("unparsable row")


def test_the_table_has_one_line_per_backend_and_dashes_for_no_reading() -> None:
    rows = (ModelBackendResultRow(**ROW_A), ModelBackendResultRow(**ROW_B))
    lines = render_table(rows, 24).splitlines()
    assert lines[0] == "delegation results by backend, last 24 hours"
    assert lines[1].split() == [
        "backend_id",
        "model",
        "runs",
        "accepted",
        "rejected",
        "not_routed",
        "median_ms",
        "tok_per_s",
        "last_seen",
    ]
    assert lines[2].split() == [
        "local-a",
        "Model-A",
        "10",
        "9",
        "1",
        "0",
        "4100",
        "62.5",
        "2026-12-19T23:10:42Z",
    ]
    assert lines[3].split() == [
        "local-b",
        "-",
        "3",
        "0",
        "3",
        "3",
        "-",
        "-",
        "2026-12-19T22:00:00Z",
    ]


def test_an_empty_table_says_so() -> None:
    assert render_table((), 12).splitlines()[-1] == "(no run in the window)"


def test_the_read_sends_the_sql_in_a_quoted_here_document_to_the_named_target() -> None:
    runner = _Runner(0, _answer(ROW_A))
    result = DelegationBackendResultsReader(SETTINGS, runner, ENV).read(
        ModelBackendResultsRequest(window_hours=24)
    )
    assert result.ok
    assert result.rows[0].backend_id == "local-a"
    assert "local-a" in result.table
    ((argv, timeout),) = runner.calls
    assert argv[0] == "ssh"
    assert "BatchMode=yes" in argv
    assert argv[-2] == "user@lab"
    script = argv[-1]
    assert script.startswith("kubectl exec -i pod-x -- psql -X -tA <<'SQL'\n")
    assert script.rstrip().endswith("SQL")
    assert "BEGIN READ ONLY;" in script
    assert timeout == SETTINGS.read_timeout_seconds


def test_an_unset_ssh_variable_is_named_and_runs_no_command() -> None:
    runner = _Runner(0, _answer())
    result = DelegationBackendResultsReader(SETTINGS, runner, {}).read(
        ModelBackendResultsRequest()
    )
    assert not result.ok
    assert "TEST_LAB_SSH is unset" in result.reason
    assert runner.calls == []


def test_a_failed_command_is_a_failed_read_and_never_an_empty_table() -> None:
    runner = _Runner(255, "", "ssh: connect to host lab port 22: Connection refused\n")
    result = DelegationBackendResultsReader(SETTINGS, runner, ENV).read(
        ModelBackendResultsRequest()
    )
    assert not result.ok
    assert result.reason.startswith("exit 255:")
    assert "Connection refused" in result.reason
    assert result.rows == ()
    assert result.table == ""


def _settings_file(tmp_path: Path) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(
        "ssh_host_env: TEST_LAB_SSH\nremote_shell: [ssh]\nremote_command: [kubectl, exec, -i, pod-x, --, psql, -X, -tA]\n",
        encoding="utf-8",
    )
    return path


def test_the_command_prints_the_table_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["run", "--hours", "6", "--settings-file", str(_settings_file(tmp_path))],
        environ=ENV,
        runner=_Runner(0, _answer(ROW_A)),
    )
    assert code == 0
    assert "last 6 hours" in capsys.readouterr().out


def test_the_command_prints_the_typed_result_with_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "run",
            "--json",
            "--data-source",
            "real",
            "--data-source",
            "experiment",
            "--settings-file",
            str(_settings_file(tmp_path)),
        ],
        environ=ENV,
        runner=_Runner(0, _answer(ROW_A)),
    )
    assert code == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["rows"][0]["accepted"] == 9


def test_the_command_exits_one_when_the_projection_was_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["run", "--settings-file", str(_settings_file(tmp_path))],
        environ=ENV,
        runner=_Runner(1, "", "boom"),
    )
    assert code == 1
    assert "the projection was not read" in capsys.readouterr().err


def test_the_command_exits_two_when_the_settings_cannot_be_found(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["run"], environ={}, runner=_Runner(0, _answer()))
    assert code == 2
    assert "node_delegation_backend_results_effect" in capsys.readouterr().err


def test_the_command_exits_two_for_a_bad_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["run", "--hours", "0", "--settings-file", str(_settings_file(tmp_path))],
        environ=ENV,
        runner=_Runner(0, _answer()),
    )
    assert code == 2
    assert capsys.readouterr().err
