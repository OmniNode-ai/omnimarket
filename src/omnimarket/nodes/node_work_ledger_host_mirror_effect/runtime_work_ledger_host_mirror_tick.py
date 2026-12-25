# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the work ledger host mirror, the unit the host installer renders (OMN-25537).

The unit passes ``--omni-home`` and ``--state-dir`` and declares ``ONEX_LEDGER_BUS_READ_COMMAND``. The mirror is
``<omni-home>/.onex_state/ledger-mirror/host-ledger-mirror.md`` (authority rows, 1 day) and
``host-ledger-rulings.md`` (rulings and consents, 30 days) and ``archive/pinned-rulings-split.md`` (the rulings a brief cites, any age, copied from the host archive rolls). ``last-run.json`` in the state directory holds
the tick's receipt, with the mirror's lag behind the record, so the unit's installer can tell a ticking unit from a
silent one. Exit 0: the mirror holds every row the record held at the read. Exit 1: the read failed or the page
bound ended the tick; the next tick resumes. Exit 3: the unit supplies no read command.

With ``ONEX_LEDGER_MIRROR_SEED_FROM`` naming the mirror directory a timer on the same machine keeps, a tick with no mirror of
its own copies its window from there and reads nothing from the bus; a copy older than the contract's ``delivery.max_seconds``,
or no copy, is read from the bus as before (OMN-19998).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.adapter_bus_read import (
    BusLedgerRowsReader,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.handler_work_ledger_host_mirror import (
    HandlerHostMirrorSeed,
    HandlerPinnedRulingsMirror,
    HandlerWorkLedgerHostMirror,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_seed import (
    EnumHostMirrorSeedStatus,
    ModelHostMirrorSeedRequest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_settings import (
    ModelHostMirrorSettings,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_pinned_rulings_mirror import (
    EnumPinnedRulingsStatus,
    ModelPinnedRuling,
    ModelPinnedRulingsRequest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_work_ledger_host_mirror import (
    EnumHostMirrorStatus,
    ModelHostMirrorRequest,
    ModelHostMirrorResult,
)

NODE_NAME = "node_work_ledger_host_mirror_effect"
READ_COMMAND_ENV = "ONEX_LEDGER_BUS_READ_COMMAND"
MIRROR_DIRECTORY = ".onex_state/ledger-mirror"
# The rows a lane reads to find an authority or an owner, not the status and friction rows that are most of the
# ledger (about 10,500 rows a day against about 4,000).
AUTHORITY_KINDS = (
    "RULING",
    "OPERATOR-CONSENT",
    "MSG",
    "ACK",
    "HOLD",
    "RELEASE",
    "CLAIM",
    "TERMINAL",
    "CORRECTION",
)
RULING_KINDS = ("RULING", "OPERATOR-CONSENT")
DAY_SECONDS = 86400


@dataclass(frozen=True)
class Stream:
    """One mirror file: the row kinds it holds and how far back the first read goes."""

    name: str
    kinds: tuple[str, ...]
    window_seconds: int


# The recent authority rows in one file; a ruling is cited for weeks, so the rulings and consents go back further.
STREAMS = (
    Stream("host-ledger-mirror", AUTHORITY_KINDS, DAY_SECONDS),
    Stream("host-ledger-rulings", RULING_KINDS, 30 * DAY_SECONDS),
)
# The rulings a brief template cites by stamp and lane, carried on every host's mirror whatever their age (OMN-26412). The
# 30 day stream above drops them: the standing landing ruling is older, so a brief built on a lab host stopped at
# `lane_brief.py constraints` exit 3. Each is copied verbatim from the host's own archive rolls (the registry clone
# tracks them; the bus projection holds no row that old) onto `archive/pinned-rulings-split.md` beside the mirror, where
# the brief reader already looks. A template that cites another old ruling adds its stamp and lane here.
PINNED_RULINGS = (ModelPinnedRuling(ts="2026-09-29T06:34:17Z", lane="orchestrator-83"),)
ARCHIVE_ROLLS_DIRECTORY = "docs/tracking/archive"
PINNED_ROLL = "archive/pinned-rulings-split.md"
# A read that hangs ends at the bound from ModelHostMirrorSettings (default 90 s, above the 63.2 s slowest read measured
# on a saturated host on 2026-12-14) with the pages before it kept.


def _seed_max_age_seconds() -> int:
    """How old a kept mirror's newest row may be: the contract's own bound on how far a host's mirror trails the record."""
    delivery = load_packaged_contract_section(NODE_NAME, "delivery")
    if not isinstance(delivery, dict):
        raise ValueError(f"{NODE_NAME} declares no delivery block")
    return int(delivery["max_seconds"])


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"{NODE_NAME}.tick", description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument(
        "--only",
        action="append",
        choices=[stream.name for stream in STREAMS],
        default=[],
        help="mirror only this stream (repeatable); the pinned rulings are copied only when no stream is named",
    )
    parser.add_argument(
        "--window-seconds",
        type=int,
        default=None,
        help="how far back the first read of each mirrored stream goes, in place of the stream's own window",
    )
    parser.add_argument(
        "--pinned-rolls-dir",
        type=Path,
        default=None,
        help="a directory of archive rolls (*-split.md) the pinned rulings are copied from, in place of the registry's own archive; "
        "with it the pinned rulings are copied even when a stream is named",
    )
    args = parser.parse_args(argv)
    if args.window_seconds is not None and args.window_seconds <= 0:
        parser.error("--window-seconds must be positive")
    streams = tuple(s for s in STREAMS if not args.only or s.name in args.only)
    ran_at = datetime.now(UTC).isoformat()
    command = shlex.split(os.environ.get(READ_COMMAND_ENV, ""))
    if not command:
        message = (
            f"{READ_COMMAND_ENV} is not set: the unit declares the ledger read command"
        )
        sys.stderr.write(f"INDETERMINATE: {message}\n")
        _write_atomically(
            args.state_dir / "last-run.json",
            json.dumps({"ran_at": ran_at, "exit_code": 3, "indeterminate": message}),
        )
        return 3
    settings = ModelHostMirrorSettings()
    seeder = HandlerHostMirrorSeed()

    def mirror_stream(stream: Stream) -> ModelHostMirrorResult:
        state_path = args.state_dir / f"{stream.name}-state.json"
        mirror_path = args.registry_root / MIRROR_DIRECTORY / f"{stream.name}.md"
        window_seconds = args.window_seconds or stream.window_seconds
        seed_note = ""
        if settings.seed_from is not None and not state_path.exists():
            seed = seeder.handle(
                ModelHostMirrorSeedRequest(
                    source_path=settings.seed_from / f"{stream.name}.md",
                    mirror_path=mirror_path,
                    window_seconds=window_seconds,
                    max_age_seconds=_seed_max_age_seconds(),
                )
            )
            if seed.status is EnumHostMirrorSeedStatus.SEEDED:
                return ModelHostMirrorResult(
                    status=EnumHostMirrorStatus.MIRRORED,
                    rows_appended=seed.rows_written,
                    pages=0,
                    mirror_path=str(mirror_path),
                    mirror_newest_row_ts=seed.newest_row_ts,
                    detail=seed.detail,
                )
            seed_note = f"; read the bus because {seed.detail}"
        handler = HandlerWorkLedgerHostMirror(
            BusLedgerRowsReader(
                command,
                settings.read_timeout_seconds,
                stream.kinds,
                # A read of the whole window is a snapshot: only its lines are written.
                snapshot_page_size=settings.snapshot_page_size
                if HandlerWorkLedgerHostMirror.reads_a_window(state_path)
                else None,
            )
        )
        result = handler.handle(
            ModelHostMirrorRequest(
                mirror_path=mirror_path,
                state_path=state_path,
                window_seconds=window_seconds,
            )
        )
        return result.model_copy(update={"detail": result.detail + seed_note})

    # The streams read at the same time (OMN-28047): each owns its own mirror file, state file and read, so a tick takes the
    # longest single read and not the sum, and the unit's run limit is one read bound plus the start allowance.
    with ThreadPoolExecutor(max_workers=max(1, len(streams))) as pool:
        futures = {
            stream.name: pool.submit(mirror_stream, stream) for stream in streams
        }
        results = {name: future.result() for name, future in futures.items()}
    # A pod that mirrors one stream for a lane snapshot holds no archive roll of its own to copy the pinned rulings from: it
    # copies them only from the directory of rolls it is handed.
    pinned = (
        None
        if args.only and args.pinned_rolls_dir is None
        else HandlerPinnedRulingsMirror().handle(
            ModelPinnedRulingsRequest(
                rolls_directory=args.pinned_rolls_dir
                or args.registry_root / ARCHIVE_ROLLS_DIRECTORY,
                target_path=args.registry_root / MIRROR_DIRECTORY / PINNED_ROLL,
                pinned=PINNED_RULINGS,
            )
        )
    )
    code = (
        0
        if all(r.status is EnumHostMirrorStatus.MIRRORED for r in results.values())
        and (pinned is None or pinned.status is EnumPinnedRulingsStatus.MIRRORED)
        else 1
    )
    for name, result in results.items():
        sys.stdout.write(
            f"{NODE_NAME} {name} {result.status.value} rows_appended={result.rows_appended} "
            f"lag_seconds={result.lag_seconds} {result.detail}\n"
        )
    if pinned is not None:
        sys.stdout.write(
            f"{NODE_NAME} pinned-rulings {pinned.status.value} rows_written={pinned.rows_written} {pinned.detail}\n"
        )
    _write_atomically(
        args.state_dir / "last-run.json",
        json.dumps(
            {
                "ran_at": ran_at,
                "exit_code": code,
                "results": {n: r.model_dump(mode="json") for n, r in results.items()},
                "pinned_rulings": (
                    pinned.model_dump(mode="json") if pinned is not None else None
                ),
            }
        ),
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
