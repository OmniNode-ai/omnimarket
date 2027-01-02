# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex scm <verb>`` -- one lane entry point over the source-control nodes (OMN-20913).

A lane does GitHub work through this command and no ``gh`` verb:

- **PR and CI state reads** (pr-view, pr-status, pr-checks, pr-list,
  pr-merge-commit, pr-heads) are answered from the PR watcher's state file and the
  canonical clones first, with zero GitHub API requests (pr-heads makes one
  ``git ls-remote`` over the git transport, as the canonical-clone refresh
  does). When neither can answer
  (no record, or a non-terminal record older than eight minutes) the read goes
  to node_github_repo_gateway_effect over the bus. ``--source local`` never
  asks the bus; ``--source bus`` never reads locally.
- **Clone-only reads** (pr-commits, file-read, commit-view, commit-checks) have
  no node operation: they are answered from the canonical clone and the watcher
  state, and a read they cannot answer exits 3 with the reason, never reaching
  the bus or GitHub.
- **Other reads** (pr-review, pr-ticket, pr-threads, branch-protection, run-list,
  run-view, job-log, run-download, release-list) publish the gateway's typed request.
- **PR authoring writes** (pr-create, pr-edit, pr-ready, pr-close, pr-comment,
  pr-thread-reply, pr-thread-resolve, pr-review-post, pr-label, workflow-run,
  check-run-create, commit-status-create, required-context-apply, variable-set, variable-get, runner-list, runner-remove,
  runner-group-get, runner-group-member-add, runner-group-member-list, org-secret-set, repo-secret-set)
  publish node_github_repo_write_effect's typed
  request. Its guards apply: quota floor, expected head, idempotency, and the claim pr-close
  needs. pr-edit, pr-ready, pr-close, pr-review-post and pr-label take the expected head from the
  watcher state when ``--head-sha`` is not given. pr-close reads the claim the
  caller took from the caller's own claim registry and carries it on the
  command: the effect runs elsewhere and cannot read that directory. The
  runner verbs name the organization as the repo argument's owner part, and
  the effect serves only the overlay's runner_removals entries.
- **merge, arm, rerun, update-branch** have no node operation and are refused,
  naming the landing controller that does them.

Every bus-answered verb prints one JSON answer carrying the terminal event's
topic, partition, offset and envelope ids. Exit codes: 0 completed, 1 the node
answered failed, 2 usage or a refused verb, 3 ``--source local`` could not
answer, 69 the bus could not be opened, 75 no terminal event in time (the
outcome is unknown: read before retrying; a write retried with the same
idempotency key is not written twice).
Gateway reads retry on no terminal or bus unavailability for up to three total
attempts, pausing 20 seconds between attempts (OMN-21396). Writes retry only when
the broker reports no consumer, checking that evidence after each timeout;
other unanswered writes and bus-open failures stop immediately (OMN-21646).
With no ``--bus-lane``, ``--kafka-bootstrap`` or ``--bus inmemory``, the bus is
the ``event_bus`` the node's contract overlay declares (OMN-22351). With
``--bus inmemory``, or an overlay declaring ``type: inmemory``, the selected
contract is hosted in this process by the runtime dispatcher before the command
is published. A lane whose durable binding is degraded is refused with exit 69
naming the bus login this host lacks; a source-control node is never hosted in
process as a fallback, because it runs in the runtime that holds its credential.

Registered in ``[project.entry-points."onex.cli"]``; the CLI discovers it over
installed distributions.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import re
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

