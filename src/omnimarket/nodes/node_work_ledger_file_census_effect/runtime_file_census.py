# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_file_census_effect``: the census against its ratchet.

Exit 0: every counted repository is at or under its ratchet row; a repository with no clone is not counted and is
named on a ``CENSUS-ABSENT`` line, never a reason to print no count (operator ruling 2026-11-24T16:19:26Z). Exit 1: a
count grew past its row (red). Exit 69: no repository is present, a repository is unreadable, a repository has no
ratchet row, or the ratchet file is unreadable: nothing is passed on a read that failed. ``--lower`` rewrites the ratchet file with
every lowerable count lowered after a passing run; it never raises a row.

``--run-readers`` runs the listed reader commands instead of counting (OMN-27896): exit 0 when every one answers a row
with no ledger file and every counted runtime opener has a command, 1 when one is red, 69 when a repository with listed
commands is absent or unreadable, or the overlay has no ``reader_run``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.emission_sink import (
    InMemoryEmissionSink,
    JsonlEmissionSink,
    ProtocolEmissionSink,
)
from omnimarket.handlers.repository_retirement_policy import load_retirement_policy
from omnimarket.nodes.node_work_ledger_file_census_effect.adapters import (
    GitRepositorySource,
    SubprocessReaderProcess,
    SystemReaderClock,
    YamlFileBaselineStore,
    YamlRatchetStore,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.handlers import (
    HandlerFileCensus,
    HandlerReaderRun,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.models import (
    ModelCensusDailyRecord,
    ModelCensusOverlay,
    ModelCensusRepository,
    ModelCensusRequest,
    ModelReaderRunRequest,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.overlay import (
    OVERLAY_FILE_ENV,
    load_overlay,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.protocols import (
    ProtocolReaderClock,
    ProtocolReaderProcess,
    ProtocolRepositorySource,
)

_RED = ("ratchet-grew", "new-file-reader")
_HEADER = (
    "# Shrink-only ratchet: executable readers and writers of the ledger file's name or path variable,\n"
    "# counted in files per repository. A count above its row fails; `--lower` only ever lowers a row.\n"
    "# The `files` table holds, for each repository, the files that hold such a reader or writer with their\n"
    "# line counts (run with --per-file): a file with no row, or with more lines than its row, fails the\n"
    "# census (new code opening the ledger file). `--lower` drops a cleared file and never adds one.\n"
)


def _run_readers(
    overlay: ModelCensusOverlay,
    root: Path,
    directory_of: Mapping[str, str],
    environ: Mapping[str, str],
    sink: ProtocolEmissionSink,
    repositories: Sequence[str] | None,
    record: bool,
) -> int:
    container = ModelONEXContainer()
    ports: tuple[tuple[type[Any], object], ...] = (
        (ModelCensusOverlay, overlay),
        (
            ProtocolRepositorySource,
            GitRepositorySource(root, overlay.max_file_bytes, directory_of),
        ),
        (
            ProtocolReaderProcess,
            SubprocessReaderProcess(root, directory_of, environ=environ),
        ),
        (ProtocolEmissionSink, sink),
        (ProtocolReaderClock, SystemReaderClock()),
    )
    for key, instance in ports:
        asyncio.run(container.service_registry.register_instance(key, instance))
    handler = HandlerReaderRun(container)
    result = handler.handle(
        ModelReaderRunRequest(
            correlation_id=uuid.uuid4().hex,
            repositories=tuple(repositories) if repositories else None,
        )
    )
    for command in result.commands:
        sys.stdout.write(
            f"READER-RUN {command.repository} {command.name} state={command.state.value} "
            f"exit={command.exit_code} rows={command.rows} newest={command.newest_row or 'none'} "
            f"{command.detail}\n"
        )
    for opener in result.uncovered:
        sys.stdout.write(f"READER-RUN-UNCOVERED {opener}\n")
    for name in result.absent_repositories:
        sys.stdout.write(f"READER-RUN-ABSENT {name}\n")
    sys.stdout.write(
        f"READER-RUN commands={len(result.commands)} uncovered={len(result.uncovered)} "
        f"passed={'yes' if result.passed else 'no'} "
        f"failure={result.failure_code or 'none'} {result.failure_detail}\n"
    )
    if record:
        sys.stdout.write(f"READER-RUN-RECORD {result.model_dump_json()}\n")
    if result.passed:
        return 0
    unread = ("repo-absent", "repo-unreadable", "reader-run-not-configured")
    return 69 if result.failure_code in unread else 1


def main(
    argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="node_work_ledger_file_census_effect")
    parser.add_argument(
        "--repos", nargs="*", help="registered names; default every one"
    )
    parser.add_argument("--lower", action="store_true")
    parser.add_argument(
        "--run-readers",
        action="store_true",
        help="in place of the census, start every reader command the overlay lists with the ledger path variable "
        "naming a file that does not exist; red on a file or attribute error, no row, or an unlisted opener",
    )
    parser.add_argument(
        "--directory",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="where a registered repository sits when it is not <root>/<name>",
    )
    parser.add_argument(
        "--ratchet-file",
        default=None,
        metavar="PATH",
        help="where this repository's ratchet file is, in place of the overlay's ratchet_file",
    )
    parser.add_argument(
        "--per-file",
        action="store_true",
        help="also hold the per-file rows of the ratchet file's `files` table: a file with no row, or "
        "more reader or writer lines than its row, fails",
    )
    parser.add_argument(
        "--register",
        default=None,
        metavar="NAME",
        help="the repository this run counts, registered for this run in place of the overlay's "
        "repositories list; its checkout is named with --directory",
    )
    parser.add_argument(
        "--packaged-overlay",
        action="store_true",
        help="use the overlay shipped with this node in place of one found "
        "under the overlay roots",
    )
    parser.add_argument("--verbose", action="store_true", help="print every hit")
    parser.add_argument(
        "--record",
        action="store_true",
        help="after the CENSUS lines, print the daily record (the per-repository counts and the "
        "runtime-code count) as one typed JSON line, whether the run passed or failed",
    )
    parser.add_argument(
        "--json-facts",
        action="store_true",
        help="print only the facts reading 2 of the no-file readings takes, as JSON",
    )
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    packaged = Path(__file__).resolve().parent / "overlay.example.yaml"
    overlay = load_overlay(
        {**env, OVERLAY_FILE_ENV: str(packaged)} if args.packaged_overlay else env
    )
    if args.register:
        overlay = overlay.model_copy(
            update={
                "repositories": (
                    ModelCensusRepository(name=args.register, own_line=False),
                )
            }
        )
    # A repository the host reconcile policy declares retired is no longer a registry repository, so the census
    # neither requires its checkout nor counts it.
    retired = frozenset(load_retirement_policy().retired_repositories)
    overlay = overlay.model_copy(
        update={
            "repositories": tuple(
                r for r in overlay.repositories if r.name not in retired
            )
        }
    )
    root_text = env.get(overlay.registry_root_env, "").strip()
    if not root_text:
        sys.stderr.write(f"CENSUS unreadable: {overlay.registry_root_env} is not set\n")
        return 69
    journal = env.get(overlay.journal_env, "").strip()
    sink: ProtocolEmissionSink = (
        JsonlEmissionSink(Path(journal)) if journal else InMemoryEmissionSink()
    )
    if args.run_readers:
        return _run_readers(
            overlay,
            Path(root_text),
            dict(item.split("=", 1) for item in args.directory),
            env,
            sink,
            args.repos,
            args.record,
        )
    store = YamlRatchetStore(
        Path(args.ratchet_file) if args.ratchet_file else Path(overlay.ratchet_file)
    )
    baseline = (
        YamlFileBaselineStore(Path(args.ratchet_file or overlay.ratchet_file))
        if args.per_file or overlay.per_file
        else None
    )
    result = HandlerFileCensus(
        overlay,
        GitRepositorySource(
            Path(root_text),
            overlay.max_file_bytes,
            dict(item.split("=", 1) for item in args.directory),
        ),
        store,
        sink,
        backend="real" if journal else "in_memory",
        baseline=baseline,
    ).handle(
        ModelCensusRequest(
            correlation_id=uuid.uuid4().hex,
            repositories=tuple(args.repos) if args.repos else None,
        )
    )
    if args.json_facts:
        unit_suffixes = (".plist", ".service", ".timer")
        sys.stdout.write(
            json.dumps(
                {
                    "total_files": result.total_files,
                    "own_line_files": sum(c.files for c in result.counts if c.own_line),
                    "units_naming_path": sorted(
                        {
                            f"{c.repository}/{h.path}"
                            for c in result.counts
                            for h in c.hits
                            if h.path.endswith(unit_suffixes)
                        }
                    ),
                }
            )
            + "\n"
        )
        return 0 if result.passed else (1 if result.failure_code in _RED else 69)
    for count in result.counts:
        line = "own-line" if count.own_line else "counted"
        sys.stdout.write(
            f"CENSUS {count.repository} {line} state={count.state} files={count.files} "
            f"runtime={count.runtime_files} readers={count.readers} writers={count.writers} ratchet={count.ratchet}\n"
        )
        for new in count.new_readers:
            sys.stdout.write(f"  NEW-READER {new}\n")
        if args.verbose:
            for hit in count.hits:
                sys.stdout.write(f"  {hit.kind.value} {hit.path}:{hit.line}\n")
    sys.stdout.write(
        f"CENSUS total={result.total_files} runtime={result.runtime_files} "
        f"passed={'yes' if result.passed else 'no'} "
        f"failure={result.failure_code or 'none'} {result.failure_detail}\n"
    )
    # one line per absent repository, so the run's own output names each one the counts leave out
    for name in result.absent_repositories:
        sys.stdout.write(f"CENSUS-ABSENT {name}\n")
    if args.record:
        record = ModelCensusDailyRecord.from_result(
            result, datetime.now(UTC).date().isoformat()
        )
        sys.stdout.write(f"CENSUS-RECORD {record.model_dump_json()}\n")
    if result.passed and args.lower:
        store.write(result.lowered_ratchet, _HEADER)
        if baseline is not None:
            baseline.write(result.lowered_baseline, _HEADER)
    if result.passed:
        return 0
    return 1 if result.failure_code in _RED else 69
