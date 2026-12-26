# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure decisions of the client install check: no clock, no I/O (OMN-27909).

The node and the archive check both call these, so a recorded verdict can be
recomputed from the archived report and installer log.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any, NamedTuple

from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    UNAVAILABLE,
    EnumAttemptRole,
    EnumInstallAnswer,
    EnumInstaller,
    ModelAttemptRecord,
    ModelCandidateManifest,
    ModelInstallCheckConfig,
)


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class Selection(NamedTuple):
    version: str
    url: str
    sha256: str


class Report(NamedTuple):
    pip_version: str
    python_full_version: str
    sys_platform: str
    platform_machine: str
    selection: Selection


def parse_report(text: str | None, project: str) -> Report | None:
    """The observations in one pip installation report; None if missing or malformed."""
    if text is None:
        return None
    try:
        data: Any = json.loads(text)
        environment = data["environment"]
        entry = next(
            item
            for item in data["install"]
            if normalize_name(item["metadata"]["name"]) == normalize_name(project)
        )
        info = entry["download_info"]
        return Report(
            pip_version=str(data["pip_version"]),
            python_full_version=str(environment["python_full_version"]),
            sys_platform=str(environment["sys_platform"]),
            platform_machine=str(environment["platform_machine"]),
            selection=Selection(
                version=str(entry["metadata"]["version"]),
                url=str(info["url"]),
                sha256=str(info["archive_info"]["hashes"]["sha256"]),
            ),
        )
    except (ValueError, KeyError, TypeError, StopIteration):
        return None


def index_page_fetched(log: str, index_url: str, project: str) -> bool:
    """pip skips an unreachable index page and goes on, so the fetch must be proven."""
    page = f"{index_url}{normalize_name(project)}/"
    fetched = re.search(rf"Fetched page {re.escape(page)} as ", log) is not None
    failed = f"Could not fetch URL {page}:" in log
    return fetched and not failed


def wrong_selection_detail(
    selection: Selection, version: str, manifest: ModelCandidateManifest
) -> str:
    filename = selection.url.rsplit("/", 1)[-1]
    origin = "the index" if selection.url.startswith("https:") else selection.url
    return (
        f"pip chose omninode-onex {selection.version} ({filename}, sha256 "
        f"{selection.sha256}) from {origin}; expected the candidate wheel "
        f"{version} (sha256 {manifest.wheel.sha256})"
    )


def selects_candidate(
    selection: Selection,
    version: str,
    manifest: ModelCandidateManifest,
    config: ModelInstallCheckConfig,
) -> bool:
    if selection.version != version or selection.sha256 != manifest.wheel.sha256:
        return False
    if selection.url.startswith("file:"):
        return True
    return selection.url.startswith(config.files_origin) and (
        selection.url.split("#", 1)[0].rsplit("/", 1)[-1] == manifest.wheel.name
    )


def from_directory(url: str, directory: str) -> bool:
    return url.startswith(f"file://{directory.rstrip('/')}/")


def find_links_of(command: Sequence[str]) -> str:
    words: list[str] = []
    for word in command:
        words.extend(
            word.removeprefix("--pip-args=").split()
            if word.startswith("--pip-args=")
            else [word]
        )
    if "--find-links" in words[:-1]:
        return words[words.index("--find-links") + 1]
    return ""


def failed_checks(
    *,
    exit_code: int | None,
    report: Report | None,
    log: str,
    interpreter: str,
    version: str,
    manifest: ModelCandidateManifest,
    config: ModelInstallCheckConfig,
) -> tuple[EnumInstallAnswer, ...]:
    """Every check one attempt failed, in the order the first one answers."""
    failed: list[EnumInstallAnswer] = []
    if exit_code != 0 or report is None:
        failed.append(EnumInstallAnswer.INSTALL_FAILED)
    if not index_page_fetched(log, config.index_url, config.project_name):
        failed.append(EnumInstallAnswer.INDEX_UNREACHABLE)
    if report is None:
        return tuple(failed)
    major_minor = ".".join(report.python_full_version.split(".")[:2])
    if report.pip_version != config.pip_version or major_minor != interpreter:
        failed.append(EnumInstallAnswer.RESOLVER_DRIFT)
    if (
        report.sys_platform != config.platform_sys
        or report.platform_machine != config.platform_machine
    ):
        failed.append(EnumInstallAnswer.PLATFORM_MISMATCH)
    if not selects_candidate(report.selection, version, manifest, config):
        failed.append(EnumInstallAnswer.WRONG_SELECTION)
    return tuple(failed)


