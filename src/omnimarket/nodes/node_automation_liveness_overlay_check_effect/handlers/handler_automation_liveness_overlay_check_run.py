# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the overlay, the sources declaration and the registry clones, then run the check (OMN-20804).

The pure completeness check is handed text and judges it. This handler is the reading half: it
finds the private overlay and sources declaration, walks every registry repository the declaration
names, collects each candidate file and hands all of it to the pure handler.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.reader_store import (
    OverlayAbsentFromStoreError,
    StoreOverlayReader,
)
from omnimarket.models.automation_liveness_overlay_check import (
    ModelAutomationLivenessOverlayCheckRequest,
    ModelAutomationLivenessScannedFile,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_compute.handlers.handler_automation_liveness_installer_scan import (
    EXCLUDED_DIRECTORIES,
    is_candidate_path,
)
from omnimarket.nodes.node_automation_liveness_overlay_check_compute.handlers.handler_automation_liveness_overlay_check import (
    HandlerAutomationLivenessOverlayCheck,
)

from ..models import (
    ModelAutomationLivenessOverlayCheckRunRequest,
    ModelAutomationLivenessOverlayCheckRunResult,
)

#: The overlay and its sources declaration live in the private repository, under
#: ``src/<package>/overlays``; the package directory is found, never named here.
OVERLAY_FILENAME = "automation_liveness_overlay.yaml"
#: The settings store's overlay id of the declared entries; a setting of it is added by the setting-set node.
OVERLAY_ID = "automation_liveness"
#: The settings store's overlay id of the sources declaration; set whole, or by its ``sources`` list, by the same node.
SOURCES_OVERLAY_ID = "automation_liveness_sources"
SOURCES_FILENAME = "automation_liveness_sources.yaml"
_MAX_FILE_BYTES = 1_000_000
_COMMAND = "onex-automation-liveness-check"


class HandlerAutomationLivenessOverlayCheckRun:
    """Check the private overlay against the installers of the registry clones.

    The overlay file only bootstraps (RULING 2026-12-10T12:18:31Z): the entries the settings store holds under
    ``OVERLAY_ID`` are declared entries too, and a store entry replaces the file's entry of the same process id. The sources
    declaration the store holds under ``SOURCES_OVERLAY_ID`` is the declaration, and the file's is not read beside it: a line
    for a deleted installer has to be able to leave, and a merge could only add. With no store, or a store that holds no
    record of an overlay, that overlay's file alone is in force.
    """

    def __init__(self, store: ProtocolOverlayStore | None = None) -> None:
        self._store = store
        self._documents: dict[str, object | None] | None = None

    def handle(
        self, request: ModelAutomationLivenessOverlayCheckRunRequest
    ) -> ModelAutomationLivenessOverlayCheckRunResult:
        # Each check reads the store afresh: a document read for an earlier check is never reused.
        self._documents = None
        internal = request.internal_root
        overlay_path = request.overlay or self.find_private_file(
            internal, OVERLAY_FILENAME
        )
        sources_path = request.sources or self.find_private_file(
            internal, SOURCES_FILENAME
        )
        for required in (overlay_path, sources_path):
            if not required.is_file():
                return ModelAutomationLivenessOverlayCheckRunResult(
                    exit_code=2,
                    stderr_lines=(f"{_COMMAND}: {required} is missing",),
                )
        sources_text = self._stored_sources(self._read_text(sources_path))
        repositories = self._declared_repositories(sources_text)
        private_repository = request.private_repository or internal.resolve().name

        registry_root = request.registry_root
        files: list[ModelAutomationLivenessScannedFile] = []
        scanned: list[str] = []
        for repository in repositories:
            if repository == private_repository:
                root: Path | None = internal
            elif request.internal_only or registry_root is None:
                root = None
            else:
                root = registry_root / repository
            if root is not None and root.is_dir():
                scanned.append(repository)
                files.extend(self.collect_files(repository, root))
        if not request.internal_only and registry_root is None:
            return ModelAutomationLivenessOverlayCheckRunResult(
                exit_code=2,
                stderr_lines=(
                    f"{_COMMAND}: set OMNI_HOME or pass --registry-root, "
                    "or pass --internal-only for a partial run",
                ),
            )

        result = HandlerAutomationLivenessOverlayCheck().handle(
            ModelAutomationLivenessOverlayCheckRequest(
                overlay_text=self._with_store_entries(self._read_text(overlay_path)),
                sources_text=sources_text,
                scanned_repositories=tuple(scanned),
                files=tuple(files),
                complete=not request.internal_only,
            )
        )
        scope = "complete" if result.complete else "PARTIAL (internal only)"
        lines = (
            *(finding.render() for finding in result.findings),
            f"automation-liveness overlay: {result.entries_checked} entries, "
            f"{result.sources_found} sources found in {len(result.repositories_scanned)} "
            f"repositories, {len(result.findings)} findings, scope {scope}",
        )
        return ModelAutomationLivenessOverlayCheckRunResult(
            exit_code=0 if result.passed else 1, stdout_lines=lines
        )

    def _with_store_entries(self, overlay_text: str) -> str:
        """The overlay text with the store's declared entries merged in; the text itself when there are none."""
        document = self._stored_document(OVERLAY_ID)
        stored = document.get("processes") if isinstance(document, dict) else None
        if not isinstance(stored, list) or not stored:
            return overlay_text
        try:
            loaded = yaml.safe_load(overlay_text)
        except yaml.YAMLError:
            return overlay_text
        if not isinstance(loaded, dict):
            return overlay_text
        replaced = {
            str(entry.get("process_id")) for entry in stored if isinstance(entry, dict)
        }
        kept = [
            entry
            for entry in loaded.get("processes") or []
            if not (
                isinstance(entry, dict) and str(entry.get("process_id")) in replaced
            )
        ]
        return yaml.safe_dump(
            {**loaded, "processes": [*kept, *stored]}, sort_keys=False
        )

    def _stored_sources(self, sources_text: str) -> str:
        """The sources declaration the store holds; the file's text when it holds none.

        The stored document is handed on as it is, so one the declaration model refuses is a finding of the check.
        """
        document = self._stored_document(SOURCES_OVERLAY_ID)
        if document is None:
            return sources_text
        return yaml.safe_dump(document, sort_keys=False)

    def _stored_document(self, overlay_id: str) -> object | None:
        """The store's document of ``overlay_id``, or None with no store or no record of it; any other failure raises.

        Both documents are read in one event loop, on the first call of a check (OMN-27155): the Valkey store's client binds
        its connections to the loop that first uses it, so a second ``asyncio.run`` reading the sources declaration with the
        same store failed with "attached to a different loop" on every run that reached the store.
        """
        if self._store is None:
            return None
        if self._documents is None:
            self._documents = self._read_stored_documents(
                self._store, (OVERLAY_ID, SOURCES_OVERLAY_ID)
            )
        return self._documents[overlay_id]

    @staticmethod
    def _read_stored_documents(
        store: ProtocolOverlayStore, overlay_ids: tuple[str, ...]
    ) -> dict[str, object | None]:
        async def read() -> dict[str, object | None]:
            reader = StoreOverlayReader(store)
            found: dict[str, object | None] = {}
            for overlay_id in overlay_ids:
                try:
                    found[overlay_id] = await reader.read_document(overlay_id)
                except OverlayAbsentFromStoreError:
                    found[overlay_id] = None
            return found

        # A fresh loop on its own thread: the caller may already be inside a running loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, read()).result()

    @staticmethod
    def find_private_file(root: Path, filename: str) -> Path:
        """The ``src/*/overlays/<filename>`` file of the private checkout at ``root``."""
        matches = sorted(root.glob(f"src/*/overlays/{filename}"))
        return matches[0] if matches else root / "src" / "overlays" / filename

    @staticmethod
    def collect_files(
        repository: str, root: Path
    ) -> tuple[ModelAutomationLivenessScannedFile, ...]:
        """Every readable candidate file under ``root``, with paths relative to it.

        What the repository's own ignore rules exclude is not the repository's file: a host stages
        copies of sibling repositories into an ignored directory, and a clean checkout, which is
        what CI reads, never holds them.
        """
        ignored = HandlerAutomationLivenessOverlayCheckRun.git_ignored_paths(root)
        files: list[ModelAutomationLivenessScannedFile] = []
        for directory, subdirectories, names in os.walk(root):
            # A nested git repository or worktree is another repository's files, not this one's.
            subdirectories[:] = sorted(
                d
                for d in subdirectories
                if d not in EXCLUDED_DIRECTORIES
                and not d.startswith(".")
                and not Path(directory, d, ".git").exists()
                and f"{Path(directory, d).relative_to(root).as_posix()}/" not in ignored
            )
            for name in sorted(names):
                path = Path(directory, name)
                relative = path.relative_to(root).as_posix()
                if (
                    relative in ignored
                    or not is_candidate_path(relative)
                    or path.is_symlink()
                ):
                    continue
                try:
                    if path.stat().st_size > _MAX_FILE_BYTES:
                        continue
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                files.append(
                    ModelAutomationLivenessScannedFile(
                        repository=repository, path=relative, text=text
                    )
                )
        return tuple(files)

    @staticmethod
    def git_ignored_paths(root: Path) -> frozenset[str]:
        """What the git checkout at ``root`` ignores, as paths relative to it.

        An ignored directory is listed once, with a trailing slash, and covers everything under
        it. A tree that is not a git checkout, or one git cannot read, ignores nothing, so the
        scan reads more and never less.
        """
        if not Path(root, ".git").exists():
            return frozenset()
        try:
            listed = subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "ls-files",
                    "--others",
                    "--ignored",
                    "--exclude-standard",
                    "--directory",
                    "-z",
                ],
                capture_output=True,
                check=True,
                timeout=60,
                env=scrub_git_location_env(os.environ),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return frozenset()
        return frozenset(
            entry.decode("utf-8", "surrogateescape")
            for entry in listed.split(b"\0")
            if entry
        )

    @staticmethod
    def _read_text(path: Path) -> str:
        return path.read_text(encoding="utf-8")

    @staticmethod
    def _declared_repositories(sources_text: str) -> tuple[str, ...]:
        try:
            declared = yaml.safe_load(sources_text)
        except yaml.YAMLError:
            return ()
        names = declared.get("repositories") if isinstance(declared, dict) else None
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return ()
        return tuple(names)
