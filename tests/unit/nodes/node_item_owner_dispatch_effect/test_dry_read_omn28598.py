# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dry read appends nothing and answers as the live read does (OMN-28598)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_item_owner_dispatch_effect import (
    runtime_item_owner_dispatch as runtime,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    ModelItemOwnerOverlay,
)

pytestmark = pytest.mark.unit

NODE = Path(runtime.__file__).resolve().parent
OVERLAY = ModelItemOwnerOverlay.model_validate(
    yaml.safe_load((NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
).model_copy(update={"backend": "inmemory"})
OVERDUE = (
    "2026-11-19T11:00:00Z | TERMINAL | lane=fix-a-1000 | ticket=OMN-500 | pr=omnimarket#1 | "
    "outcome=blocked | friction=none | blocked on the broker login"
)


class Recording(InMemoryLedger):
    def __init__(self, rows: tuple[str, ...]) -> None:
        super().__init__(rows)
        self.attempts: list[str] = []

    def append(self, row: str) -> None:
        self.attempts.append(row)
        super().append(row)


def read(
    rows: tuple[str, ...],
    flags: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    unreadable: str | None = None,
) -> tuple[int, str, list[str]]:
    ledger = Recording(rows)
    ledger.unreadable = unreadable
    monkeypatch.setattr(runtime, "InMemoryLedger", lambda: ledger)
    monkeypatch.setattr(runtime, "load_overlay", lambda: OVERLAY)
    code = runtime.main(["read", "--omni-home", str(tmp_path), *flags])
    return code, capsys.readouterr().out, ledger.attempts


@pytest.mark.parametrize(
    ("rows", "verdict"),
    [((), "OK"), ((OVERDUE,), "FINDING")],
    ids=["healthy", "overdue"],
)
def test_dry_read_appends_nothing(
    rows: tuple[str, ...],
    verdict: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    live_code, live_out, live_attempts = read(rows, [], monkeypatch, capsys, tmp_path)
    assert len(live_attempts) == 1
    assert f"verdict={verdict}" in live_out
    assert "appended=yes" in live_out

    code, out, attempts = read(rows, ["--dry-run"], monkeypatch, capsys, tmp_path)
    assert attempts == []
    assert "appended=no " in out
    assert code == live_code
    assert out == live_out.replace("appended=yes", "appended=no")


def test_dry_read_appends_nothing_when_the_rows_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    live_code, live_out, live_attempts = read(
        (), [], monkeypatch, capsys, tmp_path, unreadable="bus down"
    )
    assert live_code == 2
    assert len(live_attempts) == 1
    assert " | verdict=UNREAD | " in live_attempts[0]
    assert "verdict=UNREAD" in live_out
    assert "appended=yes" in live_out

    code, out, attempts = read(
        (), ["--dry-run"], monkeypatch, capsys, tmp_path, unreadable="bus down"
    )
    assert attempts == []
    assert "appended=no " in out
    assert code == live_code
    assert out == live_out.replace("appended=yes", "appended=no")
