# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One reading: copy the commit, index it with no network, return typed claims.

The result is evidence for a reader or another check. It is never a gate, and what
the graph could not settle is in ``unknowns`` with the reason.
"""

from __future__ import annotations

import ast
import json
import subprocess
import tempfile
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from functools import partial
from itertools import starmap
from pathlib import Path
from typing import Any, Literal, NamedTuple

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_enola_graph_effect.adapters.enola_process import (
    EnolaFailedError,
    EnolaRefusedError,
    Fetch,
    copy_commit,
    generate,
    install_binary,
    lines_in_clone,
    read_text,
    resolve_commit,
    text_files,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    is_test_path,
    reached_by_tests,
    read_graph,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_findings import (
    Mention,
    ReadText,
    absent_uses,
    contract_handlers,
    dispatch_targets,
    index_mentions,
    lines_by_name,
    settle_against_users,
    untested_handlers,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.part_ranges import (
    part_reading,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.signature_calls import (
    broken_callers,
    signature_of,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaCallHint,
    ModelEnolaCoverage,
    ModelEnolaFinding,
    ModelEnolaGraphRequest,
    ModelEnolaGraphResult,
    ModelEnolaPlace,
    ModelEnolaRepo,
    ModelEnolaSettings,
)
from omnimarket.nodes.node_enola_graph_effect.protocols.protocol_enola_ports import (
    ProtocolEnolaPorts,
)

# The registry reads its key as a class, and a Protocol is one only to the interpreter.
PORTS_PROTOCOL: type[Any] = ProtocolEnolaPorts


def _mentions(
    tree: Path, output_dir: str, names: Collection[str]
) -> Mapping[str, tuple[Mention, ...]]:
    return index_mentions(text_files(tree, output_dir), names)


def _elsewhere(
    repos: tuple[ModelEnolaRepo, ...], timeout: int, names: Collection[str]
) -> Mapping[str, tuple[Mention, ...]]:
    found: dict[str, tuple[Mention, ...]] = {}
    for repo in repos:
        rows = lines_in_clone(repo, names, timeout)
        for name, places in lines_by_name(starmap(Mention, rows), names).items():
            found[name] = (*found.get(name, ()), *places)
    return found


def _limited(
    claims: Iterable[ModelEnolaFinding], limit: int
) -> tuple[tuple[ModelEnolaFinding, ...], dict[str, int]]:
    """At most ``limit`` of each type, and how many there were."""
    totals: dict[str, int] = defaultdict(int)
    kept = []
    for claim in sorted(claims, key=lambda c: (c.finding_type, c.file_path, c.line)):
        totals[claim.finding_type] += 1
        if totals[claim.finding_type] <= limit:
            kept.append(claim)
    return tuple(kept), dict(totals)


def install_pinned(
    settings: ModelEnolaSettings, fetch: Fetch, source: Path | None = None
) -> Path:
    """Put the pinned binary in place, under the release the contract pins.

    A release built from a public commit has no wheel: it is never fetched, and
    the install without a file on the host is refused with the file it wants.
    """
    if source is None and settings.release.commit is not None:
        raise EnolaRefusedError(
            f"the pinned build is made from public commit {settings.release.commit} "
            "and no wheel exists for it: give the binary file already on this "
            "host (install --from-file <path>)"
        )
    if source is None and settings.wheel_url is None:
        raise EnolaRefusedError(
            "the pinned release is a published wheel and the settings name no "
            "wheel_url: give the file on this host (install --from-file <path>)"
        )
    return install_binary(settings, fetch, source)


def _names_in(text: str, name: str, first: int, last: int) -> int | None:
    """The first line in the range that names ``name``, calling it or not."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.Attribute):
            leaf = node.id if isinstance(node, ast.Name) else node.attr
            if leaf == name and first <= node.lineno <= last:
                return node.lineno
    return None