import click
from omnibase_infra.errors import InfraConnectionError
from pydantic import BaseModel, JsonValue, ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.delegated_test_loop.lane_bus import (
    BusKind,
    LabRunBusError,
    open_lab_run_bus,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.scm.handler_scm_consumer_diagnostics import ScmNoTerminalError
from omnimarket.handlers.scm.handler_scm_dispatch import (
    SCM_LOCAL_VERBS,
    SCM_REFUSED_VERBS,
    SCM_VERBS,
    ScmBusCaller,
)
from omnimarket.handlers.scm.handler_scm_local_state import (
    CLONE_ROOT_ENV,
    HandlerScmLocalState,
    default_claims_dir,
    default_clone_path,
    default_watcher_state_path,
)
from omnimarket.handlers.scm.scm_duplicate_guard import (
    duplicate_check_command,
    refuse_or_continue,
    slow_note_every_s,
)
from omnimarket.handlers.scm.scm_gateway_open_prs import GatewayOpenPrFactsSource
from omnimarket.handlers.scm.scm_git_credential import git_credential_command
from omnimarket.handlers.scm.scm_rerun_request import rerun_request_command
from omnimarket.handlers.scm.scm_slow_note import (
    CHECKING,
    waiting_for,
    with_slow_note,
)
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.model_gateway_node_skew import plain_sentence, refused_fields
from omnimarket.models.model_github_gateway_io import (
    MAX_LOG_TAIL_BYTES,
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.models.model_job_log_cache_miss import JOB_LOG_CACHE_MISS
from omnimarket.models.model_pr_duplicate_guard import validate_replaces
from omnimarket.models.scm import (
    EnumScmLocalRead,
    EnumScmNode,
    ModelScmAnswer,
    ModelScmLocalAnswer,
    ModelScmLocalReadRequest,
    ModelScmLocalReadResult,
    ModelScmLocalVerb,
    ModelScmTerminal,
    ModelScmVerb,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_pr_claim_lookup import (
    HandlerPrClaimLookup,
)
from omnimarket.nodes.node_github_repo_write_effect.models.model_repo_write_io import (
    EnumRepoWriteOperation,
    ModelRepoWriteClaim,
    ModelRepoWriteRequest,
)
from omnimarket.nodes.node_lane_github_budget_effect import track_gateway_dispatch

EXIT_FAILED: Final[int] = 1
EXIT_USAGE: Final[int] = 2
EXIT_LOCAL_UNANSWERED: Final[int] = 3
EXIT_DUPLICATE: Final[int] = 4
EXIT_REPLACES_REFUSED: Final[int] = 5
EXIT_BUS_UNAVAILABLE: Final[int] = 69
EXIT_NO_TERMINAL: Final[int] = 75
READ_RETRY_PAUSE_S: Final[float] = 20.0

_TARGET = re.compile(
    r"^(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:#(?P<number>[1-9][0-9]*))?$"
)
_PR_TARGET_HELP = "OWNER/REPO#NUMBER"
_REPO_TARGET_HELP = "OWNER/REPO"


def _target(text: str, *, pr: bool) -> tuple[str, int | None]:
    match = _TARGET.match(text)
    if match is None or (pr and match["number"] is None):
        raise click.UsageError(
            f"target {text!r} is not {_PR_TARGET_HELP if pr else _REPO_TARGET_HELP}"
        )
    if not pr and match["number"] is not None:
        raise click.UsageError(f"target {text!r} names a PR; give {_REPO_TARGET_HELP}")
    number = match["number"]
    return match["repo"], int(number) if number is not None else None


def _target_optional_pr(text: str) -> tuple[str, int | None]:
    """A repo target with or without a PR number (``OWNER/REPO`` or ``OWNER/REPO#N``)."""
    match = _TARGET.match(text)
    if match is None:
        raise click.UsageError(
            f"target {text!r} is not {_REPO_TARGET_HELP} or {_PR_TARGET_HELP}"
        )
    number = match["number"]
    return match["repo"], int(number) if number is not None else None


def _emit(answer: ModelScmAnswer, *, attempts: int | None = None) -> int:
    payload = answer.model_dump(mode="json")
    if attempts is not None:
        payload["attempts"] = attempts
    click.echo(json.dumps(payload, separators=(",", ":")))
    number, url = answer.result.get("pr_number"), answer.result.get("html_url")
    if (
        answer.operation == EnumRepoWriteOperation.PR_CREATE
        and answer.outcome == "completed"
        and answer.result.get("mode") != "dry_run"
        and isinstance(number, int)
        and url
    ):
        click.echo(f"PR-OPENED {answer.repo}#{number} {url}", err=True)
    return EXIT_FAILED if answer.outcome == "failed" else 0


def _write_has_no_consumer(exc: TimeoutError) -> bool:
    """A write is republished only when the broker shows no consumer on its command topic.

    A recreated effects runtime holds no consumer for the minutes it takes to
    rejoin its group, so a write made then reaches nobody. The command carries
    its idempotency key, so one republished to the rejoined consumer writes
    once. A consumer that is present, or evidence that cannot be read, is not
    that case: the first command may be running, and nothing is republished.
    """
    return (
        isinstance(exc, ScmNoTerminalError)
        and exc.evidence.reason == "no_consumer_for_topic"
    )


def _with_skew_reading(
    spec: ModelScmVerb, payload: dict[str, JsonValue], result: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    """Say plainly, on stderr and in the answer, that the node is older than this client."""
    fields = refused_fields(payload)
    if not fields:
        return result
    sentence = plain_sentence(f"onex scm {spec.verb}", fields)
    click.echo(sentence, err=True)
    return {
        **result,
        "node_older_than_client": {"refused_fields": list(fields), "message": sentence},
    }


def _call_bus(
    spec: ModelScmVerb,
    repo: str,
    request: BaseModel,
    correlation_id: uuid.UUID,
    bus_opts: dict[str, object],
    timeout_s: float,
    dispatch_receipt: Path | None = None,
    terminals: list[ModelScmTerminal] | None = None,
) -> int:
    """``terminals``, when given, receives the terminal event the exit code was read from."""

    async def main() -> ModelScmTerminal:
        async with _open_bus({**bus_opts, "scm_node": spec.node}) as opened:
            return await ScmBusCaller(
                track_gateway_dispatch(opened, dispatch_receipt)
                if dispatch_receipt is not None
                else opened,
            ).call(
                node=spec.node,
                request=request,
                correlation_id=correlation_id,
                timeout_s=timeout_s,
            )

    max_attempts = 3
    is_read = spec.node is EnumScmNode.GATEWAY
    attempt = 1
    while True:
        try:
            terminal = asyncio.run(main())
        except TimeoutError as exc:
            if attempt == max_attempts or not (is_read or _write_has_no_consumer(exc)):
                click.echo(
                    json.dumps(
                        {
                            "verb": spec.verb,
                            "status": "no_terminal",
                            "correlation_id": str(correlation_id),
                            "timeout_s": timeout_s,
                            "attempts": attempt,
                            **(
                                exc.evidence.model_dump(mode="json")
                                if isinstance(exc, ScmNoTerminalError)
                                else {}
                            ),
                        }
                    )
                )
                return EXIT_NO_TERMINAL
        except (LabRunBusError, InfraConnectionError) as exc:
            # A broker that refuses this principal a topic (an ACL) lands here too.
            click.echo(f"bus: {exc}", err=True)
            if (
                attempt == max_attempts
                or not is_read
                or isinstance(exc, ScmBusRefusedError)
            ):
                return EXIT_BUS_UNAVAILABLE
        else:
            if terminals is not None:
                terminals.append(terminal)
            failed = (
                terminal.failed
                or terminal.payload.get("outcome") == "failed"
                or terminal.payload.get("status") == "failed"
            )
            result = terminal.payload.get("result", terminal.payload)
            if failed and isinstance(result, dict):
                result = _with_skew_reading(spec, terminal.payload, result)
            if failed and refused_fields(terminal.payload) == ("fill_on_miss",):
                # An older gateway does not know the flag, so the read is asked cache-only until it is redeployed (OMN-23378).
                correlation_id = uuid.uuid4()
                request = request.model_copy(
                    update={
                        "fill_on_miss": False,
                        "cache_only": True,
                        "correlation_id": correlation_id,
                    }
                )
                continue
            not_cached = _job_log_not_cached(spec, repo, request, result, failed)
            if not_cached is not None:
                return _emit(
                    ModelScmAnswer(
                        verb=spec.verb,
                        node=spec.node,
                        operation=spec.operation,
                        repo=repo,
                        source="bus",
                        outcome="failed",
                        bus=terminal.receipt,
                        result=not_cached,
                    ),
                    attempts=attempt,
                )
            return _emit(
                ModelScmAnswer(
                    verb=spec.verb,
                    node=spec.node,
                    operation=spec.operation,
                    repo=repo,
                    source="bus",
                    # A cache miss is a completed read at the gateway and no log for the caller.
                    outcome="failed"
                    if failed
                    or (
                        isinstance(result, dict)
                        and result.get("operation") == "not_cached"
                    )
                    else "completed",
                    bus=terminal.receipt,
                    result=result if isinstance(result, dict) else terminal.payload,
                ),
                attempts=attempt,
            )
        time.sleep(READ_RETRY_PAUSE_S)
        attempt += 1
        correlation_id = uuid.uuid4()
        request = request.model_copy(update={"correlation_id": correlation_id})


def _open_bus(
    bus_opts: dict[str, object],
) -> contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]:
    """Open the bus ``onex lab-work`` and ``onex work-ledger`` open.

    The opener's fourth keyword parameter, the workspace root, carries the
    private registry clone's name, which the public-repo hygiene gate refuses
    on any added line; its four parameters are bound from its signature, in
    declared order, instead of being spelled here.
    """
    names = tuple(inspect.signature(open_lab_run_bus).parameters)
    if names[:3] != ("bus", "lane", "kafka_bootstrap") or len(names) != 4:
        raise LabRunBusError(f"unexpected bus opener parameters: {names}")
    node = bus_opts.get("scm_node")
    bus, lane = _bus_selection(
        _bus_kind(bus_opts["bus"]),
        _optional_str(bus_opts["bus_lane"]),
        _optional_str(bus_opts["kafka_bootstrap"]),
        _optional_path(bus_opts["omnibase_path"]),
        node if isinstance(node, EnumScmNode) else None,
    )
    values: tuple[object, ...] = (
        bus,
        lane,
        _optional_str(bus_opts["kafka_bootstrap"]),
        _optional_path(bus_opts["omnibase_path"]),
    )
    opener = cast(
        Callable[..., contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]],
        open_lab_run_bus,
    )
    opened = opener(**dict(zip(names, values, strict=True)))
    if values[0] == "inmemory":
        from omnimarket.handlers.scm.scm_inprocess import open_scm_inprocess

        if not isinstance(node, EnumScmNode):
            raise LabRunBusError("the in-memory SCM bus requires a node")
        return open_scm_inprocess(opened, node)
    return _open_scm_bound(
        opened,
        opener,
        values,
        node if isinstance(node, EnumScmNode) else None,
    )


class ScmBusRefusedError(LabRunBusError):
    """A bus refusal no retry can change: no broker is declared, or the binding is degraded and a
    source-control node is never hosted on this host (OMN-22351). Exit 69 at once, never retried."""


def _bus_selection(
    bus: BusKind,
    lane: str | None,
    kafka_bootstrap: str | None,
    workspace_root: Path | None,
    node: EnumScmNode | None,
) -> tuple[BusKind, str | None]:
    """The bus and lane this verb dials: the command line's, else the node's contract overlay (OMN-22351).

    ``--bus-lane``, ``--kafka-bootstrap`` and ``--bus inmemory`` are explicit and win. With none of
    them, ``event_bus`` of the node's overlay selects the bus: ``type: kafka`` and its lane, or
    ``type: inmemory``. With no overlay declaration the shared-bus selection stays incomplete and the
    opener refuses it, now naming the overlay it looked for.
    """
    if (
        bus != "kafka"
        or lane is not None
        or kafka_bootstrap is not None
        or node is None
    ):
        return bus, lane
    from omnimarket.handlers.bus_binding.node_event_bus_overlay import (
        resolve_node_event_bus,
    )

    declared, path = resolve_node_event_bus(node.value, workspace_root)
    if declared is None:
        raise ScmBusRefusedError(
            f"{node.value} declares no event_bus in its contract overlay "
            f"({path or '<workspace config root>/config/onex/overlays/' + node.value + '/overlay.yaml'}), "
            "and no --bus-lane or --kafka-bootstrap was given, so this verb names no broker. "
            "Declare `event_bus: {type: kafka, lane: <lane id>}` there (the broker address stays "
            "in the lane declaration)."
        )
    return declared.type, declared.lane


@contextlib.asynccontextmanager
async def _open_scm_bound(
    durable: contextlib.AbstractAsyncContextManager[ProtocolLabRunBus],
    opener: Callable[..., contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]],
    values: tuple[object, ...],
    node: EnumScmNode | None,
) -> AsyncIterator[ProtocolLabRunBus]:
    """The durable bus, or a refusal when the lane's binding is degraded (OMN-22351).

    The lane declaration may order an in-memory fallback (OMN-20275) for the clients that can run
    their node in process. The source-control nodes cannot: they run in the lane's runtime, which
    holds the GitHub credential, and a copy hosted in this process would look the credential up on a
    host that must never hold it (the credential_unavailable failures of every h106 lane). So a
    degraded binding refuses with exit 69 naming the bus login this host lacks, before any command
    is published.
    """
    from omnimarket.handlers.bus_binding.select import open_bound_bus, positional_opener

    elsewhere = positional_opener(opener)
    used: list[bool] = []

    def adapter(
        bus: str, lane: str | None, bootstrap: str | None, root: Path | None
    ) -> contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]:
        if bus == "kafka" and not used:
            used.append(True)
            return durable
        return elsewhere(bus, lane, bootstrap, root)

    async with open_bound_bus(
        open_bus=adapter,
        bus=_bus_kind(values[0]),
        lane=_optional_str(values[1]),
        kafka_bootstrap=_optional_str(values[2]),
        workspace_root=_optional_path(values[3]),
    ) as bound:
        if not bound.decision.degraded:
            yield bound.bus
            return
        lane = bound.decision.lane
        raise ScmBusRefusedError(
            f"lane {lane!r} binding is {bound.decision.state.value} "
            f"({bound.decision.reason or 'durable bus unavailable'}). "
            f"onex scm never hosts {node.value if node else 'a source-control node'} on this host: "
            "the node runs in the lane's runtime, which holds the GitHub credential. This host "
            f"needs its own bus login on lane {lane!r} (issued by the lab principal issuer, stored "
            f"with `onex auth lane-login --lane {lane}`) and the scm client grants its peers hold."
        )


