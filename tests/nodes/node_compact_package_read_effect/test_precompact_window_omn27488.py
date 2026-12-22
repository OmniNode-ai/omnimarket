# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``precompact`` mode reads the window a compaction is about to replace.

OMN-27488: the newest compaction boundary and every record after it, read from
the whole transcript, or every record from the first when there is none. The
PostCompact ``compact`` mode keeps its tail-bounded, boundary-required read.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_compact_package_read_effect.handlers import (
    HandlerCompactPackageRead,
)
from omnimarket.nodes.node_compact_package_read_effect.handlers import (
    handler_compact_package_read as reader,
)
from omnimarket.nodes.node_compact_package_read_effect.models import (
    ModelCompactPackageReadRequest,
)

pytestmark = pytest.mark.unit

HANDLER_FILE = Path(reader.__file__)

BOUNDARY = (
    '{"parentUuid": null, "type": "system", "subtype": "compact_boundary", '
    '"uuid": "783e1d6e-1111-2222-3333-444444444444"}'
)
OLD_BOUNDARY = BOUNDARY.replace("783e1d6e", "00000000")


def _entry(text: str) -> str:
    return json.dumps(
        {"type": "user", "message": {"content": text}}, ensure_ascii=False
    )


def _write(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_bytes("".join(f"{line}\n" for line in lines).encode("utf-8"))
    return path


def _joined(lines: list[str]) -> str:
    return "".join(f"{line}\n" for line in lines)


def _over_the_tail() -> list[str]:
    """Records that together are longer than the compact mode's 8 MiB tail."""
    count = reader.TRANSCRIPT_TAIL_BYTES // (64 * 1024) + 4
    return [_entry(f"{n:04d} " + "x" * (64 * 1024)) for n in range(count)]


def test_no_boundary_yields_every_record_from_the_first(tmp_path: Path) -> None:
    lines = [_entry("the first prompt"), *_over_the_tail(), _entry("the last")]
    path = _write(tmp_path, lines)
    assert path.stat().st_size > reader.TRANSCRIPT_TAIL_BYTES
    assert reader.precompact_package(path) == _joined(lines)


def test_a_boundary_more_than_8_mib_from_the_end_is_found(tmp_path: Path) -> None:
    window = [BOUNDARY, *_over_the_tail()]
    path = _write(tmp_path, [_entry("before"), OLD_BOUNDARY, *window])
    assert reader.precompact_package(path) == _joined(window)
    # Counterexample: the tail-bounded compact read cannot see this boundary.
    assert reader.compact_package(path) == ""


def test_a_quoted_boundary_does_not_start_the_window(tmp_path: Path) -> None:
    lines = [_entry("first"), _entry('grep hit: "subtype": "compact_boundary"')]
    assert reader.precompact_package(_write(tmp_path, lines)) == _joined(lines)


def test_records_ride_byte_for_byte(tmp_path: Path) -> None:
    # JSON.stringify leaves U+2028 and U+2029 unescaped: neither ends a record.
    lines = [BOUNDARY, _entry("caf\u00e9 one\u2028two\u2029three\u0085four")]
    path = _write(tmp_path, lines)
    assert reader.precompact_package(path).encode("utf-8") == path.read_bytes()


def test_the_compact_mode_still_has_no_package_without_a_boundary(
    tmp_path: Path,
) -> None:
    assert reader.compact_package(_write(tmp_path, [_entry("hi")])) == ""


def test_precompact_items_wraps_the_window_as_one_precompact_item(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, [_entry("hi")])
    for key in ("transcript_path", "transcriptPath"):
        assert reader.precompact_items({key: str(path)}) == [
            {"content_kind": "precompact", "content": _joined([_entry("hi")])}
        ]


def test_the_precompact_capture_never_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_seconds: float) -> None:
        raise AssertionError("PreCompact must not wait on the transcript")

    monkeypatch.setattr(reader.time, "sleep", refuse)
    assert reader.precompact_items({"transcript_path": str(tmp_path / "gone")}) == []
    assert reader.precompact_items({"transcript_path": str(_write(tmp_path, []))}) == []


def test_the_precompact_capture_prints_nothing_and_never_raises(
    tmp_path: Path,
) -> None:
    """Loaded by file path, as the capture hook loads it, in its own process."""
    good = _write(tmp_path, [_entry("hi")])
    inputs = [
        {},
        {"transcript_path": 7},
        {"transcript_path": str(tmp_path / "gone")},
        {"transcript_path": str(tmp_path)},
        {"transcript_path": "nul\u0000byte"},
        {"transcript_path": str(good)},
    ]
    script = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('r', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "for hook_input in json.loads(sys.argv[2]):\n"
        "    module.precompact_items(hook_input)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(HANDLER_FILE), json.dumps(inputs)],
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


@pytest.mark.parametrize(
    ("lines", "detail"),
    [
        ([_entry("a"), _entry("b")], "2 record(s) from the first record"),
        (
            [_entry("a"), BOUNDARY, _entry("b")],
            "2 record(s) from the newest boundary",
        ),
    ],
)
def test_handle_reads_the_window_in_precompact_mode(
    tmp_path: Path, lines: list[str], detail: str
) -> None:
    result = HandlerCompactPackageRead().handle(
        ModelCompactPackageReadRequest(
            transcript_path=str(_write(tmp_path, lines)), mode="precompact"
        )
    )
    assert result.found is True
    assert result.package == _joined(lines[-2:])
    assert result.detail == detail


def test_handle_in_precompact_mode_reports_an_unreadable_transcript(
    tmp_path: Path,
) -> None:
    result = HandlerCompactPackageRead().handle(
        ModelCompactPackageReadRequest(
            transcript_path=str(tmp_path / "gone"), mode="precompact"
        )
    )
    assert (result.found, result.package) == (False, "")
    assert result.detail == "the transcript is empty or unreadable"


def test_the_contract_declares_the_mode_input() -> None:
    contract = yaml.safe_load(
        (HANDLER_FILE.parents[1] / "contract.yaml").read_text(encoding="utf-8")
    )
    assert set(contract["inputs"]) == set(ModelCompactPackageReadRequest.model_fields)