class _Dismissed(NamedTuple):
    """What the hints took out of the graph, so that no claim rests on it."""

    used: frozenset[str]
    used_by_production: frozenset[str]
    reached_by_tests: frozenset[str]


def _split_call_hints(
    graph: CodeGraph, held: str, repo: ModelEnolaRepo
) -> tuple[CodeGraph, tuple[tuple[str, ModelEnolaCallHint], ...], _Dismissed]:
    """Take the links of kind calls whose targets are classes out of the uses.

    They are carried as hints instead: a class is only called by constructing
    it, and the kind of the target comes from the graph's own row, never from
    text. Only the caller's own link goes, and only while the caller has no
    link of another kind to that class.
    """
    proven: set[tuple[str, str]] = set()
    called: set[tuple[str, str]] = set()
    by_test: set[tuple[str, str]] = set()
    sites: list[tuple[str, ModelEnolaCallHint]] = []
    for raw in held.splitlines():
        if not raw.strip():
            continue
        fact: dict[str, Any] = json.loads(raw)
        name, path = str(fact["name"]), str(fact.get("file") or "")
        at = int(fact.get("line") or 1)
        test = str(fact["kind"]) == "test_ref" or is_test_path(path)
        for relation in fact.get("relations") or ():
            if not relation.get("target_id"):
                continue
            target = str(relation["target"])
            symbol = graph.symbols.get(target)
            if symbol is None or symbol.kind != "class":
                continue
            if relation.get("kind") != "calls":
                proven.add((name, target))
                continue
            called.add((name, target))
            if test:
                by_test.add((name, target))
            hint = ModelEnolaCallHint(
                repo=repo.name,
                symbol=symbol.short,
                caller=name,
                file_path=path,
                line=at,
                note=(
                    "the graph links this place to the class by a call; a "
                    "class is only called by constructing it"
                ),
            )
            sites.append((target, hint))
    alone = called - proven
    users = {
        target: tuple(user for user in found if (user[0], target) not in alone)
        for target, found in graph.users.items()
    }
    uses = {
        caller: tuple(t for t in found if (caller, t) not in alone)
        for caller, found in graph.uses.items()
    }
    stripped = graph._replace(users=users, uses=uses)
    dismissed = _Dismissed(
        used=frozenset(target for _, target in alone),
        used_by_production=frozenset(target for _, target in alone - by_test),
        reached_by_tests=frozenset(reached_by_tests(graph))
        - reached_by_tests(stripped),
    )
    sites.sort(key=lambda s: (s[1].symbol, s[1].file_path, s[1].line, s[1].caller))
    return stripped, tuple(sites), dismissed


def _doubt_dismissed(
    claims: Iterable[ModelEnolaFinding], graph: CodeGraph, dismissed: _Dismissed
) -> Iterator[ModelEnolaFinding]:
    """A claim of absence that holds only because a hint was set aside is unknown.

    A hint proves no call, and it does not prove that there is none.
    """
    names = {(s.path, s.line, s.short): s.name for s in graph.symbols.values()}
    for claim in claims:
        name = names.get((claim.file_path, claim.line, claim.symbol))
        rests = False
        if name is None or claim.unknown_reason is not None:
            pass
        elif claim.finding_type == "HANDLER_WITHOUT_TEST":
            rests = not dismissed.reached_by_tests.isdisjoint(graph.with_members(name))
        elif claim.finding_type == "CODE_UNREACHED":
            rests = name in dismissed.used
        elif claim.finding_type in {"CODE_TESTS_ONLY", "HANDLER_WITHOUT_CONTRACT"}:
            rests = name in dismissed.used_by_production
        if rests:
            yield claim.model_copy(
                update={
                    "unknown_reason": (
                        "only a call hint on a class stands against this: it is "
                        "not a proven call, and not proof that there is none"
                    )
                }
            )
        else:
            yield claim


