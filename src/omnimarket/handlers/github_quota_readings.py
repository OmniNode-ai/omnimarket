# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The last GitHub quota reading per resource, held for a handler (OMN-21536).

A GitHub effect handler refuses a call when the last reading it saw for the
call's resource is under the contract floor. The readings are state, so they live
here, in a collaborator the handler is given, and not on the handler: a public
handler method never assigns to the handler.
"""

from __future__ import annotations

from omnimarket.events.pr_landing_github.model_github_quota_reading import (
    ModelGithubQuotaReading,
)

__all__: list[str] = ["GithubQuotaReadings"]


class GithubQuotaReadings:
    """The newest quota reading seen for each identity and rate-limit resource.

    GitHub keeps one bucket per calling identity (OMN-27927): a reading of the
    writer App's bucket says nothing about a person's token, so a reading is kept
    and looked up under the identity it was read with.
    """

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], ModelGithubQuotaReading] = {}

    def record(self, reading: ModelGithubQuotaReading) -> None:
        """Keep ``reading`` as the last one for its identity and resource."""
        self._by_key[(reading.identity, reading.resource)] = reading

    def last(self, resource: str, identity: str) -> ModelGithubQuotaReading | None:
        """The last reading recorded for ``identity`` and ``resource``, or None."""
        return self._by_key.get((identity, resource))
