# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The archive check: replay and pull_request evidence, recomputed from the files (OMN-27909).

An archive directory holds one run's receipts directory plus the bus completion
receipt the lane stored in it as ``completion-<version>.json``. Recorded verdicts
are never trusted: each is recomputed from the archived report and installer log.
The permitted command lines come from the caller's own specification, never from
the node's command builder.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from omnimarket.nodes.node_client_install_resolve_effect.install_decisions import (
    answer_of_attempts,
    attempt_key,
    find_links_of,
    from_directory,
    judge,
    parse_report,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    NOT_APPLICABLE,
    RUN_RECEIPT_NAME,
    EnumAttemptRole,
    EnumInstallAnswer,
    EnumInstaller,
    EnumInstallMode,
    ModelAttemptRecord,
    ModelInstallCheckConfig,
    ModelReplayExpectation,
    ModelRunReceipt,
)

# role key -> installer -> argument template. Keys: install, control, unpinned.
PermittedCommands = Mapping[str, Mapping[str, Sequence[str]]]


class ModelCompletionReceipt(BaseModel):
    """The fields the check reads from a ``lab-work-unit-completed`` event."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    work_unit_id: str
    repo: str
    commit_sha: str
    status: str
    exit_code: int | None


class _Run(BaseModel):
    model_config = ConfigDict(frozen=True)

    receipt: ModelRunReceipt
    completion: ModelCompletionReceipt
    records: tuple[ModelAttemptRecord, ...]


def _load(directory: Path, version: str, errors: list[str]) -> _Run | None:
    try:
        receipt = ModelRunReceipt.model_validate_json(
            (directory / RUN_RECEIPT_NAME).read_text("utf-8")
        )
        completions = sorted(directory.glob("completion-*.json"))
        if [p.name for p in completions] != [f"completion-{version}.json"]:
            errors.append(f"{directory.name}: expected one completion-{version}.json")
            return None
        completion = ModelCompletionReceipt.model_validate_json(
            completions[0].read_text("utf-8")
        )
        records = tuple(
            ModelAttemptRecord.model_validate(item)
            for path in sorted(directory.glob("receipt-py*.json"))
            for item in json.loads(path.read_text("utf-8"))
        )
    except (OSError, ValueError, ValidationError) as exc:
        errors.append(f"{directory.name}: unreadable evidence: {exc}")
        return None
    return _Run(receipt=receipt, completion=completion, records=records)


def _archived(
    directory: Path, record: ModelAttemptRecord, name: str, digest: str
) -> str | None:
    """The archived file's text, only when its bytes match the record's sha256."""
    path = (
        directory
        / f"py{record.interpreter}-{record.installer.value}"
        / record.role.value
        / name
    )
    if not path.is_file():
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        return None
    return data.decode("utf-8", "replace")


def render_command(
    template: Sequence[str], values: Mapping[str, str]
) -> tuple[str, ...]:
    words: list[str] = []
    for word in template:
        for key, value in values.items():
            word = word.replace("{" + key + "}", value)
        words.append(word)
    return tuple(words)


def _command_matches(
    record: ModelAttemptRecord,
    permitted: PermittedCommands,
    config: ModelInstallCheckConfig,
) -> bool:
    template = permitted.get(record.role.value, {}).get(record.installer.value)
    command = record.command
    directory = find_links_of(command)
    if template is None or not command or not directory:
        return False
    python = command[0]
    if record.installer is EnumInstaller.PIPX:
        if "--python" not in command[:-1]:
            return False
        python = command[command.index("--python") + 1]
    values = {
        "index_url": config.index_url,
        "candidate_dir": directory,
        "report": record.report_path,
        "version": record.effective_version,
        "cutoff": record.index_cutoff,
        "python": python,
        "pipx": command[0],
    }
    return render_command(template, values) == command


def _check_records(
    directory: Path,
    run: _Run,
    roles: Sequence[EnumAttemptRole],
    permitted: PermittedCommands,
    config: ModelInstallCheckConfig,
    errors: list[str],
) -> list[ModelAttemptRecord]:
    """Common checks of one run; returns the records with recomputed verdicts."""
    name = directory.name
    receipt = run.receipt
    planned = sorted(
        (i, t.value, r.value)
        for i in config.interpreters
        for t in EnumInstaller
        for r in roles
    )
    found = sorted(
        (r.interpreter, r.installer.value, r.role.value) for r in run.records
    )
    if found != planned:
        errors.append(f"{name}: records are not exactly one per planned position")
    if receipt.manifest is None:
        errors.append(f"{name}: run receipt holds no manifest")
    judged: list[ModelAttemptRecord] = []
    for record in run.records:
        where = (
            f"{name} {record.interpreter}/{record.installer.value}/{record.role.value}"
        )
        if not record.executed:
            errors.append(f"{where}: not executed")
            continue
        if (
            record.invocation_id != receipt.invocation_id
            or record.lab_work_unit_id != receipt.lab_work_unit_id
            or record.lab_work_sha != receipt.lab_work_sha
        ):
            errors.append(f"{where}: identity differs from the run receipt")
        if (
            record.manifest != receipt.manifest
            or record.effective_version != receipt.effective_version
        ):
            errors.append(f"{where}: candidate differs from the run receipt")
        if record.exit_code != 0:
            errors.append(f"{where}: installer exit {record.exit_code}")
        if not _command_matches(record, permitted, config):
            errors.append(f"{where}: command is not the permitted one")
        pipx = record.installer is EnumInstaller.PIPX
        expected = (
            (config.pipx_version, "pip") if pipx else (NOT_APPLICABLE, NOT_APPLICABLE)
        )
        if (record.pipx_version, record.backend) != expected:
            errors.append(f"{where}: pipx version or backend")
        report = _archived(directory, record, "report.json", record.report_sha256)
        log = _archived(directory, record, "installer.log", record.log_sha256)
        if report is None or log is None:
            errors.append(f"{where}: report or installer log missing or altered")
            continue
        recomputed = judge(record, report, log, config)
        if recomputed.verdict != record.verdict:
            errors.append(f"{where}: recorded verdict differs from the recomputed one")
        if (
            recomputed.pip_version != config.pip_version
            or ".".join(recomputed.python_full_version.split(".")[:2])
            != record.interpreter
            or recomputed.sys_platform != config.platform_sys
            or recomputed.platform_machine != config.platform_machine
        ):
            errors.append(f"{where}: resolver observations differ from the position")
        if {
            EnumInstallAnswer.INDEX_UNREACHABLE,
            EnumInstallAnswer.INSTALL_FAILED,
        } & set(recomputed.failed_checks):
            errors.append(f"{where}: index not proven fetched or install failed")
        judged.append(recomputed)
    paths = [r.report_path for r in run.records]
    if len(set(paths)) != len(paths):
        errors.append(f"{name}: two records name one report path")
    return judged


def _check_completion(
    name: str,
    run: _Run,
    *,
    head_sha: str,
    exit_code: int,
    config: ModelInstallCheckConfig,
    errors: list[str],
) -> None:
    receipt, completion = run.receipt, run.completion
    if completion.work_unit_id != receipt.lab_work_unit_id:
        errors.append(f"{name}: completion receipt is for another work unit")
    if not completion.commit_sha == receipt.lab_work_sha == head_sha:
        errors.append(f"{name}: completion, run receipt and head sha differ")
    if completion.repo != config.repository:
        errors.append(f"{name}: completion repository is {completion.repo}")
    if completion.status != "completed":
        errors.append(f"{name}: completion status is {completion.status}")
    if completion.exit_code != exit_code:
        errors.append(f"{name}: completion exit code is {completion.exit_code}")


def check_replay_archive(
    directories: Sequence[Path],
    *,
    head_sha: str,
    permitted: PermittedCommands,
    config: ModelInstallCheckConfig,
) -> list[str]:
    """Every reason the combined archive of both replays is not the expected proof."""
    errors: list[str] = []
    if len(directories) != len(config.replays):
        return [f"expected {len(config.replays)} replay directories"]
    runs: list[_Run] = []
    for directory, expected in zip(directories, config.replays, strict=True):
        run = _load(directory, expected.expected_version, errors)
        if run is None:
            continue
        runs.append(run)
        _check_replay(directory, run, expected, head_sha, permitted, config, errors)
    for field in ("invocation_id", "lab_work_unit_id"):
        values = [getattr(run.receipt, field) for run in runs]
        if len(set(values)) != len(values):
            errors.append(f"the replays share a {field}")
    return errors


def _check_replay(
    directory: Path,
    run: _Run,
    expected: ModelReplayExpectation,
    head_sha: str,
    permitted: PermittedCommands,
    config: ModelInstallCheckConfig,
    errors: list[str],
) -> None:
    name, receipt = directory.name, run.receipt
    if (
        receipt.mode is not EnumInstallMode.REPLAY
        or receipt.source_sha != expected.source_sha
        or receipt.index_cutoff != expected.index_cutoff
        or receipt.effective_version != expected.expected_version
    ):
        errors.append(f"{name}: not the replay of {expected.expected_version}")
    if receipt.manifest is not None and not (
        receipt.manifest.wheel.name.startswith(
            f"omninode_onex-{expected.expected_version}-"
        )
        and receipt.manifest.sdist.name
        == f"omninode_onex-{expected.expected_version}.tar.gz"
    ):
        errors.append(f"{name}: manifest names another candidate")
    _check_completion(
        name,
        run,
        head_sha=head_sha,
        exit_code=expected.exit_code,
        config=config,
        errors=errors,
    )
    judged = _check_records(
        directory,
        run,
        (EnumAttemptRole.CONTROL, EnumAttemptRole.UNPINNED),
        permitted,
        config,
        errors,
    )
    candidate_dirs: dict[tuple[str, EnumInstaller], set[str]] = {}
    for record in judged:
        where = (
            f"{name} {record.interpreter}/{record.installer.value}/{record.role.value}"
        )
        if (
            record.index_cutoff != expected.index_cutoff
            or record.source_sha != expected.source_sha
        ):
            errors.append(f"{where}: source sha or cutoff differs")
        directory_used = find_links_of(record.command)
        candidate_dirs.setdefault((record.interpreter, record.installer), set()).add(
            directory_used
        )
        report = parse_report(
            _archived(directory, record, "report.json", record.report_sha256),
            config.project_name,
        )
        if report is None:
            continue
        url = report.selection.url
        local = from_directory(url, directory_used)
        if record.role is EnumAttemptRole.CONTROL:
            if not local or record.verdict is not EnumInstallAnswer.PASS:
                errors.append(f"{where}: control did not select the local candidate")
        elif expected.answer is EnumInstallAnswer.WRONG_SELECTION:
            if (
                not url.startswith(config.files_origin)
                or report.selection.version != expected.unpinned_selects
                or record.verdict is not EnumInstallAnswer.WRONG_SELECTION
            ):
                errors.append(f"{where}: did not select the older index release")
        elif not local or record.verdict is not EnumInstallAnswer.PASS:
            errors.append(f"{where}: did not select the local candidate")
    if any(len(used) != 1 for used in candidate_dirs.values()):
        errors.append(f"{name}: a pair points --find-links at two directories")
    ordered = sorted(judged, key=lambda r: attempt_key(r, config.interpreters))
    answer, _ = answer_of_attempts(ordered, config.interpreters)
    if receipt.answer is not expected.answer or answer is not expected.answer:
        errors.append(
            f"{name}: answer {receipt.answer.value}, recomputed {answer.value}, "
            f"expected {expected.answer.value}"
        )


def check_pull_request_archive(
    directory: Path,
    *,
    head_sha: str,
    pull_request_number: int,
    public_version: str,
    permitted: PermittedCommands,
    config: ModelInstallCheckConfig,
) -> list[str]:
    errors: list[str] = []
    version = f"{public_version}+pr{pull_request_number}"
    run = _load(directory, version, errors)
    if run is None:
        return errors
    name, receipt = directory.name, run.receipt
    if (
        receipt.mode is not EnumInstallMode.PULL_REQUEST
        or receipt.answer is not EnumInstallAnswer.PASS
        or receipt.effective_version != version
        or receipt.pull_request_number != pull_request_number
    ):
        errors.append(f"{name}: not a passing run of {version}")
    if receipt.manifest is not None and not (
        receipt.manifest.wheel.name.startswith(f"omninode_onex-{version}-")
        and receipt.manifest.sdist.name == f"omninode_onex-{version}.tar.gz"
    ):
        errors.append(f"{name}: manifest names another candidate")
    _check_completion(
        name, run, head_sha=head_sha, exit_code=0, config=config, errors=errors
    )
    for record in _check_records(
        directory, run, (EnumAttemptRole.INSTALL,), permitted, config, errors
    ):
        where = f"{name} {record.interpreter}/{record.installer.value}"
        if record.pull_request_number != pull_request_number:
            errors.append(f"{where}: pull_request_number differs")
        report = parse_report(
            _archived(directory, record, "report.json", record.report_sha256),
            config.project_name,
        )
        if (
            record.verdict is not EnumInstallAnswer.PASS
            or report is None
            or not from_directory(report.selection.url, find_links_of(record.command))
        ):
            errors.append(f"{where}: did not select the local +pr wheel")
    return errors
