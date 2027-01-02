# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The file input shared by the queue verbs and the store-free text check."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_text_check import (
    ModelQueueTextCheck,
    ModelQueueTextCheckRequest,
    ParseQueueText,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusal,
)


class HandlerQueueTextCheck:
    """Apply the load's injected parser, with no store, settings or live ticket reader."""

    @staticmethod
    def add_file_arguments(parser: argparse.ArgumentParser, verb: str) -> None:
        if verb != "queue-check":
            parser.add_argument("--registry-root", required=True)
        if verb in ("queue-load", "queue-check", "queue-settings"):
            parser.add_argument("--file", required=True)
        if verb == "queue-load":
            parser.add_argument("--held", action="store_true")
            parser.add_argument("--reason", default="")
            parser.add_argument("--until")

    @staticmethod
    def file_text(path: str) -> str:
        return (
            sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        )

    def handle(self, request: ModelQueueTextCheckRequest) -> ModelQueueTextCheck:
        lines, errors = request.parse(request.text)
        refused = tuple(ModelQueueTicketRefusal(**item.model_dump()) for item in errors)
        return ModelQueueTextCheck(
            read=len(lines),
            passed_names=tuple(lines),
            refused_names=tuple(item.lane for item in refused),
            refused=refused,
        )

    def check_file(self, path: str, refused_exit: int, parse: ParseQueueText) -> int:
        answer = self.handle(
            ModelQueueTextCheckRequest(text=self.file_text(path), parse=parse)
        )
        sys.stdout.write(json.dumps(answer.model_dump()) + "\n")
        for item in answer.refused:
            sys.stderr.write(f"lane-queue REFUSED {item.reason}\n")
        return refused_exit if answer.refused else 0
