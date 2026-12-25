# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex stack`: the self-hosted stack that `/docker` runs (OMN-26689, OMN-26620 amendment 24).

Every verb acts on the compose file shipped with this package, through the same
compose helpers the setup local-stack owner uses; nothing is typed by the user.
The /docker keys run these same commands, so the onex CLI and the onex TUI do
one thing each way (AC161). A failure is one plain onex sentence; docker's own
text goes only to ~/.onex/logs/stack.log (AC164).
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import click
from omnibase_infra.nodes.node_setup_local_provision_effect.handlers.handler_local_provision import (
    compose_base_command,
    run_compose,
)
from rich.cells import cell_len

from omnimarket.handlers import cli_failure
from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

COMPOSE_FILE = Path(__file__).parent / "stack" / "compose.yaml"
#: compose.yaml's own project name: its containers are the stack, not "other" ones.
STACK_PROJECT = "onex-self-hosted"
#: How many other containers the quit question names before it counts the rest.
_NAMES_SHOWN = 5

#: The services by the names `onex stack logs` takes (amendment 24, AC162).
SERVICES = {"database": "postgres", "events": "redpanda"}
#: The most `onex stack start` waits for Docker after starting it: a ceiling for a
#: Docker that never answers, not the time a start is expected to take (AC159,
#: OMN-27473 AC2). The wait ends when the daemon answers; it says it is waiting
#: every _PROGRESS_S.
DOCKER_WAIT_S = 600
_PROGRESS_S = 10
#: The word a person types to remove the stack's data (AC163).
RESET_WORD = "reset"
_POLL_S = 2

#: One line of docker compose's start output about a container.
_CONTAINER_LINE = re.compile(r"^\s*Container\s+(\S+)\s+(\S+)\s*$")
_PROJECT_PREFIX = re.compile(r"^onex(?:[-_]self[-_]hosted)?[-_]")
_REPLICA_SUFFIX = re.compile(r"[-_]\d+$")


def _service_name(container: str) -> str:
    """A container's plain name: the design's name for a service it knows, else
    its own name cleaned of the project prefix and replica number."""
    base = _PROJECT_PREFIX.sub("", _REPLICA_SUFFIX.sub("", container))
    for key, plain in tui_design().docker.names.items():
        if base == key or base.endswith(f"-{key}"):
            return plain
    words = base.replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else container


def _state_word(word: str) -> str:
    lowered = word.lower()
    return tui_design().words.get(f"docker_state_{lowered}", lowered)


#: Why a start failed, by what docker said, and the words that say it plainly.
_PORT_TAKEN = re.compile(r"port is already allocated|address already in use", re.I)
_PORT_NUMBER = re.compile(
    r"(?:\d{1,3}(?:\.\d{1,3}){3}|\[?::\]?|localhost)?:(\d{2,5})\b"
)
_CREDENTIAL_HELPER = re.compile(
    r"error getting credentials|docker-credential-[\w.-]+[^\n]*executable file not found",
    re.I,
)
_CAUSES = (
    (re.compile(r"no space left on device", re.I), "docker_cause_disk"),
    (re.compile(r"toomanyrequests|pull rate limit", re.I), "docker_cause_limit"),
    (
        re.compile(
            r"manifest unknown|pull access denied|repository does not exist", re.I
        ),
        "docker_cause_image",
    ),
    (
        re.compile(
            r"TLS handshake timeout|i/o timeout|no such host|"
            r"temporary failure in name resolution|network is unreachable",
            re.I,
        ),
        "docker_cause_network",
    ),
    (re.compile(r"is already in use by container", re.I), "docker_cause_conflict"),
)


def start_cause(log: str, *, page: bool = True) -> str | None:
    """Why a start failed, as one plain onex sentence with its fix, when docker
    said a cause onex knows; None otherwise. Docker's own text is never kept."""
    for line in log.splitlines():
        taken = _PORT_TAKEN.search(line)
        if taken:
            port = _PORT_NUMBER.search(line[: taken.start()])
            if port:
                return (
                    tui_design().words["docker_cause_port"].format(port=port.group(1))
                )
            return tui_design().words["docker_cause_port_any"]
    if _CREDENTIAL_HELPER.search(log):
        return _words("docker_cause_helper" if page else "stack_cause_helper")
    for pattern, key in _CAUSES:
        if pattern.search(log):
            return tui_design().words[key]
    return None