def _hinted_callers(
    base: CodeGraph,
    head: CodeGraph,
    hints: tuple[tuple[str, ModelEnolaCallHint], ...],
    repo: ModelEnolaRepo,
    read_base: ReadText,
    read_head: ReadText,
) -> Iterator[ModelEnolaFinding]:
    """A changed constructor whose caller the graph links only by a call hint.

    The caller may only name the class, in an annotation, so the claim comes
    back unknown with the reason instead of a proven call.
    """
    by_target: dict[str, list[ModelEnolaCallHint]] = defaultdict(list)
    for target, hint in hints:
        by_target[target].append(hint)
    for target, found in by_target.items():
        owner = head.symbols.get(target)
        init, before = f"{target}.__init__", base.symbols.get(f"{target}.__init__")
        now = head.symbols.get(init)
        if owner is None or before is None or now is None:
            continue
        if before.body_hash == now.body_hash:
            continue
        old_text, new_text = read_base(before.path), read_head(now.path)
        if old_text is None or new_text is None:
            continue
        old, new = signature_of(old_text, before), signature_of(new_text, now)
        if old is None or new is None or old == new:
            continue
        real = {user for user, _, _ in head.users_of(target)}
        for hint in found:
            if hint.caller in real:
                continue
            text = read_head(hint.file_path)
            if text is None:
                continue
            caller = head.symbols.get(hint.caller)
            first, last = (caller.line, caller.end_line) if caller else (1, 1 << 30)
            named = _names_in(text, owner.short, first, last)
            if named is None:
                continue
            yield ModelEnolaFinding(
                finding_type="SIGNATURE_BREAKS_CALLER",
                repo=repo.name,
                file_path=hint.file_path,
                line=named,
                symbol=owner.short,
                detail=(
                    f"{owner.short} went from {old.text()} to {new.text()}; the graph "
                    f"links {hint.caller} to the class by a call hint alone"
                ),
                evidence=(
                    ModelEnolaPlace(
                        path=now.path, line=now.line, note=new.text()[:160]
                    ),
                ),
                unknown_reason=(
                    "a call hint on a class is not a proven call; the name may "
                    "only be an annotation"
                ),
            )


def _receipt(output: Path, settings: ModelEnolaSettings) -> dict[str, Any]:
    receipt: dict[str, Any] = json.loads(
        (output / "receipt.json").read_text(encoding="utf-8")
    )
    ran = (receipt.get("enola_version"), receipt.get("extractor_version"))
    pinned = (settings.release.version, settings.release.extractor_version)
    if ran != pinned:
        raise EnolaRefusedError(f"the graph was made by {ran}, the pin is {pinned}")
    return receipt