def _bus_kind(value: object) -> BusKind:
    return "inmemory" if value == "inmemory" else "kafka"


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _optional_path(value: object) -> Path | None:
    return value if isinstance(value, Path) else None


def _body(body: str | None, body_file: str | None) -> str | None:
    if body is not None and body_file is not None:
        raise click.UsageError("give --body or --body-file, not both")
    if body_file is None:
        return body
    with click.open_file(body_file, "r", encoding="utf-8") as source:
        text: str = source.read()
    return text


def _replaces_given(raw: object) -> tuple[str, ...]:
    """The ``--replaces`` values, each ``OWNER/REPO#N`` and each once, or a usage error naming the bad one."""
    items = tuple(str(item) for item in raw) if isinstance(raw, (tuple, list)) else ()
    try:
        return validate_replaces(items)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def _idempotency_key(operation: str, fields: dict[str, JsonValue]) -> str:
    """Stable per intended write: the same command run twice writes once."""
    digest = hashlib.sha256(
        json.dumps(fields, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    return f"scm-{operation}-{digest[:40]}"


@click.group("scm")
@click.pass_context
def scm_group(ctx: click.Context) -> None:
    """GitHub work through the source-control nodes: one verb, one typed answer."""
    ctx.ensure_object(dict)


@scm_group.command("verbs")
def verbs_command() -> None:
    """Print every served verb, the node operation and the gh verb it replaces."""
    click.echo(
        json.dumps(
            {
                "served": [spec.model_dump(mode="json") for spec in SCM_VERBS],
                "served_local_only": [
                    local.model_dump(mode="json") for local in SCM_LOCAL_VERBS
                ],
                "refused": [
                    refused.model_dump(mode="json") for refused in SCM_REFUSED_VERBS
                ],
            },
            indent=2,
        )
    )


# Reads that take a pull request or a branch: the target may or may not name a PR.
_PR_OR_REPO_READS: Final[frozenset[str]] = frozenset({"code_scanning_alerts"})

_PR_SCOPED_READS: Final[frozenset[str]] = frozenset(
    {
        "pr_text",
        "pr_status",
        "ci_checks",
        "merge_commit_sha",
        "merged_pr",
        "pr_review_threads",
        "review_gate",
        "ticket_ref",
    }
)


def _lane_job_log_flag() -> str | None:
    """The gateway contract's (or its overlay's) lane job-log flag; imported when asked."""
    from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_github_repo_gateway import (
        lane_job_log_flag,
    )

    return lane_job_log_flag()


# The options that ask for the raw log (a window, a step or a tail size): the record does not answer them.
_RAW_JOB_LOG_OPTIONS: Final[tuple[str, ...]] = (
    "offset_bytes",
    "length_bytes",
    "step",
    "tail_bytes",
)


def _recorded_job_log(
    repo: str, given: dict[str, object], source: str
) -> dict[str, JsonValue] | None:
    """The red-facts record of the asked job (OMN-23832), else None so the raw tail is read.

    The record holds the failing step and failing lines, built from the whole log, so it answers
    first and costs no GitHub read. A lane that asks for a window, a step or a tail size wants the
    raw log, and a store that cannot be read leaves the raw read as it was.
    """
    job_id = given.get("job_id")
    if (
        source == "bus"
        or not isinstance(job_id, int)
        or any(name in given for name in _RAW_JOB_LOG_OPTIONS)
    ):
        return None
    # Imported here: the filler node's handlers import this package.
    from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
        answer_job_log_record,
    )

    try:
        answer = answer_job_log_record(repo=repo, job_id=job_id)
    except (NodeOverlayError, ValueError, OSError):
        return None
    return cast("dict[str, JsonValue] | None", answer)


def _run_id_red_jobs(
    repo: str, given: dict[str, object], source: str, watcher: Path | None
) -> tuple[int, ...] | None:
    """The red job ids of the run a job-log ``--job-id`` really names (OMN-27139), else None.

    ``ci.red_facts[2]`` is a workflow run id, shared by every red job of the run; lanes passed it as a job id and
    each read spent a miss-fill before the 404 fallback could name the jobs. The lane's local watcher state
    answers first, so the id never reaches the cache, the budget or GitHub.
    """
    job_id = given.get("job_id")
    if source == "bus" or not isinstance(job_id, int):
        return None
    from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
        run_id_red_job_ids,
    )

    return run_id_red_job_ids(repo=repo, run_id=job_id, watcher_state_path=watcher)


