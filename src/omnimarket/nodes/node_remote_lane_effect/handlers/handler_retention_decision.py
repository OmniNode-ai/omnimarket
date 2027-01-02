# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure decisions for the removal of an ended run folder (open bodies).

Standard library only: inlined into the host program. No file, process, clock or
network access; every input arrives as an argument.
"""

from ..models.model_retention_readings import (
    LedgerRow,
    ReadingState,
    RunFindings,
    RunVerdict,
)


class HandlerRetentionDecision:
    """Every decision of the removal of an ended run folder."""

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
        for field_name in RunFindings._fields:
            value = getattr(request, field_name)
            if value is None:
                return RunVerdict(False, "unreadable-" + field_name.replace("_", "-"))
            if value != "":
                return RunVerdict(False, value)
        return RunVerdict(True, "")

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
        if not claim_stamp:
            return "claim-not-in-record"
        matching = [
            row
            for row in rows
            if row.kind == "CLAIM"
            and row.stamp == claim_stamp
            and row.lane == lane
            and row.run == run
        ]
        if len(matching) != 1:
            return "claim-not-in-record"
        if any(
            row.kind == "CLAIM" and row.lane != lane and row.run == run for row in rows
        ):
            return "foreign-claim"
        claims = [
            row
            for row in rows
            if row.kind == "CLAIM" and row.lane == lane and row.run == run
        ]
        terminals = [row for row in rows if row.kind == "TERMINAL" and row.lane == lane]
        lane_claims = [row for row in rows if row.kind == "CLAIM" and row.lane == lane]
        for stamp in {row.stamp for row in claims}:
            claim_count = sum(1 for row in lane_claims if row.stamp == stamp)
            terminal_count = sum(1 for row in terminals if row.closes == stamp)
            if terminal_count < claim_count:
                return "claim-not-closed"
        return ""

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
        if run.endswith(".ctx") or run.startswith("out-"):
            return "unsafe-name"
        own = {run, run + ".ctx", "out-" + run}
        for other in other_runs:
            if other == run:
                continue
            if own & {other, other + ".ctx", "out-" + other}:
                return "unsafe-name"
        return ""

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
        if not linked_worktree or registration_ns is None:
            return "no-creation-proof"
        if prompt_ns is None or copy_ns is None or rc_ns is None:
            return "start-not-shown"
        if not (registration_ns < prompt_ns < copy_ns < rc_ns):
            return "start-not-shown"
        matches = [row for row in copy_rows if row.kind == "CLAIM" and row.run == run]
        if len(matches) != 1:
            return "start-not-shown"
        if matches[0].stamp != claim_stamp or matches[0].lane != lane:
            return "start-not-shown"
        return ""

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
        return name in {
            "__pycache__",
            ".mypy_cache",
            ".ruff_cache",
            ".pytest_cache",
            "node_modules",
        } or (has_venv_cfg and (ignore_all or cache_tag))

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
        if not regular_or_link:
            return "keep"
        if relpath == ".git":
            return "own-link"
        if in_disposable and not in_head_or_index:
            return "disposable"
        if matches_head:
            return "head"
        return "archived"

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
        allowed = {
            "HEAD",
            "index",
            "commondir",
            "gitdir",
            "logs/HEAD",
            "ORIG_HEAD",
            "FETCH_HEAD",
            "COMMIT_EDITMSG",
        }
        for name in names:
            if name not in allowed:
                return "private-git-state"
        return ""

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
        if home_branch is None or home_tip is None:
            return None
        if home_branch not in protected_branches:
            return None
        if not tip_object_present:
            return None
        return home_tip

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
        if load_state is None or active_state is None:
            return "stop-not-shown"
        if load_state == "not-found":
            if not guard_ended:
                return "stop-not-shown"
        elif active_state not in ("inactive", "failed"):
            return "stop-not-shown"
        if cgroup_processes != 0 or tagged_processes != 0 or own_unreadable != 0:
            return "stop-not-shown"
        return ""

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
        if (
            run_in_memory is None
            or owner_in_memory is None
            or private_in_memory is None
            or archive_in_memory is None
        ):
            return "unreadable-archive-place"
        if archive_in_memory and (
            not run_in_memory or not owner_in_memory or not private_in_memory
        ):
            return "archive-in-memory"
        return ""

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
        if not isinstance(record, dict):
            return None
        if not job_id or not lane or not run or not repo or not sha:
            return None
        spec = record.get("spec")
        if not isinstance(spec, dict):
            return None
        spec_job_id = spec.get("job_id")
        spec_repo = spec.get("repo")
        spec_ref = spec.get("ref")
        record_lane = record.get("lane")
        record_run_id = record.get("run_id")
        if not isinstance(spec_job_id, str) or not spec_job_id:
            return None
        if not isinstance(spec_repo, str) or not spec_repo:
            return None
        if not isinstance(spec_ref, str) or not spec_ref:
            return None
        if not isinstance(record_lane, str) or not record_lane:
            return None
        if not isinstance(record_run_id, str) or not record_run_id:
            return None
        if (
            spec_job_id != job_id
            or record_lane != lane
            or record_run_id != run
            or spec_ref != sha
        ):
            return None
        parts = spec_repo.split("/")
        if len(parts) != 2:
            return None
        owner, name = parts
        if not owner or not name:
            return None
        if name != repo:
            return None
        return owner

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
        import re

        if re.fullmatch(r"/system\.slice/ssh[^/]*\.service", cgroup):
            return "login-session"
        if re.fullmatch(
            r"/user\.slice/user-"
            + re.escape(str(uid))
            + r"\.slice/session-[^/]+\.scope",
            cgroup,
        ):
            return "login-session"
        if re.fullmatch(
            r"/user\.slice/user-"
            + re.escape(str(uid))
            + r"\.slice/user@"
            + re.escape(str(uid))
            + r"\.service/init\.scope",
            cgroup,
        ):
            return "user-manager"
        if re.fullmatch(
            r"/user\.slice/user-"
            + re.escape(str(uid))
            + r"\.slice/user@"
            + re.escape(str(uid))
            + r"\.service/app\.slice/gpg-agent\.service",
            cgroup,
        ):
            return "gpg-agent-service"
        if re.fullmatch(
            r"/[^/]*kubepods[^/]*/(?:[^/]+/)*cri-containerd-[0-9a-fA-F]+\.scope", cgroup
        ):
            return "cluster-container"
        if re.fullmatch(r"/system\.slice/docker-[0-9a-fA-F]+\.scope", cgroup):
            return "login-server-container"
        return ""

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
        if program is None or cgroup is None:
            return ""
        if (program, form) not in listed:
            return ""
        if not only_refusals:
            return ""
        if not command_line_read:
            return ""
        if names_run:
            return ""
        if tagged:
            return ""
        if not same_process:
            return ""
        unit_forms = {unit, unit + ".scope", unit + ".service"}
        if unit.endswith(".scope"):
            unit_forms.add(unit[: -len(".scope")])
        if unit.endswith(".service"):
            unit_forms.add(unit[: -len(".service")])
        if any(part in unit_forms for part in cgroup.split("/")):
            return ""
        if form == "login-server-container" and not container_clean:
            return ""
        return program

    @staticmethod
    def inspect_answer(output: bytes) -> dict[str, object] | None:
        """The one container of the docker node's printed answer, or None.

        An answer is one line: a result of inspect_container with the integer code
        0 whose output is a list with exactly one object.  All else is no answer.
        """
        import json

        try:
            if not isinstance(output, bytes):
                return None
            text = output.decode("utf-8")
            if text.endswith("\n"):
                text = text[:-1]
            if not text or "\n" in text or "\r" in text:
                return None
            answer = json.loads(text)
            if not isinstance(answer, dict):
                return None
            if answer.get("operation") != "inspect_container":
                return None
            code = answer.get("code")
            if type(code) is not int or code != 0:
                return None
            inner = answer.get("output")
            if not isinstance(inner, str):
                return None
            containers = json.loads(inner)
            if not isinstance(containers, list) or len(containers) != 1:
                return None
            if not isinstance(containers[0], dict):
                return None
            return containers[0]
        except (ValueError, RecursionError):
            return None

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
        if not isinstance(answer, dict):
            return False
        if answer.get("Id") != container_id:
            return False
        config = answer.get("Config")
        if not isinstance(config, dict):
            return False
        declared = config.get("Image")
        if not isinstance(declared, str) or not declared:
            return False
        if declared != image:
            base = declared.split("@", 1)[0] if "@" in declared else declared
            if "@" in declared:
                if not declared.split("@", 1)[1] or base != image:
                    return False
            else:
                if ":" not in declared:
                    return False
                name, tag = declared.rsplit(":", 1)
                if name != image or not tag or "/" in tag:
                    return False
        if sources is None:
            return False
        if not isinstance(run_path, str) or not run_path:
            return False
        run_norm = run_path.rstrip("/") or "/"
        for source in sources:
            if not isinstance(source, str) or not source:
                return False
            src_norm = source.rstrip("/") or "/"
            if src_norm == run_norm:
                return False
            if src_norm != "/" and run_norm.startswith(src_norm + "/"):
                return False
            if src_norm == "/":
                return False
            if run_norm.startswith(src_norm + "/"):
                return False
            if run_norm != "/" and src_norm.startswith(run_norm + "/"):
                return False
        return True

    @staticmethod
    def readings_differ(first: ReadingState, second: ReadingState) -> str:
        """Whether two readings of the same thing saw something different.

        Return "changed-between-readings" when the identity, the entries, the
        commits or the sources of ``first`` differ in any way from those of
        ``second``; else "".  Each is compared whole.
        """
        if (
            first.identity != second.identity
            or first.entries != second.entries
            or first.commits != second.commits
            or first.sources != second.sources
        ):
            return "changed-between-readings"
        return ""
