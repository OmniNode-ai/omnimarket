# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real ports of the delegated code edit loop (OMN-20290).

* delegate -> the sanctioned ``onex`` wrapper, ``onex delegate --prompt-file
              <file> --task-type code_generation --response-contract
              <schema> --json`` with the caller's bus and locus flags, its lane and its
              ticket. Each attempt is one delegation run with its own receipt under
              ``<state root>/runs/<run id>/``, exactly as any other caller's. The run id
              is read from the typed receipt envelope ``--json`` prints, and the receipt
              on disk must name that run (OMN-27596).
* workspace -> the git worktree named by the request, every path resolved and
              checked to stay inside it (a symlink cannot carry a read or a
              write out).
* run_check -> the declared argv, run in the worktree with no shell and a
              timeout.
* score    -> the tool_use rubric over the recorded calls, through
              ``node_delegation_rubric_check_compute``.

The loop receipt is ``<state root>/runs/<correlation id>/loop_receipt.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.delegation.rubric.contract_loader import (
    load_delegation_class_rubrics,
)
from omnimarket.delegation.rubric.tool_use_record import score as score_request
from omnimarket.delegation.rubric.tool_use_transcript import (
    TOOL_USE_CLASS,
    declared_tools_from_schemas,
    recorded_calls_request,
)
from omnimarket.handlers import delegate_receipt_fields as receipt_fields
from omnimarket.handlers import delegate_retry_cause as retry_causes
from omnimarket.inference.bridge_config_loader import resolve_bifrost_backend
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    DelegatePinViolationError,
    LoopReceiptExistsError,
    ModelCheckResult,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelDelegatePin,
    ModelTurnReply,
    ResumeRefusedError,
    WorkspacePathError,
    bound_error,
    parse_turn_reply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    pin_violation,
)
from omnimarket.nodes.node_delegation_rubric_check_compute.models import (
    EnumToolCallStatus,
    ModelRubricExecutionResult,
    ModelToolCall,
    ModelToolCallResult,
    ModelWorkspaceFile,
)

_DELEGATE_TIMEOUT_SECONDS = 900
PRE_RUN_SCHEMA = "delegated-code-edit-pre-run.v1"
_MAX_MANIFEST_FILES = 50_000
_MAX_COUNTED_BYTES = 1_000_000
_MAX_GREP_LINES = 200
_MAX_PATH_HINTS = 3
_OUTPUT_TAIL = 6_000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_VOLATILE = re.compile(r"\b\d+(?:\.\d+)?\s?(?:s|ms|sec|seconds)\b|0x[0-9a-fA-F]+")

#: The first slice runs the delegate orchestrator in this process; only the
#: model call leaves the machine.
IN_PROCESS_DELEGATE_FLAGS: tuple[str, ...] = (
    "--bus",
    "inmemory",
    "--locus",
    "in-process",
)


def deployed_lane_delegate_flags(lane: str) -> tuple[str, ...]:
    """Delegate turns go over the bus to the lane's deployed orchestrator."""
    return ("--bus", "kafka", "--lane", lane, "--locus", "deployed-lane")


class DelegatePinUnresolvedError(ValueError):
    """A pinned backend id names no backend with a usable endpoint (OMN-20514)."""


def resolve_delegate_pin(backend_id: str) -> ModelDelegatePin:
    """The pin for ``backend_id``, resolved from the routing contract and overlay.

    Raises :class:`DelegatePinUnresolvedError` for an unknown backend, or one
    with no endpoint URL or no host in it, so no model turn is sent before the
    host a turn will use is known.
    """
    backend = resolve_bifrost_backend(backend_id)
    if backend is None:
        raise DelegatePinUnresolvedError(
            f"backend {backend_id!r} is not in the routing contract"
        )
    endpoint = (backend.endpoint_url or "").strip()
    host = urlparse(endpoint).hostname or ""
    if not host:
        raise DelegatePinUnresolvedError(
            f"backend {backend_id!r} has no endpoint host to pin "
            f"(endpoint_url={endpoint or 'null'})"
        )
    return ModelDelegatePin(
        backend_id=backend_id,
        host=host,
        endpoint_url=endpoint,
        model_name=(backend.model_name or "").strip(),
    )