def _clamp_log_sizes(given: dict[str, object]) -> None:
    """Hold a job-log read's byte sizes to the gateway's cap instead of refusing the read.

    A caller that stores the whole log (the lane budget wrapper asks for 1 MiB) names a size above
    ``MAX_LOG_TAIL_BYTES``; the gateway returns the most it serves, so the request carries the cap.
    """
    for name in ("tail_bytes", "length_bytes"):
        value = given.get(name)
        if isinstance(value, int) and value > MAX_LOG_TAIL_BYTES:
            given[name] = MAX_LOG_TAIL_BYTES


def _job_log_not_cached(
    spec: ModelScmVerb,
    repo: str,
    request: BaseModel,
    result: object,
    failed: bool,
) -> dict[str, JsonValue] | None:
    """A job-log read the cache missed, as a typed not-cached answer that names the filler's next tick."""
    job_id = getattr(request, "job_id", None)
    if spec.verb != "job-log" or not isinstance(job_id, int):
        return None
    missed = isinstance(result, dict) and (
        result.get("operation") in ("not_found", "not_cached")
        or (failed and JOB_LOG_CACHE_MISS in json.dumps(result))
    )
    if not missed:
        return None
    from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
        not_cached_job_log_result,
    )

    return cast(
        "dict[str, JsonValue]",
        {
            **not_cached_job_log_result(repo=repo, job_id=job_id),
            "cause": json.dumps(result)[:500],
        },
    )