def judge(
    record: ModelAttemptRecord,
    report_text: str | None,
    log: str,
    config: ModelInstallCheckConfig,
) -> ModelAttemptRecord:
    """The record with its observations, failed checks and verdict filled in."""
    report = parse_report(report_text, config.project_name)
    failed = failed_checks(
        exit_code=record.exit_code,
        report=report,
        log=log,
        interpreter=record.interpreter,
        version=record.effective_version,
        manifest=record.manifest,
        config=config,
    )
    detail = ""
    verdict = failed[0] if failed else EnumInstallAnswer.PASS
    if record.role is EnumAttemptRole.CONTROL:
        directory = find_links_of(record.command)
        local = report is not None and from_directory(report.selection.url, directory)
        if failed or not local:
            verdict = EnumInstallAnswer.CANDIDATE_NOT_DISCOVERABLE
    if report is not None and EnumInstallAnswer.WRONG_SELECTION in failed:
        detail = wrong_selection_detail(
            report.selection, record.effective_version, record.manifest
        )
    update: dict[str, Any] = {
        "failed_checks": failed,
        "verdict": verdict,
        "detail": detail,
        "python_full_version": UNAVAILABLE,
        "pip_version": UNAVAILABLE,
        "sys_platform": UNAVAILABLE,
        "platform_machine": UNAVAILABLE,
    }
    if report is not None:
        update.update(
            python_full_version=report.python_full_version,
            pip_version=report.pip_version,
            sys_platform=report.sys_platform,
            platform_machine=report.platform_machine,
        )
    return record.model_copy(update=update)


_ROLE_ORDER = (
    EnumAttemptRole.CONTROL,
    EnumAttemptRole.INSTALL,
    EnumAttemptRole.UNPINNED,
)
_INSTALLER_ORDER = (EnumInstaller.PIP, EnumInstaller.PIPX)


def attempt_key(
    record: ModelAttemptRecord, interpreters: Sequence[str]
) -> tuple[int, int, int]:
    return (
        list(interpreters).index(record.interpreter),
        _INSTALLER_ORDER.index(record.installer),
        _ROLE_ORDER.index(record.role),
    )


def answer_of_attempts(
    records: Sequence[ModelAttemptRecord], interpreters: Sequence[str]
) -> tuple[EnumInstallAnswer, str]:
    """The first failing attempt in the fixed order answers, whichever finished first."""
    for record in sorted(records, key=lambda r: attempt_key(r, interpreters)):
        if record.executed and record.verdict is not EnumInstallAnswer.PASS:
            answer = record.verdict or EnumInstallAnswer.INSTALL_FAILED
            where = f"{answer.value}:{record.installer.value}:{record.interpreter}"
            return answer, f"{where} {record.detail}".strip()
    planned_each = 2 if any(r.role is EnumAttemptRole.CONTROL for r in records) else 1
    planned = len(interpreters) * len(_INSTALLER_ORDER) * planned_each
    if len(records) != planned or not all(r.executed for r in records):
        return EnumInstallAnswer.INSTALL_FAILED, "a planned attempt did not run"
    return EnumInstallAnswer.PASS, ""


def pypi_decision(
    status: int | None, body: str, manifest: ModelCandidateManifest
) -> EnumInstallAnswer | None:
    """The rerun decision. None means the full install check runs."""
    if status == 404:
        return None
    if status != 200:
        return EnumInstallAnswer.PYPI_LOOKUP_FAILED
    try:
        listed = {
            str(item["filename"]): str(item["digests"]["sha256"])
            for item in json.loads(body)["urls"]
        }
    except (ValueError, KeyError, TypeError):
        return EnumInstallAnswer.PYPI_LOOKUP_FAILED
    candidates = (manifest.wheel, manifest.sdist)
    if any(c.name in listed and listed[c.name] != c.sha256 for c in candidates):
        return EnumInstallAnswer.DIGEST_CONFLICT
    if all(c.name in listed for c in candidates):
        return EnumInstallAnswer.RESUME
    return None