def _git_env() -> dict[str, str]:
    """The environment without inherited git location variables: a GIT_DIR from
    a calling hook would otherwise redirect every git call to the wrong repo."""
    return scrub_git_location_env(os.environ)


def _check_env() -> dict[str, str]:
    """A check's environment: no git location variables, and no VIRTUAL_ENV of
    the process running the loop, so the worktree's own project environment is
    the one a check uses."""
    env = _git_env()
    env.pop("VIRTUAL_ENV", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_subprocess(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=_DELEGATE_TIMEOUT_SECONDS,
        check=False,
    )


def check_fingerprint(exit_code: int | None, output: str) -> str:
    """A failure identity that ignores timings and addresses."""
    return hashlib.sha256(
        f"{exit_code}\0{_VOLATILE.sub('', output)}".encode()
    ).hexdigest()


#: The text of a run or correlation id as the CLI writes it: a lowercase, hyphenated
#: UUID. Anything else is never joined into a path.
_UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: The path of a run's receipt as the CLI's "delegate artifacts" line prints it.
_ARTIFACTS_RECEIPT = re.compile(r"(?P<root>\S+)/runs/(?P<id>[^/\s]+)/receipt\.json")

_NO_RUN_ID = "the delegate printed no verifiable run id"


def _uuid_text(value: object) -> str:
    """``value`` when it is the canonical text of a UUID, else an empty string."""
    return value if isinstance(value, str) and _UUID_TEXT.fullmatch(value) else ""


@dataclass(frozen=True)
class _RunIdentity:
    """The run a delegate call says it was: an id, a correlation id when it gave one,
    or the reason it named no run that can be verified."""

    run_id: str = ""
    correlation_id: str = ""
    problem: str = ""


def _receipt_envelope(stdout: str) -> dict[str, object] | None:
    """The one typed receipt line ``--json`` prints on stdout, or ``None``.

    Only the last non-blank line is read, and only a JSON object that says it is a
    delegate receipt counts: a line of another shape, or a run id the model wrote
    into its own answer, is not the envelope.
    """
    for line in reversed(stdout.splitlines()):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if isinstance(payload, dict) and payload.get("skill_name") == "delegate":
            return cast("dict[str, object]", payload)
        return None
    return None


def _receipt_identity_problem(path: Path, run_id: str, correlation_id: str) -> str:
    """Why the receipt on disk does not name this run, or an empty string.

    The receipt is the one record the run wrote under its own id. It must exist,
    be an object, and carry the same ``run_id`` (and the same ``correlation_id``
    when the envelope gave one): an id that points at another run's receipt is
    never taken for this run.
    """
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError, RecursionError):
        return f"the delegate receipt {path} is missing or unreadable"
    if not isinstance(raw, dict):
        return f"the delegate receipt {path} is not an object"
    named = raw.get("run_id")
    if named != run_id:
        return (
            f"the delegate receipt {path} names run {str(named)[:80]!r}, "
            f"not the run {run_id} the delegate printed"
        )
    if correlation_id and raw.get("correlation_id") != correlation_id:
        return (
            f"the delegate receipt {path} names correlation "
            f"{str(raw.get('correlation_id'))[:80]!r}, not {correlation_id}"
        )
    return ""


@dataclass(frozen=True)
class _DelegateReceipt:
    model: str = ""
    model_revision: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    failure: str = ""
    retry_cause: str = ""
    vetoed: bool = False


