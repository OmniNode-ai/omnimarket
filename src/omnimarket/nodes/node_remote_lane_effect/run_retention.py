# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host closeout retention. Standalone stdlib payload for a remote Python interpreter.

The launcher supplies its final receipt and current ledger after closing ownership.
The run folder goes whole, and only when every question of
``HandlerRetentionDecision`` passes; the context folder stays. Unknown ownership,
missing evidence, unsaved work and any failed reading keep the folder. No archive of
another run is touched.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from .handlers.handler_retention_decision import HandlerRetentionDecision
from .handlers.handler_retention_effects import HandlerRetentionEffects, _kept_paths
from .handlers.retention_tree_safety import _inside
from .models.model_retention_readings import EndedRun

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,160}\Z")
# Beyond the ordinary ends, the guard stops, usage limits and setup refusals of a lane
# whose engine ended or never started. The receipt's final flag and a TERMINAL that
# closes the lane's CLAIM are still required, so none of these frees a live lane.
_FINAL_NAMES = """done failed rejected-no-delegation interrupted timeout remote-failed
lane-error lane-timeout no-result crashed host-limited guard-runtime-max
guard-memory-max glm-usage-limit codex-usage-limit host-auth-expired landing-failed
glm-key-missing codex-missing codex-not-logged-in codex-sandbox-unavailable kb-absent
capability-unavailable"""
_FINAL = frozenset(_FINAL_NAMES.split())
_ARTIFACT_KEYS = frozenset({"report", "report_path", "result_file", "result_path"})


def _owners(ledger: str) -> tuple[set[str], set[str], set[tuple[str, str]]]:
    active: dict[str, str] = {}
    known: set[str] = set()
    runs: set[tuple[str, str]] = set()
    for line in ledger.splitlines():
        parts = [cell.strip() for cell in line.split(" | ")]
        if len(parts) < 3:
            continue
        cells = dict(cell.split("=", 1) for cell in parts[2:] if "=" in cell)
        lane = cells.get("lane", "")
        if parts[1] == "CLAIM" and lane:
            active[lane] = parts[0]
            known.add(lane)
            runs.add((lane, cells.get("run", "")))
        elif (
            parts[1] == "TERMINAL"
            and cells.get("closes-CLAIM") == active.get(lane)
            and lane in active
        ):
            del active[lane]
    return set(active), known, runs


def _references(value: Any) -> list[str]:
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _ARTIFACT_KEYS and isinstance(item, str) and item.startswith("/"):
                paths.append(item)
            elif isinstance(item, (dict, list)):
                paths.extend(_references(item))
    elif isinstance(value, list):
        for item in value:
            paths.extend(_references(item))
    return paths


def retain_run(
    root: Path,
    receipt: dict[str, Any],
    ledger: str,
    *,
    keep_days: int = 7,
    delete: bool = False,
    declared: dict[str, object] | None = None,
    owner: str | None = None,
    kept_words: Iterable[str] = (),
) -> dict[str, Any]:
    """Archive one final run and remove its run folder when every question passes.

    ``declared``, ``owner`` and ``kept_words`` are read on the launching side. Without
    them nothing is let through, no history is vouched for by ancestry and only the
    record given here speaks of kept trees.
    """
    # A host may reach its lab-run directory through a link ($HOME/lab-run to a RAM
    # filesystem). Work on the resolved directory; the tree checks below still
    # refuse any link inside it.
    given = root.absolute()
    root = given.resolve()
    if given.name != "lab-run" or root.name != "lab-run" or not root.is_dir():
        raise ValueError("lab root must resolve to a real lab-run directory")
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
        raise ValueError("keep_days must be a positive integer")
    lane, run = receipt.get("lane"), receipt.get("run_id")
    if (
        not isinstance(lane, str)
        or not isinstance(run, str)
        or not _NAME.fullmatch(lane)
        or not _NAME.fullmatch(run)
    ):
        raise ValueError("unsafe lane or run name")
    if receipt.get("final") is not True or receipt.get("status") not in _FINAL:
        raise ValueError("receipt is not final")
    ended_at = datetime.fromisoformat(
        str(receipt.get("ended_at", "")).replace("Z", "+00:00")
    )
    if ended_at.tzinfo is None:
        raise ValueError("ended_at must name a timezone")
    active, known, runs = _owners(ledger)
    if lane not in known or lane in active:
        raise ValueError("lane ownership not closed in ledger")
    if (lane, run) not in runs:
        raise ValueError("receipt run does not match a ledger CLAIM")
    trees = [root / "runs" / run, root / "runs" / (run + ".ctx")]
    archive = root / "reports" / lane / run
    for path in [*trees, archive]:
        _inside(root, path)
    references = _references(receipt)
    references.extend(
        re.findall(
            r"(?:report|result_file|result_path)=(/[^\s|`]+)",
            str(receipt.get("result", "")),
        )
    )
    words = list(kept_words)
    for line in ledger.splitlines():
        words.extend(_kept_paths(line))
        if f" | lane={lane} |" in line:
            references.extend(
                re.findall(r"(?:report|result_file|result_path)=(/[^\s|`]+)", line)
            )
    request = EndedRun(
        root=str(root),
        given_root=str(given),
        lane=lane,
        run=run,
        receipt=receipt,
        ledger=ledger,
        references=tuple(
            str(root) + p[len(str(given)) :] if p.startswith(f"{given}{os.sep}") else p
            for p in references
        ),
        declared=declared or {},
        owner=owner,
        kept_words=tuple(words),
        delete=delete,
    )
    return HandlerRetentionEffects.handle(request, HandlerRetentionDecision)._asdict()