def plain_start_lines(log: str, fallback: str = "") -> list[str]:
    """The last start in onex's words. A failure with a known cause is that one
    sentence and its fix; otherwise one plain line per service ("Database
    running", "Database  did not start"), the state columns aligned. Docker's
    other lines are never shown: with no service line, ``fallback`` (onex's
    own sentence for the start) is; with no fallback, the log is taken to be
    onex's own words."""
    cause = start_cause(log)
    if cause:
        return [cause]
    states: dict[str, str] = {}
    for line in log.splitlines():
        found = _CONTAINER_LINE.match(line)
        if found:
            states[_service_name(found.group(1))] = _state_word(found.group(2))
    if not states:
        if fallback:
            return [fallback]
        return [line.strip() for line in log.splitlines() if line.strip()]
    width = max(cell_len(name) for name in states)
    return [
        f"{name}{' ' * (width - cell_len(name))}  {state}"
        for name, state in states.items()
    ]


#: Docker's own lines kept on the "Last start log" screen (OMN-26620, A23).
LOG_SCREEN_LINES = 200


def log_screen_parts(log: str, note: str = "") -> tuple[list[str], list[str], int]:
    """The "Last start log" screen in two parts: onex's own summary of the
    last start (``plain_start_lines``), then docker's own lines, the last
    ``LOG_SCREEN_LINES`` of them, and how many it printed in all. When the log
    is onex's own sentence (docker printed nothing), there are no docker lines.
    """
    summary = plain_start_lines(log, note)
    if note and log.strip() == note.strip():
        return summary, [], 0
    raw = [line.rstrip() for line in log.splitlines() if line.strip()]
    return summary, raw[-LOG_SCREEN_LINES:], len(raw)


_STARTING = {"created", "restarting", "starting"}
_EXITED = {"exited", "dead", "removing"}
#: The tui_design.yaml word onex stack status says for each problem.
_PROBLEM_WORDS = {
    "unavailable": "stack_status_unavailable",
    "permission": "stack_status_permission",
    "unreadable": "stack_status_unreadable",
}


def _state(row: dict[str, object]) -> str:
    """One word per service: running, starting, exited, or compose's own word."""
    state = str(row.get("State", "")).lower()
    health = str(row.get("Health", "")).lower()
    if state == "running" and health in {"starting", "unhealthy"}:
        return health
    if state in _STARTING:
        return "starting"
    if state in _EXITED:
        return "exited"
    return state or "unknown"


def _rows(text: str) -> list[dict[str, object]]:
    """`docker compose ps --format json` prints one object per line, or one array."""
    try:
        document = json.loads(text)
        found = document if isinstance(document, list) else [document]
    except json.JSONDecodeError:
        found = []
        for line in text.splitlines():
            try:
                found.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return [row for row in found if isinstance(row, dict)]


def _created_at(row: dict[str, object]) -> datetime | None:
    """The container creation time from a compose ps row, or None when it gives none."""
    stamp = row.get("Created")
    if isinstance(stamp, int) and not isinstance(stamp, bool) and stamp > 0:
        return datetime.fromtimestamp(stamp, UTC)
    text = row.get("CreatedAt")
    if isinstance(text, str):
        try:
            return datetime.strptime(text[:25], "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            return None
    return None


def engine_problem(code: int, error: str) -> str | None:
    """Distinguish an unreachable engine from denied access and project errors."""
    message = error.lower()
    if "permission denied" in message or "access is denied" in message:
        return "permission"
    if code == 127 or any(
        phrase in message
        for phrase in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "daemon is not running",
            "docker: command not found",
            "docker not found",
        )
    ):
        return "unavailable"
    if "dial tcp" in message and "connection refused" in message:
        return "unavailable"
    if any(
        endpoint in message
        for endpoint in ("docker.sock", "dockerdesktop", "docker_engine")
    ) and any(
        failure in message
        for failure in ("connection refused", "no such file", "cannot find the file")
    ):
        return "unavailable"
    return None


async def start_stack() -> tuple[int, str, str]:
    """Start the same compose project as status and stop. Return code, stderr and stdout."""
    return await run_compose([*compose_base_command(COMPOSE_FILE, None), "up", "-d"])


@click.group("stack", help="The self-hosted stack that /docker starts.")
@click.pass_context
def stack_group(ctx: click.Context) -> None:
    """Read or stop the self-hosted stack."""
    ctx.ensure_object(dict)


async def _compose_ps() -> tuple[int, str, str]:
    return await run_compose(
        [*compose_base_command(COMPOSE_FILE, None), "ps", "--all", "--format", "json"]
    )