def _read_delegate_receipt(path: Path) -> _DelegateReceipt:
    """Read delegate metrics and failure details, tolerating malformed receipts."""

    def block(value: object) -> dict[str, object]:
        return cast("dict[str, object]", value) if isinstance(value, dict) else {}

    try:
        receipt = block(json.loads(path.read_text()))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return _DelegateReceipt()
    result = block(block(receipt.get("receipt")).get("result"))
    # Deployed-lane metrics are in the payload; in-process metrics are in result.
    terminal = block(block(result.get("terminal_payload")).get("payload", result))
    metrics = block(terminal.get("metrics"))
    failures = [
        receipt.get("status") if receipt.get("status") != "success" else "",
        receipt.get("terminal_failure_cause"),
        receipt.get("terminal_failure_reason"),
        receipt.get("failure_reason"),
        result.get("error"),
        result.get("runtime_error_type"),
    ]
    null_terminal = "terminal_payload" in result and result["terminal_payload"] is None
    if null_terminal:
        failures.append("terminal_payload is null")
    return _DelegateReceipt(
        model=str(receipt.get("model") or ""),
        model_revision=receipt_fields.model_revision(
            receipt, result, terminal, metrics
        ),
        tokens_in=receipt_fields.tokens(metrics.get("input_tokens")),
        tokens_out=receipt_fields.tokens(metrics.get("output_tokens")),
        failure="; ".join(
            text
            for value in failures
            if value and (text := " ".join(str(value).split()))
        ),
        retry_cause=retry_causes.delegate_retry_cause(receipt, null_terminal),
        vetoed=receipt.get("terminal_failure_reason") == "quality_veto",
    )


