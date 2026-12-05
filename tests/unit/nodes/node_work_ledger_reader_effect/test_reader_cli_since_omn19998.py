# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader CLI reads a standing row older than 720 hours with --since (OMN-19998)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_reader_effect.adapters import InMemoryPointRead
from omnimarket.nodes.node_work_ledger_reader_effect.models import ModelPointAnswer
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_detail_capture import (
    ModelDetailCaptureSettings,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)

pytestmark = pytest.mark.unit

EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_reader_effect/overlay.example.yaml"
)
ROW = "2026-09-30T15:01:08Z | OPERATOR-CONSENT | lane=orchestrator | ticket=OMN-1 | standing"
SETTINGS = ModelDetailCaptureSettings(max_bytes=10**6, head_lines=10, tail_lines=10)


def _env(tmp_path: Path) -> dict[str, str]:

    doc = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    doc["moved_readers"] = ["closeout"]
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return {"ONEX_LEDGER_READER_OVERLAY": str(path)}


def _run(tmp_path: Path, argv: list[str], point: InMemoryPointRead) -> int:
    return main(
        ["--reader", "closeout", "--query", "rows", *argv],
        environ=_env(tmp_path),
        point_read=point,
        detail_settings=SETTINGS,
    )


def _answer(*lines: str) -> ModelPointAnswer:

    return ModelPointAnswer(
        lines=lines, matched=len(lines), watermark=datetime.now(UTC)
    )


def test_since_finds_a_row_older_than_720_hours(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    point = InMemoryPointRead({"rows": _answer(ROW)})
    code = _run(tmp_path, ["--since", "2026-09-30T15:01:08Z"], point)
    out = capsys.readouterr()
    assert code == 0
    assert ROW in out.out
    assert "matched=1" in out.err


def test_since_with_no_row_answers_empty_not_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    point = InMemoryPointRead({"rows": _answer()})
    code = _run(tmp_path, ["--since", "2026-09-30T15:01:08Z"], point)
    out = capsys.readouterr()
    assert code == 0
    assert out.out == ""
    assert "matched=0" in out.err


def test_window_hours_past_720_is_refused_with_the_typed_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    point = InMemoryPointRead({"rows": _answer(ROW)})
    code = _run(tmp_path, ["--window-hours", "1492"], point)
    err = capsys.readouterr().err
    assert code == 2
    assert "reason=bad-request" in err
    assert "--since" in err


def test_since_and_window_hours_together_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    point = InMemoryPointRead({"rows": _answer(ROW)})
    code = _run(
        tmp_path, ["--since", "2026-09-30T15:01:08Z", "--window-hours", "5"], point
    )
    assert code == 2
    assert "reason=bad-request" in capsys.readouterr().err