@stack_group.command("status")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def status_command(json_output: bool) -> None:
    """Each service's state in the self-hosted stack."""
    code, err, out = asyncio.run(_compose_ps())
    problem: str | None = None
    missing = False
    if code:
        # compose's own words are not the judge of whether Docker answers: ask the
        # engine. A daemon that answers is never "unreadable" (OMN-27473, AC1).
        state, said = _engine_answer()
        if state is not None:
            problem = "permission" if state == "permission" else "unavailable"
            missing = state == "missing"
            _log("status", said or err)
        else:
            code, err, out = asyncio.run(_compose_ps())
            if code:
                _log("status", err)  # Docker answers, the list does not: no services
                code = 0
                out = ""
    rows = _rows(out) if not problem else []
    services = [
        {"name": str(row.get("Service") or row.get("Name")), "state": _state(row)}
        for row in rows
    ]
    if json_output:
        report: dict[str, object] = {"stack": services}
        if problem:
            report["problem"] = problem
            if missing:  # scripts keep problem=unavailable; /docker says not installed
                report["docker"] = "missing"
        else:
            # Compose ps has no start time; the container's creation time it
            # reports is the honest stand-in (a compose up creates and starts together).
            created = [
                moment
                for row in rows
                if row.get("State") == "running"
                for moment in [_created_at(row)]
                if moment is not None
            ]
            if created:
                report["started_at"] = min(created).isoformat()
        click.echo(json.dumps(report))
        return
    for service in services:
        click.echo(f"{service['name']}  {service['state']}")
    # OMN-26620 AC57: nothing to list is said, never an empty answer.
    if problem:
        click.echo(_words(_PROBLEM_WORDS[problem]))
    elif not services:
        click.echo(_words("stack_status_no_services"))


def _now() -> float:
    return time.monotonic()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _engine(operation: str, timeout: int = 30) -> tuple[int, str, str]:
    """One Docker engine call through node_docker_engine_effect (amendment 26):
    exit code, the program's own text, stdout."""
    result = HandlerDockerEngine().handle(
        ModelDockerEngineRequest(
            operation=EnumDockerEngineOperation(operation), timeout_s=timeout
        )
    )
    return result.code, result.detail, result.output


def _words(name: str) -> str:
    return str(tui_design().words[name])


def _log(what: str, detail: str) -> None:
    """Docker's own text, kept for a person who asks; never shown (AC164). It is
    redacted and written to stack.log (amendment 24) and to onex.log with every other
    onex CLI failure (amendment 25, AC167)."""
    command = f"onex stack {what}"
    cli_failure.log_detail(command, detail, log_name="stack.log")
    cli_failure.log_detail(command, detail)


class StackError(Exception):
    """Why a stack command cannot go on, as one plain sentence, and docker's text."""

    def __init__(
        self,
        note: str,
        detail: str = "",
        problem: str | None = None,
        *,
        page_note: str | None = None,
    ) -> None:
        super().__init__(note)
        self.note = note
        self.detail = detail
        self.page_note = page_note
        # permission or unavailable: the /docker page says its own words.
        self.problem = problem


def _engine_answer(timeout: int = 30) -> tuple[str | None, str]:
    """Whether Docker answers (None) or why not (missing, permission or
    unavailable), with Docker's own text for the log."""
    code, err, _ = _engine("state", timeout=timeout)
    if code == 0:
        return None, ""
    if code == 127:
        return "missing", err
    state = "permission" if engine_problem(code, err) == "permission" else "unavailable"
    return state, err


def engine_state() -> str | None:
    """None when Docker answers; else missing, permission or unavailable."""
    return _engine_answer()[0]


def other_containers() -> list[str] | None:
    """The running containers that are not the stack's own, A-Z, or None when
    Docker cannot list them. Quitting Docker stops these too (AC160)."""
    code, err, out = _engine("running_containers")
    if code:
        _log("stop", err or out)
        return None
    names = set()
    for line in out.splitlines():
        name, _, project = line.partition("\t")
        if name.strip() and project.strip() != STACK_PROJECT:
            names.add(name.strip())
    return sorted(names)


def quit_warning(others: list[str] | None, *, question: bool) -> str:
    """What quitting Docker stops, naming the other containers when Docker can
    list them: the CLI's question, or the onex TUI stop window's note (AC160)."""
    key = "stack_docker_quit_question" if question else "docker_quit_note"
    if others is None:
        return _words(key)
    if not others:
        return _words(f"{key}_none")
    shown = ", ".join(others[:_NAMES_SHOWN])
    if len(others) > _NAMES_SHOWN:
        shown += _words("stack_docker_quit_more").format(
            count=len(others) - _NAMES_SHOWN
        )
    return _words(f"{key}_names").format(names=shown)