class HandlerEnolaGraph:
    """Reads one repository at one commit."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _ports(self) -> ProtocolEnolaPorts:
        ports: ProtocolEnolaPorts = self._container.get_service(PORTS_PROTOCOL)
        return ports

    def handle(self, request: ModelEnolaGraphRequest) -> ModelEnolaGraphResult:
        settings = self._ports.settings()
        started = time.monotonic()
        failure: Literal["refused", "failed"]
        try:
            repo = next((r for r in settings.repos if r.name == request.repo), None)
            if repo is None:
                raise EnolaRefusedError(f"{request.repo} is not a declared repository")
            Path(settings.work_dir).mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=settings.work_dir) as work:
                result = self._read(settings, repo, request, Path(work))
        except EnolaRefusedError as exc:
            failure, reason = "refused", str(exc)
        except (EnolaFailedError, OSError, ValueError, subprocess.SubprocessError) as e:
            failure, reason = "failed", f"{type(e).__name__}: {e}"
        else:
            return result.model_copy(
                update={"seconds": round(time.monotonic() - started, 1)}
            )
        return ModelEnolaGraphResult(
            correlation_id=request.correlation_id,
            status=failure,
            reason=reason,
            repo=request.repo,
            seconds=round(time.monotonic() - started, 1),
        )

    def _graph(
        self,
        settings: ModelEnolaSettings,
        repo: ModelEnolaRepo,
        sha: str,
        work: Path,
    ) -> tuple[
        Path,
        CodeGraph,
        tuple[tuple[str, ModelEnolaCallHint], ...],
        _Dismissed,
        dict[str, Any],
    ]:
        tree = work / sha / repo.name
        copy_commit(repo, sha, tree, settings.limits.timeout_seconds)
        output = generate(settings, tree, work / "home", self._ports.run)
        receipt = _receipt(output, settings)
        held = (output / "facts.jsonl").read_text(encoding="utf-8")
        graph, hints, dismissed = _split_call_hints(
            read_graph(held.splitlines()), held, repo
        )
        return tree, graph, hints, dismissed, receipt

    def _read(
        self,
        settings: ModelEnolaSettings,
        repo: ModelEnolaRepo,
        request: ModelEnolaGraphRequest,
        work: Path,
    ) -> ModelEnolaGraphResult:
        limits = settings.limits
        sha = resolve_commit(repo, request.ref, limits.timeout_seconds)
        base_sha = None
        if request.base is not None:
            base_sha = resolve_commit(repo, request.base, limits.timeout_seconds)
        tree, graph, hints, dismissed, receipt = self._graph(settings, repo, sha, work)
        if not graph.symbols:
            raise EnolaFailedError("the graph holds no symbol")
        read = partial(read_text, tree)
        mentions = partial(_mentions, tree, settings.release.output_dir)
        absences = [
            *settle_against_users(
                absent_uses(graph, repo, mentions),
                partial(
                    _elsewhere,
                    tuple(r for r in settings.repos if r.name in repo.used_by),
                    limits.timeout_seconds,
                ),
            ),
            *untested_handlers(graph, repo, mentions),
        ]
        claims = [
            *contract_handlers(graph, repo, read),
            *_doubt_dismissed(absences, graph, dismissed),
            *dispatch_targets(graph, repo),
        ]
        if base_sha is not None:
            base_tree, base, _, _, _ = self._graph(settings, repo, base_sha, work)
            read_base = partial(read_text, base_tree)
            claims += broken_callers(base, graph, repo, read_base, read)
            claims += _hinted_callers(base, graph, hints, repo, read_base, read)
        findings, totals = _limited(
            (c for c in claims if c.unknown_reason is None), limits.max_findings
        )
        unknowns, unknown_totals = _limited(
            (c for c in claims if c.unknown_reason is not None), limits.max_unknowns
        )
        parts = None
        if request.part_files:
            parts = part_reading(
                graph,
                repo,
                sha,
                request.part_files,
                {r.root_package for r in settings.repos},
                read,
            )
        quality = receipt.get("quality") or {}
        all_hints = tuple(hint for _, hint in hints)
        return ModelEnolaGraphResult(
            correlation_id=request.correlation_id,
            status="completed",
            repo=repo.name,
            sha=sha,
            base_sha=base_sha,
            tool_version=settings.release.version,
            extractor_version=settings.release.extractor_version,
            binary_sha256=settings.release.binary_sha256,
            snapshot_id=str(receipt.get("snapshot_id") or ""),
            coverage=ModelEnolaCoverage(
                facts=graph.fact_count,
                symbols=len(graph.symbols),
                contracts_with_handlers=len({r.contract for r in graph.handler_refs}),
                handler_references=len(graph.handler_refs),
                handler_references_resolved=sum(
                    ref.target is not None for ref in graph.handler_refs
                ),
                dispatch_tables=graph.dispatch_tables,
                files_seen=int(quality.get("files_seen") or 0),
                files_parsed=int(quality.get("files_parsed") or 0),
            ),
            totals=totals,
            unknown_totals=unknown_totals,
            findings=findings,
            unknowns=unknowns,
            call_hints=all_hints[: limits.max_call_hints],
            call_hint_total=len(all_hints),
            part_reading=parts,
        )
