# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decisions of the removal of an ended run folder, with their requirements."""

from typing import Protocol

from ..models.model_retention_readings import (
    LedgerRow,
    ReadingState,
    RunFindings,
    RunVerdict,
)


class ProtocolRetentionDecision(Protocol):
    @staticmethod
    def handle(request: RunFindings) -> RunVerdict:
        """Decide whether an ended run folder goes or stays, and with which reason.

        The folder goes only when EVERY field of the findings is the empty string;
        the verdict is then RunVerdict(True, "").  Otherwise it stays:
        RunVerdict(False, reason) where the fields are examined in their declared
        order (removal_begun, names, engine, claim, start, owner, history,
        private_git, nested, index_flags, work, kept_word, leaned_on, stop, process,
        mount, inventory, commits, archive, recheck) and the FIRST field that is not
        the empty string decides.  A non-empty field gives itself as the reason.  A
        field that is None (the reading failed) gives "unreadable-<field name>" with
        underscores written as hyphens, e.g. "unreadable-kept-word".
        """
        ...

    @staticmethod
    def claim_proof(
        rows: tuple[LedgerRow, ...], claim_stamp: str, lane: str, run: str
    ) -> str:
        """Whether the work record proves that this run's exact CLAIMs are closed.

        ``rows`` are the CLAIM and TERMINAL rows of the record; ``claim_stamp`` is
        the timestamp the receipt gives for its own CLAIM.  Judge in this order and
        return the first that applies, else "":
        "claim-not-in-record" when claim_stamp is empty, or the record does not hold
        exactly one CLAIM row with that stamp, this lane and this run id (none and
        two are both refused);
        "foreign-claim" when a CLAIM row of ANOTHER lane names this run id;
        "claim-not-closed" when any CLAIM row of this lane with this run id (the
        receipt's own, a later one, an earlier one, a child's) is not closed.  A
        CLAIM is closed only by a TERMINAL row of the same lane whose ``closes`` is
        that CLAIM's own stamp.  CLAIM rows of the lane that share one stamp,
        whatever run each names, need as many such TERMINAL rows as there are of
        them.  A CLAIM of this lane for another run id and another stamp does not
        count.
        """
        ...

    @staticmethod
    def names_clash(run: str, other_runs: tuple[str, ...]) -> str:
        """Refuse a run id whose folders or refs could be another run's.

        A run id x owns these whole names: "x" (its folder), "x.ctx" (its context
        folder) and "out-x" (its result ref, beside the ref "x").  ``other_runs``
        are the run ids of every other CLAIM of the record.  Return "unsafe-name"
        when the run id ends in ".ctx", or begins with "out-", or when the set of
        names of any OTHER run id (one that differs from ``run``) shares a name with
        the set of names of ``run``; names are compared whole, never by prefix.
        Else return "".
        """
        ...

    @staticmethod
    def start_proof(
        linked_worktree: bool,
        registration_ns: int | None,
        prompt_ns: int | None,
        copy_ns: int | None,
        rc_ns: int | None,
        copy_rows: tuple[LedgerRow, ...],
        claim_stamp: str,
        lane: str,
        run: str,
    ) -> str:
        """Whether the folder and the context folder belong to THIS receipt's start.

        ``linked_worktree`` is true when the folder is a worktree registered in the
        owner repository under exactly this path.  ``registration_ns`` is the
        modification time of the registration's ``gitdir`` file, ``prompt_ns`` of
        <run>.ctx/prompt.txt, ``copy_ns`` of the record copy that holds the CLAIM
        row, ``rc_ns`` of <run>.ctx/run.rc; None means the file is missing or
        unreadable.  ``copy_rows`` are the CLAIM rows of the record copy.
        Return "no-creation-proof" when linked_worktree is false or registration_ns
        is None.  Else return "start-not-shown" when any other time is None; or the
        chain registration_ns < prompt_ns < copy_ns < rc_ns does not hold with each
        step STRICTLY later (a tie anywhere refuses); or copy_rows does not hold
        exactly one CLAIM with this run id, or that one differs in stamp or lane
        from claim_stamp and lane.  Else "".
        """
        ...

    @staticmethod
    def is_disposable_folder(
        name: str, has_venv_cfg: bool, ignore_all: bool, cache_tag: bool
    ) -> bool:
        """Whether a folder strictly below the run folder is disposable by the declared list.

        ``name`` is its base name; ``has_venv_cfg``: it holds pyvenv.cfg;
        ``ignore_all``: it holds a .gitignore whose only pattern is "*";
        ``cache_tag``: it holds CACHEDIR.TAG.  True when the name is one of
        __pycache__, .mypy_cache, .ruff_cache, .pytest_cache, node_modules; or when
        it holds pyvenv.cfg AND its maker's mark (ignore_all or cache_tag).  A
        pyvenv.cfg without the mark is not enough.  The caller never asks this for
        the run folder itself.
        """
        ...

    @staticmethod
    def classify_entry(
        relpath: str,
        regular_or_link: bool,
        in_disposable: bool,
        in_head_or_index: bool,
        matches_head: bool,
    ) -> str:
        """Put one entry of the inventory, which is not a folder, in exactly one class.

        ``relpath`` is relative to the run folder.  ``regular_or_link``: it is a
        regular file or a symbolic link.  ``in_disposable``: it lies inside a
        disposable folder.  ``in_head_or_index``: its path stands in the tree of
        HEAD or in the index.  ``matches_head``: its path, kind, execute bit and RAW
        bytes (for a link: its target text) equal the entry of the tree of HEAD.
        Judge in this order:
        "keep" when not regular_or_link (socket, pipe, device) - nothing is removed;
        "own-link" when relpath is exactly ".git";
        "disposable" when in_disposable and not in_head_or_index;
        "head" when matches_head;
        "archived" otherwise, whatever Git says of it: it goes into the archive.
        """
        ...

    @staticmethod
    def private_git_state(names: tuple[str, ...]) -> str:
        """Whether the worktree's private Git folder holds only what a plain worktree has.

        ``names`` are all entries of that folder, relative with "/", folders that
        hold something included through their content only (an empty folder gives no
        name).  Allowed: HEAD, index, commondir, gitdir, logs/HEAD, ORIG_HEAD,
        FETCH_HEAD, COMMIT_EDITMSG.  Any other name (refs/worktree, refs/bisect,
        refs/rewritten, a merge, rebase, cherry-pick or bisect begun, a lock,
        config.worktree, a private modules folder, an unknown name) gives
        "private-git-state".  Else "".
        """
        ...

    @staticmethod
    def proven_tip(
        home_branch: str | None,
        home_tip: str | None,
        protected_branches: tuple[str, ...],
        tip_object_present: bool,
    ) -> str | None:
        """The commit that may vouch for other commits, or None when none may.

        ``home_branch`` and ``home_tip`` are the default branch and its tip as read
        in this pass at the repository's home, None when the home did not answer.
        Return home_tip only when both are known, the branch is on the declared list
        of branches protected against rewinding and deletion, and the tip's object is
        present in the owner repository.  Else None: ancestry then vouches for no
        commit.
        """
        ...

    @staticmethod
    def stop_proof(
        load_state: str | None,
        active_state: str | None,
        cgroup_processes: int | None,
        tagged_processes: int | None,
        own_unreadable: int,
        guard_ended: bool,
    ) -> str:
        """Whether the host itself shows that the job's unit is stopped.

        ``load_state`` and ``active_state`` are the user manager's answer for the
        unit (None: the manager did not answer); ``cgroup_processes`` counts the
        processes in the unit's cgroup (0 when absent, None when unreadable);
        ``tagged_processes`` counts processes carrying the unit's tag;
        ``own_unreadable`` counts own processes that could not be read;
        ``guard_ended``: the receipt holds guard.end for this unit.
        Return "" only when the manager answered; the unit is either not known
        (load_state "not-found", which counts only together with guard_ended) or not
        active (active_state "inactive" or "failed"); cgroup_processes is 0;
        tagged_processes is 0; and own_unreadable is 0.  Else "stop-not-shown".
        """
        ...

    @staticmethod
    def archive_place(
        run_in_memory: bool | None,
        owner_in_memory: bool | None,
        private_in_memory: bool | None,
        archive_in_memory: bool | None,
    ) -> str:
        """Whether the archive lasts at least as long as what it replaces.

        Each argument says whether that place lies on a filesystem held in memory;
        None means the kind could not be read.  Return "unreadable-archive-place"
        when any is None.  Return "archive-in-memory" when the archive is in memory
        while the run folder, the owner repository or the private Git folder is not.
        Else "".
        """
        ...

    @staticmethod
    def accept_owner(
        record: dict[str, object] | None,
        job_id: str,
        lane: str,
        run: str,
        repo: str,
        sha: str,
    ) -> str | None:
        """The repository owner named by the job's own run record, or None.

        ``record`` is the job record that lies beside the receipt: spec.job_id,
        spec.repo ("owner/name"), spec.ref (a commit), lane, run_id.  ``job_id``,
        ``repo`` and ``sha`` are receipt.job.job_id, receipt.repo.repo and
        receipt.repo.sha; ``lane`` and ``run`` are the receipt's.  Return the owner
        part of spec.repo only when the job id, lane, run id, repository name and
        commit all equal the receipt's and none is empty.  Else None: then no commit
        is vouched for by ancestry.
        """
        ...

    @staticmethod
    def cgroup_form(cgroup: str, uid: int) -> str:
        """Name the form of a process's cgroup path, or "" when it is none of the declared forms.

        ``cgroup`` is the path of /proc/<pid>/cgroup after "0::"; ``uid`` is the
        job user's id.  The forms, each matching the WHOLE path:
        "login-session": /system.slice/ssh<anything>.service, or
        /user.slice/user-<uid>.slice/session-<n>.scope;
        "user-manager": /user.slice/user-<uid>.slice/user@<uid>.service/init.scope;
        "gpg-agent-service":
        /user.slice/user-<uid>.slice/user@<uid>.service/app.slice/gpg-agent.service;
        "cluster-container": a path below a "kubepods" slice whose last part is
        cri-containerd-<hex id>.scope;
        "login-server-container": /system.slice/docker-<hex id>.scope.
        ``<uid>`` is this uid and no other; ``<n>`` and ids are not empty.
        """
        ...

    @staticmethod
    def admits_unreadable(
        program: str | None,
        cgroup: str | None,
        form: str,
        listed: tuple[tuple[str, str], ...],
        only_refusals: bool,
        command_line_read: bool,
        names_run: bool,
        tagged: bool,
        same_process: bool,
        unit: str,
        container_clean: bool,
    ) -> str:
        """Whether one own process that could not be read in full may be let through.

        Return the program name when it is let through, else "" (it keeps the
        folder).  ``program`` is /proc/<pid>/comm and ``cgroup`` its cgroup path,
        None when unreadable; ``form`` is cgroup_form of that path; ``listed``
        are the declared pairs (program, cgroup form) of the node contract, an
        empty list lets nothing through; ``only_refusals``: every part that could
        not be read failed by a refusal of permission (an input or output error
        is no refusal); ``command_line_read``: the command line was readable;
        ``names_run``: something readable of the process names or opens anything
        in the run folder; ``tagged``: something readable carries the unit's tag;
        ``same_process``: the process's start time was the same before and after
        the reading; ``unit`` is the run's unit; ``container_clean``: see
        login_server_clean, asked only for the form "login-server-container".
        Let through only when all hold: program and cgroup are known;
        (program, form) is listed; only_refusals; command_line_read; not
        names_run; not tagged; same_process; no part of the cgroup path is the
        run's unit (with or without ".scope" or ".service"); and, for the form
        "login-server-container", container_clean.
        """
        ...

    @staticmethod
    def inspect_answer(output: bytes) -> dict[str, object] | None:
        """The one container of the docker node's printed answer, or None."""
        ...

    @staticmethod
    def login_server_clean(
        container_id: str,
        answer: dict[str, object] | None,
        image: str,
        sources: tuple[str | None, ...] | None,
        run_path: str,
    ) -> bool:
        """Whether the container service shows this container as the clean login server.

        ``answer`` is the container service's answer for ``container_id`` (keys
        Id, Config.Image, Mounts), None when it did not answer; ``image`` is the
        declared image name without tag; ``sources`` are the mount sources of the
        answer as resolved paths, None for the whole when the answer has no mount
        list and None for an element that could not be resolved; ``run_path`` is
        the resolved run folder.  True only when the answer's Id is exactly
        container_id; its image is ``image`` with any tag (or digest); the mount
        list is there; and no source is unreadable, is the run folder, lies in
        it, or is a folder above it.
        """
        ...

    @staticmethod
    def readings_differ(first: ReadingState, second: ReadingState) -> str:
        """Whether two readings of the same thing saw something different.

        Return "changed-between-readings" when the identity, the entries, the
        commits or the sources of ``first`` differ in any way from those of
        ``second``; else "".  Each is compared whole.
        """
        ...
