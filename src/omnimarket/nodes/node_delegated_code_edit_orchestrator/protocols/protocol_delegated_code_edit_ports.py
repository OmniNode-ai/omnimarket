# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seams the delegated code edit loop sequences (OMN-20290).

The orchestrator owns the order and every decision: which path may be written,
which check may run, when the loop stops. A port only does its one step. Tests
drive the orchestrator with fake ports; ``onex code-edit run`` binds them to
``onex delegate``, the worktree, and the declared checks
(``omnimarket.delegated_code_edit.loop_ports``).

Every filesystem port re-checks that the resolved path stays inside the
worktree, so a symlink cannot carry a read or a write out of it, even though
the orchestrator already refused any path that names one.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_code_job_diff_facts import DiffFacts
from omnimarket.models.model_code_job_event import ModelCodeJobPlanned
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    ModelCheckResult,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
    ModelTurnReply,
)


class LoopReceiptExistsError(RuntimeError):
    """A loop receipt already exists for this correlation id: a rerun is refused."""


class DelegatePinUnresolvedError(ValueError):
    """A pinned backend id names no backend a turn can be pinned to (OMN-20514)."""


class DelegatePinViolationError(RuntimeError):
    """A turn was answered by a backend or host other than the pinned one (OMN-20514)."""

    #: The call that left the pin, with the one it repeated, so the job's trace keeps both (OMN-28875).
    reply: ModelTurnReply | None = None


class DelegateCallLostError(RuntimeError):
    """A delegate call was started and ended in an error instead of a reply (OMN-28875)."""

    #: The lost call, with the one it repeated.
    reply: ModelTurnReply | None = None


class ResumeRefusedError(RuntimeError):
    """A prior loop cannot safely resume from its receipt."""


class WorkspacePathError(ValueError):
    """A path resolves outside the worktree, or names nothing readable."""


class DiffReading(str):
    """Git diff text with path evidence supplied by the worktree reader."""

    facts: DiffFacts


class DiffReadError(RuntimeError):
    """A git read behind ``diff`` failed; ``partial`` is what the other reads gave."""

    def __init__(self, detail: str, partial: str) -> None:
        super().__init__(detail)
        self.partial = partial


class ProtocolCodeJobEventPublisher(Protocol):
    """Publishes one code job event on the topic the contract names (OMN-28279)."""

    def publish(self, topic: str, event: ModelCodeJobPlanned) -> None:
        """RAISE when the event was not accepted."""
        ...


@runtime_checkable
class ProtocolDelegatedCodeEditPorts(Protocol):
    @property
    def state_root(self) -> str:
        """The receipt root, used in the resume command."""
        ...

    def claim_loop_receipt(self, loop_run_id: str, *, resume: bool = False) -> None:
        """Claim exclusively, archiving the prior receipt when resuming."""
        ...

    def load_loop_receipt(self, loop_run_id: str) -> dict[str, object] | None:
        """The current receipt, or None when absent or unreadable."""
        ...

    def write_loop_receipt(
        self, loop_run_id: str, payload: dict[str, object]
    ) -> None: ...

    def workspace_files(
        self, request: ModelDelegatedCodeEditRequest
    ) -> tuple[tuple[str, int], ...]:
        """Tracked and untracked files of the worktree, with their line counts."""
        ...

    def read_file(self, request: ModelDelegatedCodeEditRequest, path: str) -> str:
        """RAISE WorkspacePathError for a path outside the worktree or not a file."""
        ...

    def list_dir(self, request: ModelDelegatedCodeEditRequest, path: str) -> str:
        """RAISE WorkspacePathError for a path outside the worktree or not a dir."""
        ...

    def grep(
        self, request: ModelDelegatedCodeEditRequest, pattern: str, path: str
    ) -> str:
        """Matching lines as ``path:line:text``. RAISE WorkspacePathError."""
        ...

    def write_file(
        self, request: ModelDelegatedCodeEditRequest, path: str, content: str
    ) -> None:
        """RAISE WorkspacePathError for a path outside the worktree."""
        ...

    def run_check(
        self, request: ModelDelegatedCodeEditRequest, check: ModelDeclaredCheck
    ) -> ModelCheckResult: ...

    def delegate(
        self,
        request: ModelDelegatedCodeEditRequest,
        prompt: str,
        response_contract: dict[str, object],
        turn: int,
    ) -> ModelTurnReply:
        """One ``onex delegate`` run; the reply's actions are already parsed.

        An error after the run was started is raised as ``DelegateCallLostError`` with its reply, a run that
        left its pin as ``DelegatePinViolationError``, or the job's trace misses that call. Any other error
        says that no call was started.
        """
        ...

    def diff(self, request: ModelDelegatedCodeEditRequest) -> str:
        """The worktree's diff against its HEAD, untracked files included."""
        ...

    def score(
        self,
        request: ModelDelegatedCodeEditRequest,
        transcript: dict[str, object],
    ) -> dict[str, object]:
        """The tool_use rubric verdict record of this run's transcript."""
        ...


__all__ = [
    "DelegateCallLostError",
    "DelegatePinViolationError",
    "LoopReceiptExistsError",
    "ProtocolCodeJobEventPublisher",
    "ProtocolDelegatedCodeEditPorts",
    "ResumeRefusedError",
    "WorkspacePathError",
]