def _kept_words(receipt: dict[str, Any], ledger: str) -> list[str]:
    """Every kept word of the record and of the rows the relay refused."""
    words = [path for line in ledger.splitlines() for path in _kept_paths(line)]
    relayed = receipt.get("ledger")
    if isinstance(relayed, dict):
        for row in (relayed.get("lane_rows_relayed") or {}).get("refused") or []:
            words.extend(_kept_paths(json.dumps(row, ensure_ascii=False)))
    return words


def retention_script(
    root: str,
    receipt: dict[str, Any],
    ledger: str,
    *,
    keep_days: int = 7,
    delete: bool = False,
) -> str:
    """Ship this exact tested stdlib implementation; no host package upgrade needed."""
    import base64

    # A kept word is taken from every row, before the rows are filtered.
    kept_words = _kept_words(receipt, ledger)

    ledger = "\n".join(
        line
        for line in ledger.splitlines()
        if " | CLAIM |" in line or " | TERMINAL |" in line
    )
    payload = base64.b64encode(
        json.dumps(
            {
                "root": root,
                "receipt": receipt,
                "ledger": ledger,
                "keep_days": keep_days,
                "delete": delete,
                "declared": _declared_for_launch(),
                "owner": _owner_for_launch(receipt),
                "kept_words": kept_words,
            }
        ).encode()
    ).decode()
    # The host runs stdlib Python and does not import a separately installed Market
    # package: the models and handlers travel in the program, without their imports
    # of one another.
    here = Path(__file__).parent
    parts = [Path(__file__).read_text().split("\ndef retention_script(", 1)[0]]
    parts.extend((here / name).read_text() for name in _SHIPPED)
    source = "\n".join(
        _without_package_imports(part, keep_future=index == 0)
        for index, part in enumerate(parts)
    )
    return (
        "python3 - <<'LANE_RETENTION_PY'\n"
        + source
        + f"""\nimport base64
request = json.loads(base64.b64decode({payload!r}))
request['root'] = Path(request['root'])
try:
    print('LANE-RETENTION ' + json.dumps(retain_run(**request), sort_keys=True))
except (OSError, ValueError) as exc:
    print('LANE-RETENTION-KEPT ' + str(exc))
    raise SystemExit(1)
LANE_RETENTION_PY
"""
    )


_SHIPPED = (
    "models/model_retention_readings.py",
    "handlers/retention_tree_safety.py",
    "handlers/retention_artifacts.py",
    "handlers/handler_retention_decision.py",
    "handlers/handler_retention_effects.py",
)


def _without_package_imports(source: str, *, keep_future: bool) -> str:
    """Drop the relative imports, and every future import but the program's first."""
    import ast

    lines = source.split("\n")
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and (
            node.level or (node.module == "__future__" and not keep_future)
        ):
            for number in range(node.lineno - 1, node.end_lineno or node.lineno):
                lines[number] = ""
    return "\n".join(lines)


def _declared_for_launch() -> dict[str, object]:
    """What the contract declares for the removal, and where repositories live."""
    from importlib import resources

    import yaml

    from omnimarket.config.service_endpoints import service_endpoint_url

    packaged = resources.files(__package__).joinpath("contract.yaml")
    contract = yaml.safe_load(packaged.read_text("utf-8"))
    declared: dict[str, object] = dict(contract["retention_declared"])
    home = service_endpoint_url("github.web_url")
    declared["repository_address"] = home + "/{owner}/{repo}.git"
    return declared


def _owner_for_launch(receipt: dict[str, Any]) -> str | None:
    """The owner named by the job's own record beside the receipt, or ``None``."""
    job, repo = receipt.get("job"), receipt.get("repo")
    if not isinstance(job, dict) or not isinstance(repo, dict):
        return None
    try:
        record = json.loads(Path(str(job.get("file"))).read_text())
    except (OSError, ValueError):
        return None
    return HandlerRetentionDecision.accept_owner(
        record,
        str(job.get("job_id") or ""),
        str(receipt.get("lane") or ""),
        str(receipt.get("run_id") or ""),
        str(repo.get("repo") or ""),
        str(repo.get("sha") or ""),
    )


def main() -> int:
    """Build the host payload in the dispatch interpreter, without deleting locally.

    The stdlib launcher invokes this module through its dispatch venv instead of
    importing Market into the launcher's unrelated system Python. Only the emitted
    script is sent to the host, where the existing ownership/archive guards apply.
    """
    import argparse
    import sys

    from .models.model_remote_lane_retention import ModelRemoteLaneRetentionRequest

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--script", required=True, type=Path, help="JSON retention request"
    )
    args = parser.parse_args()
    try:
        request = ModelRemoteLaneRetentionRequest.model_validate_json(
            args.script.read_text(), strict=True
        )
        script = retention_script(**request.model_dump())
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"LANE-RETENTION-KEPT {exc}\n")
        return 1
    sys.stdout.write(script)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
