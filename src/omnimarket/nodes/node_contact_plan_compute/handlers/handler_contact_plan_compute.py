# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure handler for the contact plan compute node."""

from __future__ import annotations

import hashlib
import json

from omnimarket.nodes.node_contact_plan_compute.models.model_contact_plan_request import (
    ModelContactPlanRequest,
    ModelCrmContact,
)
from omnimarket.nodes.node_contact_plan_compute.models.model_contact_plan_result import (
    ModelContactPlanResult,
    ModelContactPlanRow,
)


class HandlerContactPlanCompute:
    """Plan create/fill/unchanged actions for contact candidates."""

    def handle(self, request: ModelContactPlanRequest) -> ModelContactPlanResult:
        if not request.lookup_complete:
            return ModelContactPlanResult(status="not_read", rows=(), list_sha256="")
        names_by_email: dict[str, list[str]] = {}
        for candidate in request.candidates:
            email = candidate.email.strip().lower()
            if not email:
                continue
            names_by_email.setdefault(email, []).append(candidate.display_name.strip())
        existing_by_email: dict[str, list[ModelCrmContact]] = {}
        for record in request.existing:
            email = record.email.strip().lower()
            if not email:
                continue
            existing_by_email.setdefault(email, []).append(record)
        rows: list[ModelContactPlanRow] = []
        for email in sorted(names_by_email):
            display_name = ""
            for name in sorted(names_by_email[email]):
                if name:
                    display_name = name
                    break
            parts = display_name.split()
            firstname = parts[0] if parts else ""
            lastname = " ".join(parts[1:]) if len(parts) > 1 else ""
            matches = existing_by_email.get(email, [])
            if not matches:
                rows.append(
                    ModelContactPlanRow(
                        email=email,
                        action="create",
                        contact_id="",
                        firstname=firstname,
                        lastname=lastname,
                    )
                )
                continue
            contact_id = min(record.contact_id for record in matches)
            first_filled = any(record.firstname.strip() for record in matches)
            last_filled = any(record.lastname.strip() for record in matches)
            new_first = firstname if not first_filled else ""
            new_last = lastname if not last_filled else ""
            action = "fill" if (new_first or new_last) else "unchanged"
            rows.append(
                ModelContactPlanRow(
                    email=email,
                    action=action,
                    contact_id=contact_id,
                    firstname=new_first,
                    lastname=new_last,
                )
            )
        payload = json.dumps(
            [row.model_dump() for row in rows],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return ModelContactPlanResult(
            status="planned", rows=tuple(rows), list_sha256=digest
        )