class DelegatedCodeEditPorts:
    """Binds the code edit loop's ports to onex delegate, the worktree and the checks."""

    def __init__(
        self,
        *,
        onex: Path,
        state_root: Path,
        delegate_flags: tuple[str, ...] = IN_PROCESS_DELEGATE_FLAGS,
        run_delegate: Callable[[list[str]], subprocess.CompletedProcess[str]]
        | None = None,
        max_tokens: int | None = None,
        pin: ModelDelegatePin | None = None,
    ) -> None:
        self._onex = onex
        self._state_root = state_root
        self._delegate_flags = delegate_flags
        self._queue_demoted = False
        self._pin = pin
        self._run_delegate = run_delegate or _run_subprocess
        self._max_tokens = max_tokens

    # -- receipt --------------------------------------------------------------

    def _loop_dir(self, loop_run_id: str) -> Path:
        return self._state_root / "runs" / loop_run_id

    @property
    def state_root(self) -> str:
        """The receipt root for the resume command."""
        return str(self._state_root)

    def load_loop_receipt(self, loop_run_id: str) -> dict[str, object] | None:
        """Read the current receipt, tolerating missing or unreadable JSON."""
        try:
            payload = json.loads(
                (self._loop_dir(loop_run_id) / "loop_receipt.json").read_text()
            )
        except (OSError, ValueError, UnicodeError, RecursionError):
            return None
        return cast("dict[str, object]", payload) if isinstance(payload, dict) else None

    def claim_loop_receipt(self, loop_run_id: str, *, resume: bool = False) -> None:
        """Claim the correlation id with an exclusive create, so two concurrent
        runs of one id cannot both pass: the second finds the claim and is refused.
        A run that dies after claiming leaves the claim; rerun with a new id."""
        loop_dir = self._loop_dir(loop_run_id)
        loop_dir.mkdir(parents=True, exist_ok=True)
        receipt = loop_dir / "loop_receipt.json"
        if not resume and receipt.exists():
            raise LoopReceiptExistsError(
                f"loop {loop_run_id} is already claimed and has a receipt"
            )
        claim = loop_dir / "loop_claim"
        try:
            with claim.open("x") as handle:
                handle.write(f"{os.getpid()}\n")
        except FileExistsError as exc:
            raise LoopReceiptExistsError(
                f"loop {loop_run_id} is already claimed"
                + (
                    " and has a receipt"
                    if (loop_dir / "loop_receipt.json").exists()
                    else ""
                )
            ) from exc
        if resume:
            try:
                if not receipt.exists():
                    raise ResumeRefusedError(
                        f"loop {loop_run_id} has no receipt to resume"
                    )
                number = 1 + len(list(loop_dir.glob("loop_receipt.*.json")))
                os.replace(receipt, loop_dir / f"loop_receipt.{number}.json")
            except Exception:
                claim.unlink(missing_ok=True)
                raise
            self._write_pre_run(loop_dir, loop_run_id)
            return
        if receipt.exists():
            claim.unlink(missing_ok=True)
            raise LoopReceiptExistsError(
                f"loop {loop_run_id} is already claimed and has a receipt"
            )
        self._write_pre_run(loop_dir, loop_run_id)

    def _pre_run_record(self, loop_run_id: str) -> dict[str, object]:
        return {
            "schema": PRE_RUN_SCHEMA,
            "loop_run_id": loop_run_id,
            "delegate_flags": list(self._delegate_flags),
            "delegate_pin": self._pin.model_dump(mode="json") if self._pin else None,
        }

    def _write_pre_run(self, loop_dir: Path, loop_run_id: str) -> None:
        """Record the pin before the first model turn, in ``pre_run.json``.

        An unpinned run records ``delegate_pin: null``: its host is routing's
        choice and is visible only afterwards, in each turn's receipt.
        """
        (loop_dir / "pre_run.json").write_text(
            json.dumps(self._pre_run_record(loop_run_id), indent=1, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )

    def write_loop_receipt(self, loop_run_id: str, payload: dict[str, object]) -> None:
        path = self._loop_dir(loop_run_id) / "loop_receipt.json"
        if self._pin is not None:
            payload = {**payload, "delegate_pin": self._pin.model_dump(mode="json")}
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=".loop_receipt.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(json.dumps(payload, indent=1, sort_keys=True) + "\n")
            os.replace(temporary, path)
        finally:
            (path.parent / "loop_claim").unlink(missing_ok=True)
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    # -- workspace ------------------------------------------------------------

    @staticmethod
    def _root(request: ModelDelegatedCodeEditRequest) -> Path:
        root = Path(request.workspace_root).resolve()
        if not root.is_dir():
            raise WorkspacePathError(f"{request.workspace_root} is not a directory")
        return root

    def _inside(self, request: ModelDelegatedCodeEditRequest, rel: str) -> Path:
        root = self._root(request)
        candidate = (root / rel).resolve()
        if candidate != root and root not in candidate.parents:
            raise WorkspacePathError(f"{rel} resolves outside the worktree")
        if ".git" in candidate.relative_to(root).parts:
            raise WorkspacePathError(f"{rel} is inside .git")
        return candidate

    def workspace_files(
        self, request: ModelDelegatedCodeEditRequest
    ) -> tuple[tuple[str, int], ...]:
        root = self._root(request)
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
            capture_output=True,
            env=_git_env(),
            check=False,
        )
        if listed.returncode != 0:
            raise WorkspacePathError(
                f"{root} is not a git worktree: {listed.stderr.decode()[-200:]}"
            )
        rows: list[tuple[str, int]] = []
        for raw in listed.stdout.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", "replace")
            path = root / rel
            lines = 0
            try:
                if path.is_file() and not path.is_symlink():
                    data = path.read_bytes()[:_MAX_COUNTED_BYTES]
                    lines = (
                        0
                        if b"\0" in data
                        else data.count(b"\n")
                        + (1 if data and not data.endswith(b"\n") else 0)
                    )
            except OSError:
                lines = 0
            rows.append((rel, lines))
            if len(rows) >= _MAX_MANIFEST_FILES:
                break
        return tuple(sorted(rows))

    def _missing(
        self,
        request: ModelDelegatedCodeEditRequest,
        path: str,
        target: Path,
        what: str,
    ) -> WorkspacePathError:
        """``path`` is not usable as asked. When it does not exist, name up to
        three worktree paths that end with it: a model that guessed
        'omnimarket/nodes' in a src-layout repo kept guessing it for 20 turns
        when told only that it was not a directory (OMN-20291, ab8d7ef6)."""
        message = f"{path} {what}"
        tail = "/" + path.strip().removeprefix("./").strip("/")
        if target.exists() or tail == "/":
            return WorkspacePathError(message)
        root = self._root(request)
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
            capture_output=True,
            env=_git_env(),
            check=False,
            timeout=60,
        )
        found: set[str] = set()
        for raw in listed.stdout.split(b"\0")[:_MAX_MANIFEST_FILES]:
            parts = raw.decode("utf-8", "replace").split("/")
            for depth in range(1, len(parts) + 1):
                prefix = "/".join(parts[:depth])
                if prefix and ("/" + prefix).endswith(tail):
                    found.add(prefix)
        if not found:
            return WorkspacePathError(message)
        named = sorted(found, key=lambda rel: (len(rel), rel))[:_MAX_PATH_HINTS]
        return WorkspacePathError(f"{message}; did you mean: {', '.join(named)}?")

    def read_file(self, request: ModelDelegatedCodeEditRequest, path: str) -> str:
        target = self._inside(request, path)
        if not target.is_file():
            raise self._missing(request, path, target, "is not a file")
        return target.read_text(encoding="utf-8", errors="replace")

    def list_dir(self, request: ModelDelegatedCodeEditRequest, path: str) -> str:
        target = self._inside(request, path)
        if not target.is_dir():
            raise self._missing(request, path, target, "is not a directory")
        names = sorted(
            entry.name + ("/" if entry.is_dir() else "")
            for entry in target.iterdir()
            if entry.name != ".git"
        )
        return "\n".join(names) or "(empty)"

    def grep(
        self, request: ModelDelegatedCodeEditRequest, pattern: str, path: str
    ) -> str:
        target = self._inside(request, path or ".")
        if not target.exists():
            # git grep answers a missing pathspec with "no matches", which told a
            # model searching the wrong layout nothing (OMN-20291, ab8d7ef6).
            raise self._missing(request, path, target, "does not exist")
        root = self._root(request)
        found = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "grep",
                "-n",
                "-I",
                "-E",
                "--untracked",
                "--no-color",
                "-e",
                pattern,
                "--",
                str(target.relative_to(root) or "."),
            ],
            capture_output=True,
            env=_git_env(),
            text=True,
            check=False,
            timeout=60,
        )
        if found.returncode == 1:
            return "no matches"
        if found.returncode != 0:
            raise WorkspacePathError(f"grep failed: {found.stderr.strip()[-200:]}")
        lines = found.stdout.splitlines()
        more = len(lines) - _MAX_GREP_LINES
        shown = "\n".join(lines[:_MAX_GREP_LINES])
        return shown + (f"\n... [{more} more matching lines]" if more > 0 else "")

    def write_file(
        self, request: ModelDelegatedCodeEditRequest, path: str, content: str
    ) -> None:
        target = self._inside(request, path)
        if target.is_symlink() or target.is_dir():
            raise WorkspacePathError(f"{path} is a symlink or a directory")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Re-check after mkdir: a parent created through a symlink is caught here.
        self._inside(request, path)
        target.write_text(content, encoding="utf-8")

    def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
        """Tracked changes against HEAD, then each untracked file as an addition.

        Read only: the index is never touched.
        """
        root = self._root(request)
        tracked = subprocess.run(
            ["git", "-C", str(root), "diff", "--no-color", "HEAD"],
            capture_output=True,
            env=_git_env(),
            text=True,
            check=False,
        ).stdout
        untracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-o", "--exclude-standard", "-z"],
            capture_output=True,
            env=_git_env(),
            check=False,
        ).stdout.split(b"\0")
        parts = [tracked]
        for raw in sorted(u for u in untracked if u):
            rel = raw.decode("utf-8", "replace")
            # --no-index exits 1 when the files differ, which they always do here.
            added = subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "diff",
                    "--no-color",
                    "--no-index",
                    "--",
                    "/dev/null",
                    rel,
                ],
                capture_output=True,
                env=_git_env(),
                text=True,
                check=False,
            ).stdout
            parts.append(added)
        return "".join(parts)

    # -- checks ---------------------------------------------------------------

    def run_check(
        self, request: ModelDelegatedCodeEditRequest, check: ModelDeclaredCheck
    ) -> ModelCheckResult:
        root = self._root(request)
        started = time.monotonic()
        try:
            done = subprocess.run(
                list(check.argv),
                cwd=root,
                capture_output=True,
                text=True,
                timeout=check.timeout_seconds,
                check=False,
                env=_check_env(),
            )
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            return ModelCheckResult(
                name=check.name,
                status="timeout",
                output_tail=out[-_OUTPUT_TAIL:],
                fingerprint=check_fingerprint(None, "timeout"),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except OSError as exc:
            return ModelCheckResult(
                name=check.name,
                status="infra_error",
                output_tail=str(exc)[:_OUTPUT_TAIL],
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        output = _ANSI.sub("", done.stdout + done.stderr)[-_OUTPUT_TAIL:]
        return ModelCheckResult(
            name=check.name,
            status="passed" if done.returncode == 0 else "failed",
            exit_code=done.returncode,
            output_tail=output,
            fingerprint=check_fingerprint(done.returncode, output),
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    # -- delegate -------------------------------------------------------------

    def delegate(
        self,
        request: ModelDelegatedCodeEditRequest,
        prompt: str,
        response_contract: dict[str, object],
        turn: int,
    ) -> ModelTurnReply:
        # The prompt travels by file: one argv word is bounded at 128 KiB on
        # Linux, which cut the history of long multi-file tasks short.
        prompt_dir = self._state_root / "tmp"
        prompt_dir.mkdir(parents=True, exist_ok=True)
        prompt_path = prompt_dir / f"code-edit-prompt-{uuid.uuid4().hex}.md"
        prompt_path.write_text(prompt, encoding="utf-8")
        try:
            return self._delegate_turn(request, prompt_path, response_contract)
        finally:
            prompt_path.unlink(missing_ok=True)

    def _delegate_turn(
        self,
        request: ModelDelegatedCodeEditRequest,
        prompt_path: Path,
        response_contract: dict[str, object],
    ) -> ModelTurnReply:
        argv = [
            str(self._onex),
            "delegate",
            "--prompt-file",
            str(prompt_path),
            "--task-type",
            request.task_type,
            "--response-contract",
            json.dumps(response_contract, separators=(",", ":")),
            # The default form prints the model's answer and no run id a program
            # can read; --json prints the one typed receipt line this loop reads
            # the run id from (OMN-27596). It stays ahead of the lane flags, so the
            # in-process retry of a deployed-lane turn carries it too.
            "--json",
        ]
        flags = (
            IN_PROCESS_DELEGATE_FLAGS if self._queue_demoted else self._delegate_flags
        )
        flags_start = len(argv)
        argv += [*flags, "--state-root", str(self._state_root)]
        if self._pin is not None:
            argv += ["--backend-id", self._pin.backend_id]
        if self._max_tokens is not None:
            argv += ["--max-tokens", str(self._max_tokens)]
        if request.caller_lane:
            argv += ["--caller-lane", request.caller_lane]
        if request.ticket:
            argv += ["--ticket", request.ticket]
        argv += ["--traffic-class", request.traffic_class.value]
        if request.source_surface:
            argv += ["--source-surface", request.source_surface]
        reply, retry_cause = self._delegate_attempt(argv)
        deployed_lane = any(
            flag == "--locus" and value == "deployed-lane"
            for flag, value in pairwise(flags)
        )
        if not retry_cause or not deployed_lane:
            return reply
        if retry_cause == retry_causes.QUEUED_NOT_STARTED_CAUSE:
            self._queue_demoted = True
        # OMN-21396: deployed-lane retries succeeded 0/32 after timeout and
        # 0/12 after no terminal; in-process retries succeeded 17/28 and 10/10.
        retry_argv = [
            *argv[:flags_start],
            *IN_PROCESS_DELEGATE_FLAGS,
            *argv[flags_start + len(flags) :],
        ]
        retry, _ = self._delegate_attempt(retry_argv)
        if retry.ok:
            return retry
        return retry.model_copy(
            update={
                "invalid_reason": bound_error(
                    f"deployed-lane {retry_cause} (run {reply.run_id or '?'}); "
                    f"in-process retry: {retry.invalid_reason}"
                )
            }
        )

    def _run_identity(self, result: subprocess.CompletedProcess[str]) -> _RunIdentity:
        """The run this delegate call names, from the CLI's own machine-readable output.

        The id comes from the outer receipt envelope on stdout. When no envelope
        was printed (a refusal raised while the arguments were parsed prints only
        the artifacts line), it comes from the CLI's "delegate artifacts" line on
        stderr, and only a line that names this state root. Nothing else is read:
        not a JSON object the model wrote into its answer, not another JSON line,
        and never the newest directory under ``runs/``.
        """
        envelope = _receipt_envelope(result.stdout)
        if envelope is not None:
            run_id = _uuid_text(envelope.get("run_id"))
            if not run_id:
                return _RunIdentity(
                    problem=f"{_NO_RUN_ID}: its receipt envelope carries a malformed run id"
                )
            given = envelope.get("correlation_id")
            correlation_id = _uuid_text(given)
            if given is not None and not correlation_id:
                return _RunIdentity(
                    problem=(
                        f"{_NO_RUN_ID}: its receipt envelope carries a malformed "
                        "correlation id"
                    )
                )
            return _RunIdentity(run_id=run_id, correlation_id=correlation_id)
        root = self._state_root.resolve()
        named = {
            match.group("id")
            for line in result.stderr.splitlines()
            if line.startswith("delegate artifacts")
            for match in _ARTIFACTS_RECEIPT.finditer(line)
            if Path(match.group("root")).resolve() == root
        }
        if len(named) == 1 and _uuid_text(next(iter(named))):
            return _RunIdentity(run_id=next(iter(named)))
        if named:
            return _RunIdentity(
                problem=f"{_NO_RUN_ID}: its artifacts lines name no single run"
            )
        return _RunIdentity(
            problem=(
                f"{_NO_RUN_ID}: no receipt envelope on stdout and no artifacts "
                "line for this state root on stderr"
            )
        )

    def _delegate_attempt(self, argv: list[str]) -> tuple[ModelTurnReply, str]:
        try:
            result = self._run_delegate(argv)
        except subprocess.TimeoutExpired:
            return (
                ModelTurnReply(
                    run_id="",
                    ok=False,
                    invalid_reason=f"onex delegate ran past {_DELEGATE_TIMEOUT_SECONDS} s",
                ),
                "timed out",
            )
        identity = self._run_identity(result)
        run_id = identity.run_id
        # A path is built only from an id that is a UUID, and the receipt in it
        # must name this very run; an unverifiable run yields no text, no tokens
        # and no run id, whatever else is on disk.
        run_dir = self._state_root / "runs" / (run_id or "-")
        problem = identity.problem
        if run_id:
            problem = _receipt_identity_problem(
                run_dir / "receipt.json", run_id, identity.correlation_id
            )
        if self._pin is not None and (
            result.returncode == 0
            or (bool(run_id) and (run_dir / "receipt.json").is_file())
        ):
            violation = problem or pin_violation(run_dir / "receipt.json", self._pin)
            if violation:
                raise DelegatePinViolationError(
                    f"turn pinned to backend {self._pin.backend_id!r} on host "
                    f"{self._pin.host} was not served there: {violation} "
                    f"(delegate run {run_id or '?'})"
                )
        if problem:
            # The problem leads and the stderr keeps the end of the text, where a
            # long failure puts its cause.
            reason = problem
            if result.returncode != 0:
                exited = (
                    f"onex delegate exited {result.returncode}: "
                    f"{result.stderr.rstrip()}"
                )
                reason = f"{problem}; {exited}" if run_id else exited
            return ModelTurnReply(
                run_id="", ok=False, invalid_reason=bound_error(reason)
            ), ""
        text = ""
        if (run_dir / "result.txt").is_file():
            text = (run_dir / "result.txt").read_text()
        receipt = _read_delegate_receipt(run_dir / "receipt.json")
        if not text:
            reason = (
                f"onex delegate exited {result.returncode}: {result.stderr.rstrip()}"
                if result.returncode != 0
                else f"onex delegate run {run_id} returned no result text"
            )
            if receipt.failure:
                reason += f" | receipt: {receipt.failure}"
            # A pinned run whose answer a gate refused is the model's unusable
            # reply: it is fed back for another turn, not counted as a delegate
            # that never answered (the loop reads raw_text to tell the two apart).
            refused = receipt.vetoed and self._pin is not None
            return ModelTurnReply(
                run_id=run_id,
                ok=False,
                raw_text=bound_error(reason) if refused else "",
                tokens_in=receipt.tokens_in,
                tokens_out=receipt.tokens_out,
                model=receipt.model,
                model_revision=receipt.model_revision,
                invalid_reason=bound_error(reason),
            ), receipt.retry_cause
        actions, reason = parse_turn_reply(text)
        return ModelTurnReply(
            run_id=run_id,
            ok=not reason,
            actions=actions,
            invalid_reason=reason,
            raw_text=text[:200_000],
            tokens_in=receipt.tokens_in,
            tokens_out=receipt.tokens_out,
            model=receipt.model,
            model_revision=receipt.model_revision,
        ), ""

    # -- score ----------------------------------------------------------------

    def score(
        self,
        request: ModelDelegatedCodeEditRequest,
        transcript: dict[str, object],
    ) -> dict[str, object]:
        return score_transcript(transcript, run_ref=request.correlation_id)


def score_transcript(
    transcript: dict[str, object], *, run_ref: str
) -> dict[str, object]:
    """The tool_use verdict record of one loop transcript (the handler's shape)."""
    rubric = load_delegation_class_rubrics().for_class(TOOL_USE_CLASS)
    schemas = transcript.get("tool_schemas")
    calls_raw = transcript.get("calls")
    files_raw = transcript.get("workspace_files")
    results_raw = transcript.get("execution_results")
    calls: list[ModelToolCall] = []
    for row in calls_raw if isinstance(calls_raw, list) else []:
        calls.append(
            ModelToolCall(
                call_id=str(row["call_id"]),
                tool_name=str(row["tool_name"]),
                arguments_json=str(row["arguments_json"]),
                result=ModelToolCallResult(
                    status=EnumToolCallStatus(str(row["status"])),
                    output=str(row["output"]),
                ),
                refused=bool(row.get("refused", False)),
            )
        )
    workspace: Sequence[ModelWorkspaceFile] | None = (
        [ModelWorkspaceFile(path=str(p), line_count=int(n)) for p, n in files_raw]
        if isinstance(files_raw, list)
        else None
    )
    request = recorded_calls_request(
        rubric=rubric,
        request_text=str(transcript.get("request_text", "")),
        answer_text=str(transcript.get("answer_text", "")),
        declared_tools=declared_tools_from_schemas(
            schemas if isinstance(schemas, list) else []
        ),
        calls=calls,
        turn_count=int(str(transcript.get("turn_count", 0))),
        wall_time_ms=int(str(transcript.get("wall_time_ms", 0))),
        workspace_files=workspace,
        engine=str(transcript.get("engine") or "") or None,
        execution_results=[
            ModelRubricExecutionResult(target=str(t), passed=bool(p))
            for t, p in (results_raw if isinstance(results_raw, list) else [])
        ],
    )
    return score_request(request, "delegated-code-edit", run_ref)


__all__ = [
    "IN_PROCESS_DELEGATE_FLAGS",
    "DelegatedCodeEditPorts",
    "check_fingerprint",
    "deployed_lane_delegate_flags",
    "score_transcript",
]