def docker_can_quit() -> bool:
    """onex quits Docker only where it is an app the person started: macOS (AC160)."""
    return sys.platform == "darwin"


def _left(deadline: float) -> int:
    """Whole seconds left before ``deadline``, at least 1: each Docker call in the
    wait gets only the time left, so the wait never passes DOCKER_WAIT_S by more
    than a second (review w3-rev2 note 1)."""
    return max(1, math.ceil(deadline - _now()))


def _desktop_cli() -> bool:
    """Docker Desktop's own `docker desktop` command is there (4.37 and later)."""
    return _engine("desktop_cli")[0] == 0


def _compose_ready() -> None:
    code, err, _ = _engine("compose_version")
    if code:
        raise StackError(_words("stack_no_compose"), err)


def ensure_docker(
    *, start: bool, progress: Callable[[str], None] | None = None
) -> None:
    """Docker answers and has compose, or a StackError says why. With
    ``start`` on macOS, Docker Desktop is started and waited for, at most
    DOCKER_WAIT_S; on Linux onex runs nothing and names the command (AC159)."""
    state, said = _engine_answer()
    if state is None:
        _compose_ready()
        return
    if state == "missing":
        raise StackError(
            _words("stack_docker_missing"),
            said,
            problem="unavailable",
            page_note=_words("docker_missing"),
        )
    if state == "permission":
        raise StackError(_words("stack_docker_permission"), said, problem="permission")
    if not start:
        raise StackError(_words("stack_docker_off"), said, problem="unavailable")
    if not docker_can_quit():
        raise StackError(_words("stack_docker_start_linux"), said)
    deadline = _now() + DOCKER_WAIT_S
    launcher = "start_desktop" if _desktop_cli() else "open_desktop"
    code, err, out = _engine(launcher, timeout=_left(deadline))
    if code:
        raise StackError(
            _words("stack_docker_launch_failed"),
            "\n".join(part for part in (said, err, out) if part),
            page_note=_words("docker_launch_failed"),
        )
    if progress is not None:
        progress(_words("stack_docker_starting"))
    began = _now()
    said_at = began
    while True:
        state, said = _engine_answer(timeout=_left(deadline))
        if state is None:
            _compose_ready()
            return
        if _now() >= deadline:
            # Docker's last answer and the start's own text, kept for the log.
            raise StackError(_words("stack_docker_timeout"), f"{err}\n{said}".strip())
        _sleep(min(_POLL_S, max(0.0, deadline - _now())))
        if progress is not None and _now() - said_at >= _PROGRESS_S:
            said_at = _now()
            progress(
                _words("stack_docker_waiting").format(seconds=int(said_at - began))
            )


def _compose(*verbs: str) -> list[str]:
    return [*compose_base_command(COMPOSE_FILE, None), *verbs]


def _finish(
    json_output: bool,
    ok: bool,
    note: str,
    log: str = "",
    *,
    problem: str | None = None,
    cause: str | None = None,
) -> None:
    """One plain line, or the JSON the /docker page reads; exit 1 when not ok.

    The JSON also names ``problem`` (permission or unavailable) and ``cause``
    (a known cause, in onex's words) so the onex TUI can say them with its own
    key (press s), as it did before amendment 24."""
    if json_output:
        click.echo(
            json.dumps(
                {"ok": ok, "note": note, "log": log, "problem": problem, "cause": cause}
            )
        )
        if not ok:
            click.get_current_context().exit(1)
        return
    if not ok:
        raise click.ClickException(note)
    click.echo(note)


def _ready(
    json_output: bool, *, start: bool, progress: Callable[[str], None] | None = None
) -> bool:
    try:
        ensure_docker(start=start, progress=progress)
    except StackError as problem:
        _log("engine", problem.detail)
        _finish(
            json_output,
            False,
            problem.note,
            problem=problem.problem,
            # A missing Docker keeps problem=unavailable for status readers, and its
            # page sentence says it is not installed, not that it is not running.
            cause=problem.page_note
            if problem.page_note
            else (None if problem.problem else problem.note),
        )
        return False
    return True


@stack_group.command("start")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def start_command(json_output: bool) -> None:
    """Start the stack, and Docker first when it is not running."""
    if not _ready(
        json_output, start=True, progress=None if json_output else click.echo
    ):
        return
    code, err, out = asyncio.run(start_stack())
    output = "\n".join(part for part in (out, err) if part)
    if code:
        _log("start", output)
        note = start_cause(output, page=False) or _words("stack_start_failed")
        _finish(
            json_output,
            False,
            note,
            output,
            problem=engine_problem(code, err),
            cause=start_cause(output) if json_output else None,
        )
        return
    _finish(json_output, True, tui_design().docker.started, output)