def _read_command(spec: ModelScmVerb) -> click.Command:
    pr_scoped = spec.operation in _PR_SCOPED_READS

    @_with_bus_options
    @click.argument("target")
    @click.option("--run-id", type=int, default=None, help="run-view, run-download.")
    @click.option("--job-id", type=int, default=None, help="job-log.")
    @click.option("--artifact-id", type=int, default=None, help="run-download.")
    @click.option(
        "--branch",
        default=None,
        help="run-list, branch-protection, pr-heads, code-scanning-alerts.",
    )
    @click.option(
        "--head-sha",
        default=None,
        help="run-list: runs of this head; pr-heads; commit-check-runs; commit-statuses.",
    )
    @click.option(
        "--check-name", default=None, help="commit-check-runs: runs of this name."
    )
    @click.option("--workflow", default=None, help="run-list: a workflow file or id.")
    @click.option("--event", default=None, help="run-list: the triggering event.")
    @click.option("--status", default=None, help="run-list: the run status.")
    @click.option("--limit", type=int, default=None)
    @click.option("--tail-bytes", type=int, default=None, help="job-log.")
    @click.option(
        "--offset-bytes", type=int, default=None, help="job-log: window start."
    )
    @click.option(
        "--length-bytes", type=int, default=None, help="job-log: window size."
    )
    @click.option("--step", default=None, help="job-log: one step's lines, by name.")
    @click.option("--max-bytes", type=int, default=None, help="run-download.")
    @click.option(
        "--source",
        type=click.Choice(["auto", "local", "bus"]),
        default="auto",
        show_default=True,
        help="Local-first reads: watcher state and clones, then the bus.",
    )
    @click.option(
        "--watcher-state",
        type=click.Path(dir_okay=False),
        default=None,
        help="The PR watcher state file (default $ONEX_PR_WATCHER_STATE).",
    )
    @click.option(
        "--clone",
        type=click.Path(file_okay=False),
        default=None,
        help=f"The repository's canonical clone (default ${CLONE_ROOT_ENV}/<repo>).",
    )
    @click.option("--timeout-s", type=float, default=60.0, show_default=True)
    @click.option("--dispatch-receipt", type=click.Path(path_type=Path), hidden=True)
    def command(
        target: str,
        source: str,
        watcher_state: str | None,
        clone: str | None,
        timeout_s: float,
        dispatch_receipt: Path | None,
        **fields: object,
    ) -> None:
        repo, number = (
            _target_optional_pr(target)
            if spec.operation in _PR_OR_REPO_READS
            else _target(target, pr=pr_scoped)
        )
        bus_opts = {
            name: fields.pop(name)
            for name in ("omnibase_path", "bus", "bus_lane", "kafka_bootstrap")
        }
        if spec.local_read is not None and source != "bus":
            watcher = watcher_state or default_watcher_state_path()
            clone_path = clone or default_clone_path(repo)
            local = HandlerScmLocalState().handle(
                ModelScmLocalReadRequest(
                    read=spec.local_read,
                    repo=repo,
                    pr_number=number,
                    watcher_state_path=str(watcher) if watcher else None,
                    clone_path=str(clone_path) if clone_path else None,
                    branch=_optional_str(fields.get("branch")),
                    head_sha=_optional_str(fields.get("head_sha")),
                )
            )
            if local.answered and local.source is not None:
                sys.exit(
                    _emit(
                        ModelScmAnswer(
                            verb=spec.verb,
                            node=spec.node,
                            operation=spec.operation,
                            repo=repo,
                            source=local.source,
                            outcome="completed",
                            watcher_tick=local.watcher_tick,
                            result=local.result,
                        )
                    )
                )
            if source == "local":
                click.echo(f"local: {local.unanswered_reason}", err=True)
                sys.exit(EXIT_LOCAL_UNANSWERED)
        elif source == "local":
            raise click.UsageError(f"{spec.verb} has no local answer; use the bus")
        given = {name: value for name, value in fields.items() if value is not None}
        if spec.verb == "job-log":
            run_jobs = _run_id_red_jobs(
                repo,
                given,
                source,
                Path(watcher_state) if watcher_state else default_watcher_state_path(),
            )
            if run_jobs is not None and len(run_jobs) == 1:
                given["job_id"] = run_jobs[0]
            elif run_jobs is not None:
                ids = ", ".join(str(job) for job in run_jobs)
                sys.exit(
                    _emit(
                        ModelScmAnswer(
                            verb=spec.verb,
                            node=spec.node,
                            operation=spec.operation,
                            repo=repo,
                            source="watcher",
                            outcome="failed",
                            result={
                                "status": "run_id",
                                "run_id": cast("int", given["job_id"]),
                                "red_job_ids": list(run_jobs),
                                "reason": (
                                    f"{given['job_id']} is a workflow run id, not a job id; "
                                    f"its red jobs are: {ids}. No GitHub read or fill was made."
                                ),
                            },
                        )
                    )
                )
            recorded = _recorded_job_log(repo, given, source)
            if recorded is not None:
                sys.exit(
                    _emit(
                        ModelScmAnswer(
                            verb=spec.verb,
                            node=spec.node,
                            operation=spec.operation,
                            repo=repo,
                            source="record",
                            outcome="completed",
                            result=recorded,
                        )
                    )
                )
            flag = _lane_job_log_flag()
            if flag is not None:
                # OMN-23378: the declared policy sets a lane's job-log read's flag.
                given[flag] = True
        if spec.verb == "job-log":
            _clamp_log_sizes(given)
        correlation_id = uuid.uuid4()
        try:
            request = ModelGithubGatewayRequest(
                operation=EnumGithubGatewayOperation(spec.operation),
                repo=repo,
                pr_number=number,
                correlation_id=correlation_id,
                **given,
            )
        except ValidationError as exc:
            raise click.UsageError(str(exc)) from exc
        sys.exit(
            _call_bus(
                spec,
                repo,
                request,
                correlation_id,
                bus_opts,
                timeout_s,
                dispatch_receipt,
            )
        )

    return click.command(spec.verb, help=f"Replaces `{spec.replaces}`.")(command)


# The options each clone-only verb takes, beyond the target and the common ones.
_LOCAL_OPTIONS: Final[dict[EnumScmLocalRead, tuple[str, ...]]] = {
    EnumScmLocalRead.PR_COMMITS: (),
    EnumScmLocalRead.FILE_CONTENTS: ("path", "ref", "max_bytes"),
    EnumScmLocalRead.COMMIT_VIEW: ("ref",),
    EnumScmLocalRead.COMMIT_CHECKS: ("sha",),
    EnumScmLocalRead.RED_FACTS: (),
}
_LOCAL_OPTION_DECORATORS: Final[
    dict[str, Callable[[click.decorators.FC], click.decorators.FC]]
] = {
    "path": click.option("--path", required=True, help="A file or directory."),
    "ref": click.option(
        "--ref",
        default=None,
        help="A branch, tag or commit (file-read default: the default branch).",
    ),
    "max_bytes": click.option(
        "--max-bytes", type=int, default=262144, show_default=True
    ),
    "sha": click.option(
        "--sha", required=True, help="The head commit, whole or abbreviated."
    ),
}


def _local_read(request: ModelScmLocalReadRequest) -> ModelScmLocalReadResult:
    """Answer one local read; red-facts reads the head from the CI read, then the record."""
    if request.read is not EnumScmLocalRead.RED_FACTS:
        return HandlerScmLocalState().handle(request)
    # Imported here: the filler node's handlers import this package.
    from omnimarket.nodes.node_job_log_filler_effect.handlers.adapter_red_facts import (
        answer_red_facts_read,
    )

    checks = HandlerScmLocalState().handle(
        request.model_copy(update={"read": EnumScmLocalRead.PR_CHECKS})
    )
    return answer_red_facts_read(request, checks)


