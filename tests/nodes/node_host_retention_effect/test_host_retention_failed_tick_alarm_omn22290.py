# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed retention tick is an alarm, and a class scan finishes inside its budget (OMN-22290).

Exemplar: ``test_host_retention_class_budgets.py`` and ``test_runtime_host_retention_tick.py`` (same node, same fakes).
Recorded failures: a class that spent its budget in one tree and removed 0 entries, an OSError on a uv cache whose line
named no cause, and exit 3 with nothing on the failure topic.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention import (
    failure_topic,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    main,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ScanBudgetSpentError,
    _scan,
    tree_bytes,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import overlay_file
from tests.nodes.node_host_retention_effect.test_host_retention_class_budgets import (
    _handler,
    _runs,
)

pytestmark = pytest.mark.unit


class _Publisher:
    def __init__(self, deliver: bool = True) -> None:
        self.deliver = deliver
        self.sent: list[tuple[str, str, Mapping[str, object]]] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.sent.append((topic, event_type, payload))
        return self.deliver


class _Handler:
    def __init__(self, result: ModelHostRetentionResult) -> None:
        self.result = result

    def handle(self, request: ModelHostRetentionRequest) -> ModelHostRetentionResult:
        return self.result


def _as_handler(handler: _Handler) -> HandlerHostRetention:
    return cast(HandlerHostRetention, handler)


def _result(
    status: str = "ok", errors: tuple[str, ...] = ()
) -> ModelHostRetentionResult:
    return ModelHostRetentionResult(
        host="h-test",
        dry_run=False,
        status=status,  # type: ignore[arg-type]
        errors=errors,
        refusals=("overlay refused",) if status == "refused" else (),
    )


def test_a_tick_with_an_error_exits_3_and_raises_the_alarm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    publisher = _Publisher()
    code = main(
        [],
        handler=_as_handler(_Handler(_result(errors=("/x/uv-cache: OSError: why",)))),
        publisher=publisher,
    )
    assert code == 3
    assert publisher.sent
    topic, event_type, payload = publisher.sent[0]
    assert topic == failure_topic()
    assert event_type == "host_retention_failed"
    assert payload["exit_code"] == 3
    assert payload["host"] == "h-test"


def test_a_refused_tick_raises_the_alarm_with_exit_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    publisher = _Publisher()
    assert (
        main([], handler=_as_handler(_Handler(_result("refused"))), publisher=publisher)
        == 2
    )
    assert [p[2]["exit_code"] for p in publisher.sent] == [2]


def test_an_unnamed_host_raises_the_alarm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_HOST_NAME", raising=False)
    publisher = _Publisher()
    assert main([], publisher=publisher) == 3
    assert publisher.sent[0][2]["status"] == "host_unnamed"


def test_a_clean_tick_raises_no_alarm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Positive control: the same path with no error sends nothing."""
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    publisher = _Publisher()
    assert main([], handler=_as_handler(_Handler(_result())), publisher=publisher) == 0
    assert publisher.sent == []


def test_a_refused_delivery_is_said_on_stderr_and_the_exit_stays_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_HOST_NAME", "h-test")
    code = main(
        [],
        handler=_as_handler(_Handler(_result(errors=("e: OSError",)))),
        publisher=_Publisher(deliver=False),
    )
    assert code == 3
    assert "ALARM-UNDELIVERED" in capsys.readouterr().err


def test_a_tree_that_cannot_be_walked_in_its_time_ends_the_walk(tmp_path: Path) -> None:
    (tmp_path / "t" / "a" / "b").mkdir(parents=True)
    (tmp_path / "t" / "a" / "b" / "f").write_text("x")
    with pytest.raises(ScanBudgetSpentError):
        tree_bytes(tmp_path / "t", lambda: True)
    with pytest.raises(ScanBudgetSpentError):
        _scan(
            tmp_path / "t", os.lstat(tmp_path).st_dev, float("inf"), spent=lambda: True
        )
    assert tree_bytes(tmp_path / "t", lambda: False) > 0, "control: no budget spent"


def test_a_hardlinked_file_counts_once(tmp_path: Path) -> None:
    tree = tmp_path / "t"
    tree.mkdir()
    (tree / "one").write_text("x" * 100000)
    single = tree_bytes(tree)
    os.link(tree / "one", tree / "two")
    assert tree_bytes(tree) == single


def test_one_tree_past_its_share_is_kept_and_named_and_the_others_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fields, runs = _runs(tmp_path, 5)
    real_scan = handler_host_retention._scan

    def scan(path: Path, *args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if path.name == "rlane-old-0000":
            raise ScanBudgetSpentError(110, "time budget spent", str(path))
        return real_scan(path, *args, **kwargs)

    monkeypatch.setattr(handler_host_retention, "_scan", scan)
    removed: list[tuple[str, str, int]] = []
    result = _handler(removed, 0.0).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            classes=("lane_results",),
        )
    )
    assert len(removed) == 4, "the slow tree did not starve the entries after it"
    assert [p.name for p in runs.iterdir()] == ["rlane-old-0000"]
    assert any(k.reason == "scan_budget" for k in result.kept)
    assert any("rlane-old-0000" in e and "did not finish" in e for e in result.errors)
