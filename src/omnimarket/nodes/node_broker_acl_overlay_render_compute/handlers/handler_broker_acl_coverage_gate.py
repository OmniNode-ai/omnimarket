# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate the coverage of every topic use a change adds to a node contract by a declared grant (OMN-24005).

Pure: the operations a direction needs are the render contract's config, never a constant here. A topic use is covered when
every operation its direction needs has some declared row for it. Only uses absent from the base branch's contracts are judged,
so no list of exceptions exists to grow. An undeclared use (declared False, named only by the terminal_event) is dropped from
both sides of the difference, so it never refuses a merge.

A node that stops publishing one declared topic and starts publishing another in the same change is refused unless it declares
that move: the logins that wrote the old topic would otherwise lose the write, and a row for some other login on the new topic
satisfies the coverage check.
"""

from __future__ import annotations

from omnimarket.models.broker_acl import (
    EnumAclPattern,
    EnumAclResourceType,
    EnumBrokerAclFindingCode,
    EnumTopicDirection,
    ModelBrokerAclCoverageRequest,
    ModelBrokerAclCoverageResult,
    ModelBrokerAclFinding,
    ModelBrokerAclRow,
    ModelContractTopicUse,
)
from omnimarket.nodes.node_broker_acl_overlay_render_compute.handlers.handler_broker_acl_overlay_render import (
    contract_config,
    with_dead_letter_uses,
)


class HandlerBrokerAclCoverageGate:
    def handle(
        self, request: ModelBrokerAclCoverageRequest
    ) -> ModelBrokerAclCoverageResult:
        config = contract_config()
        needed = {
            EnumTopicDirection.PUBLISH: set(config["derive_publish_operations"]),
            EnumTopicDirection.SUBSCRIBE: set(config["derive_subscribe_operations"]),
        }

        def covers(row: ModelBrokerAclRow, topic: str, operation: str) -> bool:
            if row.resource_type != EnumAclResourceType.TOPIC:
                return False
            if row.operation.value != operation:
                return False
            if row.pattern == EnumAclPattern.LITERAL:
                return row.name == topic
            return topic.startswith(row.name)

        def covered(use: ModelContractTopicUse) -> bool:
            return all(
                any(covers(row, use.topic, operation) for row in request.declared_rows)
                for operation in needed[use.direction]
            )

        added = sorted(
            {use for use in with_dead_letter_uses(request.topic_uses) if use.declared}
            - {
                use
                for use in with_dead_letter_uses(request.base_topic_uses)
                if use.declared
            },
            key=lambda use: (use.node, use.direction.value, use.topic),
        )
        findings = tuple(
            ModelBrokerAclFinding(
                code=EnumBrokerAclFindingCode.TOPIC_OPERATION_WITHOUT_ROW,
                detail=f"{use.node} {use.direction.value}: {use.topic}",
            )
            for use in added
            if not covered(use)
        )
        moved = self._undeclared_moves(request)
        return ModelBrokerAclCoverageResult(
            status="refused" if findings or moved else "covered",
            new_uses=len(added),
            uncovered_new_uses=len(findings),
            undeclared_moves=len(moved),
            findings=findings + moved,
        )

    @staticmethod
    def _undeclared_moves(
        request: ModelBrokerAclCoverageRequest,
    ) -> tuple[ModelBrokerAclFinding, ...]:
        """One finding per (node, dropped topic, added topic) whose dropped topic no declared move takes to an added one."""

        def published(
            uses: tuple[ModelContractTopicUse, ...], *, include_dead_letter: bool
        ) -> set[tuple[str, str]]:
            return {
                (use.node, use.topic)
                for use in uses
                if use.declared
                and use.direction == EnumTopicDirection.PUBLISH
                and (include_dead_letter or not use.dead_letter)
            }

        now = published(request.topic_uses, include_dead_letter=False)
        before = published(request.base_topic_uses, include_dead_letter=False)
        now_all = published(request.topic_uses, include_dead_letter=True)
        before_all = published(request.base_topic_uses, include_dead_letter=True)
        lost = before - now_all
        added_topics = now - before_all
        declared = {
            (move.node, move.from_topic, move.to_topic)
            for move in request.declared_moves
        }
        findings: list[ModelBrokerAclFinding] = []
        for node, old in sorted(lost):
            added = sorted(topic for name, topic in added_topics if name == node)
            if any((node, old, new) in declared for new in added):
                continue
            findings.extend(
                ModelBrokerAclFinding(
                    code=EnumBrokerAclFindingCode.MOVED_WRITE_UNDECLARED,
                    detail=f"{node} publish moved: {old} -> {new}",
                )
                for new in added
            )
        return tuple(findings)
