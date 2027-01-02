# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The real dod_verify command line with stub checks and a recorder of attempted opens (OMN-28600).

Run as a program. ``STUB_VERDICT`` picks what the one stub check answers. ``SPY_LOG`` gets a line
``collect`` for each run of the checks and ``open <name>`` for each attempted open of the retry store
or the report, also one that then fails (the ``open`` audit event fires before the attempt).
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)

STORE_NAMES = ("dod_retry_state.json", "dod_report.json")
ITEM = "dod-stub"


def _spy(line: str) -> None:
    with Path(os.environ["SPY_LOG"]).open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def _audit(event: str, args: tuple[object, ...]) -> None:
    if event == "open" and args and isinstance(args[0], str | bytes | os.PathLike):
        name = Path(os.fsdecode(args[0])).name
        if name in STORE_NAMES:
            _spy(f"open {name}")


def _check() -> ModelEvidenceCheckResult:
    verdict = os.environ["STUB_VERDICT"]
    cause = None
    if verdict == "behind_then_verified":
        runs = Path(os.environ["SPY_LOG"]).read_text(encoding="utf-8").split("\n")
        verdict = "verified" if runs.count("collect") > 1 else "skipped"
        if verdict == "skipped":
            cause = EnumEvidenceUnverifiableCause.PRODUCT_CLONE_STALE
    status = EnumEvidenceCheckStatus("failed" if verdict == "unresolved" else verdict)
    return ModelEvidenceCheckResult(
        evidence_id=ITEM,
        description="stub check",
        status=status,
        unverifiable_cause=cause,
        binds_ac=["AC1"],
        proof_class="behavior",
        test_commands=["uv run pytest tests/test_one.py -q"],
    )


class _Stub:
    contract_subject = ModelDodContractSubject(
        source=EnumDodContractSource.PRODUCT_REPOSITORY,
        repository="OmniNode-ai/omnimarket",
        commit_sha="a" * 40,
        repo_path="contracts/OMN-1.yaml",
    )
    acceptance_summary = None
    lookup_failure_code = None

    @property
    def lookup_failure_cause(self) -> EnumDodVerifyUnresolvedCause | None:
        if os.environ["STUB_VERDICT"] != "unresolved":
            return None
        return next(iter(EnumDodVerifyUnresolvedCause))

    def collect(self, **_: Any) -> list[ModelEvidenceCheckResult]:
        _spy("collect")
        return [_check()]


def _make_stub_collector(handler: HandlerDodVerify) -> _Stub:
    return _Stub()


def write_launcher(directory: Path) -> Path:
    """An executable that stands where the interpreter stands: ``launcher -m <module> <args>``."""
    launcher = directory / "stub-verifier"
    launcher.write_text(
        f"#!{sys.executable}\nimport runpy\n"
        f"runpy.run_path({str(Path(__file__).resolve())!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher


def main() -> None:
    sys.addaudithook(_audit)
    HandlerDodVerify._make_collector = _make_stub_collector
    from omnimarket.nodes.node_dod_verify.__main__ import main as verifier_main

    if sys.argv[1:2] == ["-m"]:
        del sys.argv[1:3]
    verifier_main()


if __name__ == "__main__":
    main()