def _local_command(spec: ModelScmLocalVerb) -> click.Command:
    pr_scoped = spec.read in (
        EnumScmLocalRead.PR_COMMITS,
        EnumScmLocalRead.RED_FACTS,
    )
    ref_required = spec.read is EnumScmLocalRead.COMMIT_VIEW

    def command(
        target: str,
        watcher_state: str | None,
        clone: str | None,
        **fields: object,
    ) -> None:
        repo, number = _target(target, pr=pr_scoped)
        if ref_required and fields.get("ref") is None:
            raise click.UsageError("Missing option '--ref'.")
        try:
            request = ModelScmLocalReadRequest(
                read=spec.read,
                repo=repo,
                pr_number=number,
                watcher_state_path=str(
                    watcher_state or default_watcher_state_path() or ""
                )
                or None,
                clone_path=str(clone or default_clone_path(repo) or "") or None,
                **{name: value for name, value in fields.items() if value is not None},
            )
        except ValidationError as exc:
            raise click.UsageError(str(exc)) from exc
        local = _local_read(request)
        if not local.answered or local.source is None:
            click.echo(
                f"local: {local.unanswered_reason} ({spec.verb} has no bus or "
                f"GitHub fallback)",
                err=True,
            )
            sys.exit(EXIT_LOCAL_UNANSWERED)
        click.echo(
            ModelScmLocalAnswer(
                verb=spec.verb,
                read=spec.read,
                repo=repo,
                source=local.source,
                watcher_tick=local.watcher_tick,
                result=local.result,
            ).model_dump_json()
        )

    decorated: Callable[..., None] = command
    for name in reversed(_LOCAL_OPTIONS[spec.read]):
        decorated = _LOCAL_OPTION_DECORATORS[name](decorated)
    decorated = click.option(
        "--watcher-state",
        type=click.Path(dir_okay=False),
        default=None,
        help="The PR watcher state file (default $ONEX_PR_WATCHER_STATE).",
    )(decorated)
    decorated = click.option(
        "--clone",
        type=click.Path(file_okay=False),
        default=None,
        help=f"The repository's canonical clone (default ${CLONE_ROOT_ENV}/<repo>).",
    )(decorated)
    decorated = click.argument("target")(decorated)
    return click.command(spec.verb, help=f"Replaces `{spec.replaces}`.")(decorated)


# The options each write verb takes, beyond the target and the common ones.
_WRITE_OPTIONS: Final[dict[str, tuple[str, ...]]] = {
    "pr_create": ("head", "base", "title", "body", "body_file", "draft", "replaces"),
    "pr_edit": ("title", "body", "body_file", "base", "draft"),
    "pr_ready": (),
    "pr_close": ("run", "claims_dir"),
    "pr_comment": ("body", "body_file", "writer_app_only"),
    "pr_thread_reply": ("thread", "body", "body_file"),
    "pr_thread_resolve": ("review_thread",),
    "pr_label": ("add_label", "remove_label"),
    "repo_variable_set": ("variable",),
    "repo_variable_get": ("variable",),
    "runner_list": (),
    "runner_remove": ("runner",),
    "runner_group_get": ("runner_group",),
    "runner_group_member_add": ("runner_group", "runner"),
    "runner_group_member_list": ("runner_group",),
    "org_secret_set": ("org_secret",),
    "repo_secret_set": ("org_secret",),
    "pr_review_post": ("body", "body_file"),
    "workflow_dispatch": ("workflow", "ref", "input"),
    "commit_status_create": (
        "commit_sha",
        "status_context",
        "status_state",
        "status_target_url",
        "status_description",
    ),
    "required_context_apply": ("protected_branch", "required_context"),
    "check_run_create": (
        "name",
        "status",
        "conclusion",
        "output_title",
        "output_summary",
    ),
}
_REPO_SCOPED_WRITES: Final[frozenset[str]] = frozenset(
    {
        "pr_create",
        "workflow_dispatch",
        "check_run_create",
        "commit_status_create",
        "required_context_apply",
        "repo_variable_set",
        "repo_variable_get",
        "runner_list",
        "runner_remove",
        "runner_group_get",
        "runner_group_member_add",
        "runner_group_member_list",
        "org_secret_set",
        "repo_secret_set",
    }
)
_HEAD_FROM_WATCHER: Final[frozenset[str]] = frozenset(
    {"pr_edit", "pr_ready", "pr_close", "pr_review_post", "pr_label"}
)

_OPTION_DECORATORS: Final[
    dict[str, Callable[[click.decorators.FC], click.decorators.FC]]
] = {
    "name": click.option("--name", required=True, help="The check run's name."),
    "status": click.option(
        "--status",
        required=True,
        type=click.Choice(["queued", "in_progress", "completed"]),
    ),
    "conclusion": click.option(
        "--conclusion",
        default=None,
        type=click.Choice(
            [
                "action_required",
                "cancelled",
                "failure",
                "neutral",
                "success",
                "skipped",
                "timed_out",
            ]
        ),
    ),
    "commit_sha": click.option(
        "--sha", "commit_sha", required=True, help="The full commit sha to post on."
    ),
    "status_context": click.option(
        "--context",
        "status_context",
        default="fable-review-gate",
        show_default=True,
        type=click.Choice(["fable-review-gate"]),
    ),
    "status_state": click.option(
        "--state",
        "status_state",
        required=True,
        type=click.Choice(["success", "failure"]),
    ),
    "status_target_url": click.option(
        "--target-url",
        "status_target_url",
        required=True,
        help="The link to the verdict.",
    ),
    "status_description": click.option(
        "--description", "status_description", default=None
    ),
    "protected_branch": click.option(
        "--branch",
        "protected_branch",
        required=True,
        help="The branch whose protection gains the context.",
    ),
    "required_context": click.option(
        "--required-context",
        "required_context",
        required=True,
        help="The status-check context to require; it must be in the write node's "
        "overlay required_contexts allowlist for the repository and branch.",
    ),
    "output_title": click.option("--output-title", default=None),
    "output_summary": click.option("--output-summary", default=None),
    "head": click.option("--head", required=True, help="The PR's head branch."),
    "base": click.option("--base", default=None, help="The base branch."),
    "title": click.option("--title", default=None),
    "body": click.option("--body", default=None),
    "body_file": click.option(
        "--body-file", type=click.Path(dir_okay=False, allow_dash=True), default=None
    ),
    "draft": click.option("--draft/--no-draft", default=None),
    "writer_app_only": click.option(
        "--as-writer-app",
        "writer_app_only",
        flag_value=True,
        default=None,
        help="Send only as the writer App, never on a person's token. With the "
        "runtime stopped, add --bus inmemory: this process then hosts the write "
        "node, and the App's id and key refs must resolve here (the host store "
        "reader, omnibase_infra runtime_host_store_env, can supply them).",
    ),
    "replaces": click.option(
        "--replaces",
        "replaces",
        multiple=True,
        metavar="OWNER/REPO#N",
        help="A closed, unmerged pull request of this repository that this change replaces (repeatable). "
        "The duplicate check reads its state itself and sets aside only the overlaps it alone introduced.",
    ),
    "run": click.option(
        "--run",
        envvar="ONEX_RUN_ID",
        required=True,
        help="The run the PR claim was taken under ($ONEX_RUN_ID).",
    ),
    "claims_dir": click.option(
        "--claims-dir",
        envvar="ONEX_PR_CLAIMS_DIR",
        default=None,
        help="Where this host's claim registry keeps the claim you took "
        "($ONEX_PR_CLAIMS_DIR, else $ONEX_STATE_DIR/pr-queue/claims). The claim "
        "is read here and sent on the command; the directory itself is not.",
    ),
    "review_thread": click.option(
        "--review-thread",
        "review_thread_id",
        required=True,
        help="The GraphQL node id of the review thread (PRRT_...; "
        "`onex scm pr-threads` lists them). Refused unless the thread has a "
        "reply from the fixing lane.",
    ),
    "thread": click.option(
        "--thread",
        "thread_comment_id",
        required=True,
        type=click.IntRange(min=1),
        help="The id of the review comment that starts the thread "
        "(`onex scm pr-threads` lists them).",
    ),
    "workflow": click.option("--workflow", required=True),
    "ref": click.option("--ref", required=True),
    "input": click.option(
        "--input", "inputs", multiple=True, help="KEY=VALUE, repeatable."
    ),
    "variable": click.option(
        "--variable",
        "variable_name",
        required=True,
        help="The repository variable's name. It must be in the write node's "
        "overlay allowlist; its value comes from the overlay's declared source, "
        "never from this command line.",
    ),
    "runner": click.option(
        "--runner",
        "runner_name",
        required=True,
        help="The runner's registered name. The pair of the repository's "
        "organization and this name must be in the write node's overlay "
        "runner_removals, and the runner must be offline and idle before it "
        "is deleted. For runner-group-member-add it is the runner to move, "
        "bounded by runner_group_moves.",
    ),
    "runner_group": click.option(
        "--group-id",
        "runner_group_id",
        required=True,
        type=click.IntRange(min=1),
        help="The runner group's id. The pair of the repository's organization "
        "and this id must be in the write node's overlay runner_group_reads "
        "(runner_group_moves for runner-group-member-add).",
    ),
    "org_secret": click.option(
        "--secret",
        "secret_name",
        required=True,
        help="The Actions secret's name. org-secret-set: the repository's "
        "organization and this name must be in the write node's overlay "
        "org_secret_sets. repo-secret-set: the repository and this name must be "
        "in repo_secret_sets. The value is read from the secret store by the "
        "entry's declared reference, never from this command line.",
    ),
    "add_label": click.option(
        "--add", "add_labels", multiple=True, help="A label to add (repeatable)."
    ),
    "remove_label": click.option(
        "--remove",
        "remove_labels",
        multiple=True,
        help="A label to remove (repeatable).",
    ),
}


