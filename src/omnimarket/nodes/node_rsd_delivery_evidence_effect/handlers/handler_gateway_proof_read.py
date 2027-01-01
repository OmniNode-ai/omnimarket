# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Serve the proof gate from two complete reads inside the delivery head bracket."""

from dataclasses import dataclass
from datetime import datetime

from omnimarket.models.lab_line_proof import ModelLabProofComment
from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    ModelGithubGatewayRequest,
    ModelPrTextResult,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation as Operation,
)
from omnimarket.models.model_pr_changed_paths import ModelPrChangedPathsResult
from omnimarket.models.model_proof_gate_reading import (
    ModelProofText,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelGatewayProofRequest,
    ModelGatewayProofText,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryGateway,
)


class HandlerGatewayProofRead:
    def handle(self, request: ModelGatewayProofRequest) -> ModelGatewayProofText:
        return ModelGatewayProofText(
            text=self.read_text(
                request.gateway,
                request.repo,
                request.number,
                request.base,
                request.head,
            )
        )

    @staticmethod
    def _comments(text: ModelPrTextResult) -> tuple[ModelLabProofComment, ...] | None:
        if text.truncated or text.total_count != len(text.comments):
            return None
        ids: set[int] = set()
        result: list[ModelLabProofComment] = []
        previous: datetime | None = None
        for c in text.comments:
            if c.body_truncated or c.id in ids or not c.author.strip():
                return None
            try:
                created = datetime.fromisoformat(c.created_at)
            except ValueError:
                return None
            if created.tzinfo is None or (previous is not None and created < previous):
                return None
            ids.add(c.id)
            previous = created
            result.append(ModelLabProofComment(author=c.author, body=c.body))
        return tuple(result)

    @staticmethod
    def read_text(
        gateway: ProtocolDeliveryGateway,
        repo: str,
        number: int,
        base: str,
        head: str,
    ) -> ModelProofText | None:
        subject = (repo, number, base, head)
        text = gateway.read(
            ModelGithubGatewayRequest(
                operation=Operation.PR_TEXT,
                repo=repo,
                pr_number=number,
                limit=MAX_LIST_LIMIT,
            )
        )
        if (
            not isinstance(text, ModelPrTextResult)
            or (text.repo, text.pr_number, text.base_ref, text.head_sha) != subject
            or text.body_truncated
            or not text.author.strip()
            or text.is_cross_repository is None
            or (
                not text.is_cross_repository
                and (text.head_repo or "").casefold() != repo.casefold()
            )
        ):
            return None
        comments = HandlerGatewayProofRead._comments(text)
        if comments is None:
            return None
        paths = gateway.read(
            ModelGithubGatewayRequest(
                operation=Operation.PR_CHANGED_PATHS,
                repo=repo,
                pr_number=number,
                head_sha=head,
                branch=base,
            )
        )
        if (
            not isinstance(paths, ModelPrChangedPathsResult)
            or paths.refusal is not None
            or (paths.repo, paths.pr_number, paths.base_ref, paths.head_sha) != subject
            or not paths.paths
        ):
            return None
        return ModelProofText(
            author=text.author,
            is_cross_repository=text.is_cross_repository,
            body=text.body,
            comments=comments,
            files=paths.paths,
        )


@dataclass(frozen=True)
class GatewayProofReader:
    """The proof gate's text reader, bound to one gateway."""

    gateway: ProtocolDeliveryGateway

    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofText | None:
        return HandlerGatewayProofRead.read_text(self.gateway, repo, number, base, head)