def _declined(json_output: bool, note: str) -> None:
    """Nothing was done because it was not confirmed: one line, or one JSON object (exit 0)."""
    if json_output:
        click.echo(
            json.dumps(
                {"ok": False, "note": note, "log": "", "problem": None, "cause": None}
            )
        )
        return
    click.echo(note)


@stack_group.command("stop")
@click.option(
    "--docker", "quit_docker", is_flag=True, help="Also quit Docker Desktop (macOS)."
)
@click.option("--yes", is_flag=True, help="Do not ask first.")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def stop_command(quit_docker: bool, yes: bool, json_output: bool) -> None:
    """Stop the stack; its data volumes are kept."""
    # With --json nothing is asked: it is not confirmed, so nothing is quit.
    if (
        quit_docker
        and docker_can_quit()
        and not yes
        and (
            json_output
            or not click.confirm(
                quit_warning(other_containers(), question=True), default=False
            )
        )
    ):
        _declined(json_output, _words("stack_docker_quit_kept"))
        return
    if not _ready(json_output, start=False):
        return
    code, err, out = asyncio.run(run_compose(_compose("down")))
    if code:
        _log("stop", err or out)
        _finish(json_output, False, _words("stack_stop_failed"))
        return
    note = tui_design().docker.stopped
    if not quit_docker:
        _finish(json_output, True, note)
        return
    if not docker_can_quit():
        _finish(json_output, True, f"{note} {_words('stack_docker_quit_linux')}")
        return
    if _desktop_cli():
        code, err, out = _engine("stop_desktop", timeout=DOCKER_WAIT_S)
    else:
        code, err, out = _engine("quit_desktop_app")
    if code:
        # The stack did stop: only quitting Docker failed, and the sentence says so.
        _log("quit docker", err or out)
        _finish(json_output, False, _words("stack_docker_quit_failed"))
        return
    _finish(json_output, True, f"{note} {_words('stack_docker_quit_done')}")


@stack_group.command("restart")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def restart_command(json_output: bool) -> None:
    """Restart the stack's services; their data is kept."""
    if not _ready(json_output, start=False):
        return
    code, err, out = asyncio.run(run_compose(_compose("restart")))
    if code:
        _log("restart", err or out)
        _finish(json_output, False, _words("stack_restart_failed"))
        return
    _finish(json_output, True, _words("stack_restarted"))


@stack_group.command("logs")
@click.argument("service", type=click.Choice(sorted(SERVICES)), required=False)
@click.option("--lines", type=click.IntRange(1, 5000), default=200, show_default=True)
def logs_command(service: str | None, lines: int) -> None:
    """Recent log lines of database, events or (with no name) both, each under its onex name."""
    if not _ready(False, start=False):
        return
    names = tui_design().docker.names
    shown: list[str] = []
    for arg in [service] if service else list(SERVICES):
        code, err, out = asyncio.run(
            run_compose(
                _compose("logs", "--no-color", "--tail", str(lines), SERVICES[arg])
            )
        )
        if code:
            _log("logs", err or out)
            cli_failure.fail("stack_logs_failed", command="onex stack logs")
        heading = names.get(SERVICES[arg], arg)
        shown.append(f"{heading}\n{out or _words('stack_logs_empty')}")
    click.echo("\n\n".join(shown))


@stack_group.command("reset")
@click.option("--yes", is_flag=True, help="Do not ask first.")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def reset_command(yes: bool, json_output: bool) -> None:
    """Remove what the stack's database and message server hold. It cannot be undone."""
    if not yes and json_output:
        # No question can be asked inside JSON: without --yes it is not confirmed.
        _declined(True, _words("stack_reset_kept"))
        return
    if not yes:
        click.echo(_words("stack_reset_warning"))
        typed = click.prompt(
            _words("stack_reset_prompt"), default="", show_default=False
        )
        if typed != RESET_WORD:
            click.echo(_words("stack_reset_kept"))
            return
    if not _ready(json_output, start=False):
        return
    code, err, out = asyncio.run(run_compose(_compose("down", "--volumes")))
    if code:
        _log("reset", err or out)
        _finish(json_output, False, _words("stack_reset_failed"))
        return
    _finish(json_output, True, _words("stack_reset_done"))