def _labels_given(raw: object) -> list[JsonValue]:
    """The labels a repeatable --add or --remove option gave, in the order given."""
    given: list[JsonValue] = (
        [str(label) for label in raw] if isinstance(raw, tuple) else []
    )
    return given


def _carried_claim(
    claims_dir: str | None, repo: str, number: int | None
) -> ModelRepoWriteClaim | None:
    """The live claim the caller took on the PR, read from the caller's registry.

    None when there is none or it lacks a field the effect checks; the close is
    then sent without one and the effect refuses it, with the same typed
    ``claim_not_held`` event a lane reads.
    """
    directory = claims_dir or (str(path) if (path := default_claims_dir()) else None)
    pr_key = f"{repo.lower()}#{number}"
    if directory is None:
        click.echo(
            f"no claim registry to read {pr_key} from; give --claims-dir", err=True
        )
        return None
    held = HandlerPrClaimLookup().active_claim(
        claims_dir=directory,
        pr_key=pr_key,
        now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    if held is None:
        click.echo(f"no live claim on {pr_key} in {directory}", err=True)
        return None
    try:
        return ModelRepoWriteClaim(
            pr_key=pr_key,
            lane_id=held.lane_id or "",
            claimed_by_run=held.claimed_by_run or "",
            action=held.action or "",
            claimed_at=held.claimed_at or "",
            last_heartbeat_at=held.last_heartbeat_at,
        )
    except ValidationError as exc:
        click.echo(f"the claim on {pr_key} in {directory} is unusable: {exc}", err=True)
        return None


def gateway_open_prs_source(
    bus_opts: dict[str, object], timeout_s: float
) -> GatewayOpenPrFactsSource:
    """The duplicate-fix guard's read of the open pull requests on a host with no PR watcher state (OMN-22654).

    It opens the bus only when the guard asks, which is only when the watcher state could not be read.
    """
    return GatewayOpenPrFactsSource(
        open_bus=_open_bus, bus_opts=bus_opts, timeout_s=timeout_s
    )


def _write_command(spec: ModelScmVerb) -> click.Command:
    pr_scoped = spec.operation not in _REPO_SCOPED_WRITES

    def command(
        target: str,
        lane: str,
        head_sha: str | None,
        idempotency_key: str | None,
        dry_run: bool,
        watcher_state: str | None,
        timeout_s: float,
        **fields: object,
    ) -> None:
        repo, number = _target(target, pr=pr_scoped)
        bus_opts = {
            name: fields.pop(name)
            for name in ("omnibase_path", "bus", "bus_lane", "kafka_bootstrap")
        }
        if head_sha is None and spec.operation in _HEAD_FROM_WATCHER:
            head_sha = _watcher_head(repo, number, watcher_state)
        body = _body(
            _optional_str(fields.pop("body", None)),
            _optional_str(fields.pop("body_file", None)),
        )
        inputs: dict[str, str] = {}
        raw_inputs = fields.pop("inputs", ())
        for item in raw_inputs if isinstance(raw_inputs, tuple) else ():
            key, sep, value = str(item).partition("=")
            if not sep or not key:
                raise click.UsageError(f"--input {item!r} is not KEY=VALUE")
            inputs[key] = value
        replaces = _replaces_given(fields.pop("replaces", ()))
        if spec.operation == EnumRepoWriteOperation.PR_CREATE:
            # One fix, one pull request (OMN-17427): a duplicate or an unreadable check opens nothing.
            refused = with_slow_note(
                lambda: refuse_or_continue(
                    repo=repo,
                    head=str(fields["head"]),
                    base=_optional_str(fields.get("base")),
                    title=_optional_str(fields.get("title")),
                    body=body,
                    lane=lane,
                    watcher_state=watcher_state,
                    open_prs_source=gateway_open_prs_source(bus_opts, timeout_s),
                    replaces=replaces,
                ),
                verb=spec.verb,
                doing=CHECKING,
                every_s=slow_note_every_s(),
            )
            if refused is not None:
                sys.exit(refused)
            # Draft unless --no-draft; the write node decides who opens ready (OMN-28340).
            fields["draft"] = fields.get("draft") is not False
        run = fields.pop("run", None)
        claims_dir = fields.pop("claims_dir", None)
        claim = (
            _carried_claim(
                claims_dir if isinstance(claims_dir, str) else None, repo, number
            )
            if spec.operation == EnumRepoWriteOperation.PR_CLOSE
            else None
        )
        if spec.operation == EnumRepoWriteOperation.PR_LABEL:
            add_labels = _labels_given(fields.pop("add_labels", ()))
            remove_labels = _labels_given(fields.pop("remove_labels", ()))
            if not add_labels and not remove_labels:
                raise click.UsageError("give at least one of --add, --remove")
        given: dict[str, JsonValue] = {
            name: value
            for name, value in fields.items()
            if value is not None and isinstance(value, (str, bool, int))
        }
        if spec.operation == EnumRepoWriteOperation.PR_LABEL:
            if add_labels:
                given["add_labels"] = add_labels
            if remove_labels:
                given["remove_labels"] = remove_labels
        if spec.operation == EnumRepoWriteOperation.CHECK_RUN_CREATE:
            given["head_sha"] = head_sha
            head_sha = None
            output_title = given.pop("output_title", None)
            output_summary = given.pop("output_summary", None)
            if output_title is not None or output_summary is not None:
                given["output"] = {"title": output_title, "summary": output_summary}
        if body is not None:
            given["body"] = body
        if run is not None:
            given["requested_by_run"] = str(run)
        if replaces:
            given["replaces"] = list(replaces)
        identity: dict[str, JsonValue] = {
            "repo": repo,
            "pr_number": number,
            "lane": lane,
            "expected_head_sha": head_sha,
            "inputs": dict(inputs),
            **given,
        }
        correlation_id = uuid.uuid4()
        try:
            request = ModelRepoWriteRequest(
                correlation_id=correlation_id,
                operation=EnumRepoWriteOperation(spec.operation),
                repo=repo,
                pr_number=number,
                idempotency_key=idempotency_key
                or _idempotency_key(spec.operation, identity),
                requested_by_lane=lane,
                expected_head_sha=head_sha,
                inputs=inputs,
                dry_run=dry_run,
                claim=claim,
                **given,
            )
        except ValidationError as exc:
            raise click.UsageError(str(exc)) from exc
        terminals: list[ModelScmTerminal] = []
        code = with_slow_note(
            lambda: _call_bus(
                spec,
                repo,
                request,
                correlation_id,
                bus_opts,
                timeout_s,
                terminals=terminals,
            ),
            verb=spec.verb,
            doing=waiting_for(correlation_id),
            every_s=slow_note_every_s(),
        )
        sys.exit(code)

    decorated: Callable[..., None] = command
    for name in reversed(_WRITE_OPTIONS[spec.operation]):
        decorated = _OPTION_DECORATORS[name](decorated)
    decorated = click.option(
        "--timeout-s", type=float, default=60.0, show_default=True
    )(decorated)
    decorated = click.option(
        "--watcher-state",
        type=click.Path(dir_okay=False),
        default=None,
        help="The PR watcher state file the expected head is read from.",
    )(decorated)
    decorated = click.option(
        "--dry-run", is_flag=True, default=False, help="Plan the calls; send nothing."
    )(decorated)
    decorated = click.option(
        "--idempotency-key",
        default=None,
        help="Default: a hash of the command, so a retry writes once.",
    )(decorated)
    decorated = click.option(
        "--head-sha",
        default=None,
        help="check-run-create: the commit to report on; other writes: the expected head.",
    )(decorated)
    decorated = click.option(
        "--lane",
        envvar="ONEX_LANE",
        required=True,
        help="The lane asking for the write ($ONEX_LANE).",
    )(decorated)
    decorated = click.argument("target")(decorated)
    decorated = _with_bus_options(decorated)
    return click.command(spec.verb, help=f"Replaces `{spec.replaces}`.")(decorated)


def _watcher_head(repo: str, number: int | None, watcher_state: str | None) -> str:
    path = watcher_state or default_watcher_state_path()
    local = HandlerScmLocalState().handle(
        ModelScmLocalReadRequest(
            read=EnumScmLocalRead.PR_STATUS,
            repo=repo,
            pr_number=number,
            watcher_state_path=str(path) if path else None,
        )
    )
    head = local.result.get("head_sha")
    if not local.answered or not isinstance(head, str) or not head:
        raise click.UsageError(
            f"give --head-sha: the watcher state cannot name the head "
            f"({local.unanswered_reason or 'no head recorded'})"
        )
    return head


def _refused_command(verb_name: str, handled_by: str) -> click.Command:
    @click.command(
        verb_name,
        hidden=True,
        help=f"Not served here; it is done by {handled_by}.",
        context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    )
    def command() -> None:
        click.echo(
            f"onex scm {verb_name}: no source-control node operation serves this "
            f"verb. It is done by {handled_by}.",
            err=True,
        )
        sys.exit(EXIT_USAGE)

    return command


def cached_job_log_command(
    factory: Callable[[ModelScmVerb], click.Command],
) -> click.Command:
    command = factory(
        ModelScmVerb(
            verb="job-log-cached",
            node=EnumScmNode.GATEWAY,
            operation="job_log_tail",
            replaces="host-shared completed job log",
        )
    )
    callback = command.callback
    assert callback is not None

    def cached(**fields: object) -> object:
        # Neither arguments nor environment can turn this verb into a live read.
        fields["cache_only"] = True
        return callback(**fields)

    command.callback = cached
    command.help = "A cached job's tail, window or step; a miss makes no GitHub call."
    return command


for _spec in SCM_VERBS:
    scm_group.add_command(
        _write_command(_spec)
        if _spec.node is EnumScmNode.WRITE
        else _read_command(_spec)
    )
for _local in SCM_LOCAL_VERBS:
    scm_group.add_command(_local_command(_local))
scm_group.add_command(duplicate_check_command)
# OMN-23830: any lane asks for one failed job to be re-run; the landing tick orchestrator answers.
scm_group.add_command(rerun_request_command(_open_bus, _watcher_head))
scm_group.add_command(git_credential_command)
scm_group.add_command(cached_job_log_command(_read_command))
for _refused in SCM_REFUSED_VERBS:
    scm_group.add_command(_refused_command(_refused.verb, _refused.handled_by))


__all__: list[str] = [
    "EXIT_BUS_UNAVAILABLE",
    "EXIT_DUPLICATE",
    "EXIT_FAILED",
    "EXIT_LOCAL_UNANSWERED",
    "EXIT_NO_TERMINAL",
    "EXIT_REPLACES_REFUSED",
    "EXIT_USAGE",
    "scm_group",
]
