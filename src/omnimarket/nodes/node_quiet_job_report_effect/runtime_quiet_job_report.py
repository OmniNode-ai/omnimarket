# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the quiet-job report once on the host that holds the job records (OMN-28248).

Prints the typed result as JSON. It reads local record files and sends nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_quiet_job_report_effect.handlers.handler_quiet_job_report import (
    READER_PROTOCOL,
    HandlerQuietJobReport,
)
from omnimarket.nodes.node_quiet_job_report_effect.models.model_quiet_job_report import (
    ModelDeclaredJob,
    ModelJobRecord,
    ModelQuietJobReportDeclaration,
    ModelQuietJobReportRequest,
)
from omnimarket.nodes.node_quiet_job_report_effect.protocols.protocol_job_record_reader import (
    ProtocolJobRecordReader,
)

NODE_PACKAGE = "omnimarket.nodes.node_quiet_job_report_effect"
_BLOCK = "quiet_job_report"


class FileJobRecordReader:
    """One JSON file per job, ``<records_dir>/<job_id>.json``."""

    def __init__(self, records_dir: Path) -> None:
        self._records_dir = records_dir

    def read(self, job: ModelDeclaredJob) -> ModelJobRecord | None:
        path = self._records_dir / f"{job.job_id}.json"
        try:
            return ModelJobRecord.model_validate_json(path.read_bytes())
        except (OSError, ValueError):
            return None


def load_declaration(
    contract_text: str | None = None,
) -> ModelQuietJobReportDeclaration:
    """The declared jobs of the packaged contract; an unusable block is a ``ValueError``."""
    text = (
        contract_text
        if contract_text is not None
        else resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    raw: Any = yaml.safe_load(text)
    block = raw.get(_BLOCK) if isinstance(raw, dict) else None
    return ModelQuietJobReportDeclaration.model_validate(block)


async def build_container(
    declaration: ModelQuietJobReportDeclaration, reader: ProtocolJobRecordReader
) -> ModelONEXContainer:
    """The container the handler reads its declared list and its reader from."""
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(ModelQuietJobReportDeclaration, declaration)
    await registry.register_instance(READER_PROTOCOL, reader)
    return container


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quiet-job-report")
    parser.add_argument("--records-dir", help="Overrides the contract's directory")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    args = parser.parse_args(argv)
    declaration = load_declaration()
    records_dir = Path(args.records_dir or declaration.records_dir).expanduser()
    container = asyncio.run(
        build_container(declaration, FileJobRecordReader(records_dir))
    )
    handler = HandlerQuietJobReport(container)
    result = handler.handle(
        ModelQuietJobReportRequest(
            correlation_id=uuid.uuid4(),
            now=datetime.fromisoformat(args.now) if args.now else datetime.now(UTC),
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
