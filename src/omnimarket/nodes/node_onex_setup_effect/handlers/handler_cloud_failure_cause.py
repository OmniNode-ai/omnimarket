# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCloudFailureCause: why a cloud task that ran has failed (OMN-27629 AC7).

One place decides the cause and its sentence for the onex CLI, the onex TUI and the Claude
Code hook. The gateway's receipt names the cause in its code or in the fixed first word of
its reason; the text after that word is a provider's or the runtime's and is never part of
the line. A sentence that speaks of the team's key or account needs a receipt that does not
say the key was somebody else's. What onex does not know, it says so, and names the run.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from typing import Final

from omnibase_core.enums.enum_credential_source import EnumCredentialSource

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.handlers.cli_failure import say
from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import (
    _named_by_gateway,
    _where,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_cloud_failure_cause import (
    EnumCloudFailureCause as Cause,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_cloud_failure_cause import (
    ModelCloudFailureCause,
    ModelCloudFailureCauseRequest,
)

__all__ = ["HandlerCloudFailureCause"]

#: The words key for each cause that has a sentence of its own.
_WORDS: Final[Mapping[Cause, str]] = {
    Cause.PROVIDER_CREDENTIAL_MISSING: "cloud_no_provider_key",
    Cause.PROVIDER_AUTH_FAILED: "cloud_provider_key_rejected",
    Cause.PROVIDER_MODEL_NOT_FOUND: "cloud_failed_model",
    Cause.PROVIDER_BILLING: "cloud_failed_billing",
    Cause.PROVIDER_ACCOUNT_REFUSED: "cloud_failed_account",
    Cause.RATE_LIMITED: "cloud_failed_rate",
    Cause.RATE_LIMITED_OTHER_KEY: "cloud_failed_rate_other_key",
    Cause.TIMEOUT: "cloud_failed_no_answer",
    Cause.QUALITY_GATE_FAILED: "cloud_failed_quality",
    Cause.SERVER_ADDRESS_NOT_PUBLIC: "cloud_failed_own_server",
}
#: What onex says instead, after the text of the failed run was printed.
_AFTER_A_TEXT: Final[Mapping[Cause, str]] = {
    Cause.TIMEOUT: "cloud_failed_no_answer_above",
    Cause.QUALITY_GATE_FAILED: "cloud_failed_quality_above",
}
#: What onex says instead on a gateway of the person's own: the OmniNode app is not for it.
_ON_OWN_GATEWAY: Final[Mapping[Cause, str]] = {
    Cause.PROVIDER_CREDENTIAL_MISSING: "cloud_no_provider_key_own",
    Cause.PROVIDER_AUTH_FAILED: "cloud_provider_key_rejected_own",
}
#: The codes that name a cause. Any other code says nothing that a person can act on.
_BY_CODE: Final[Mapping[str, Cause]] = {
    "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT": Cause.PROVIDER_CREDENTIAL_MISSING,
    "ONEX_DELEGATION_PROVIDER_QUOTA_EXHAUSTED": Cause.RATE_LIMITED,
    "ONEX_DELEGATION_TIMEOUT": Cause.TIMEOUT,
    "ONEX_DELEGATION_RUNTIME_SHUTDOWN": Cause.TIMEOUT,
    "ONEX_DELEGATION_QUALITY_GATE_REFUSED": Cause.QUALITY_GATE_FAILED,
}
#: The runtime refuses a task with the code for a missing key also when its own routing is
#: wrong, or when the cloud cannot reach the team's own server. Only these fixed words of
#: the reason tell them apart.
_REFUSED_WITH_A_KEY: Final[Mapping[str, Cause]] = {
    "the resolved route would run on a platform-owned key, which customer work may never use": Cause.UNKNOWN,
    "the resolved route points at OmniNode's own lab hardware, which customer work may never use": Cause.UNKNOWN,
    "the address of the server is not public": Cause.SERVER_ADDRESS_NOT_PUBLIC,
}
#: The fixed first words of a reason. They say more than the code beside them.
_BY_REASON: Final[Mapping[str, Cause]] = {
    "provider_key_rejected": Cause.PROVIDER_AUTH_FAILED,
    "PROVIDER_MODEL_NOT_FOUND": Cause.PROVIDER_MODEL_NOT_FOUND,
    "PROVIDER_BILLING": Cause.PROVIDER_BILLING,
    "PROVIDER_ACCOUNT_REFUSED": Cause.PROVIDER_ACCOUNT_REFUSED,
}
#: Their sentences speak of the team's key or account.
_OF_THE_TEAM: Final[frozenset[Cause]] = frozenset(
    {
        Cause.PROVIDER_MODEL_NOT_FOUND,
        Cause.PROVIDER_BILLING,
        Cause.PROVIDER_ACCOUNT_REFUSED,
    }
)
#: Nothing ran at a provider. onex says these without the CLI's answer too, because whose key
#: it was does not matter, and the Claude Code hook runs the task on this computer.
_NOTHING_RAN: Final[frozenset[Cause]] = frozenset(
    {
        Cause.PROVIDER_CREDENTIAL_MISSING,
        Cause.PROVIDER_AUTH_FAILED,
        Cause.SERVER_ADDRESS_NOT_PUBLIC,
    }
)
#: The first word of a reason. The runtime's error handling can put the name of an error
#: class and a colon before it.
_FIRST_WORD: Final[re.Pattern[str]] = re.compile(
    rf"\s*(?:[A-Za-z_][\w.]*:\s+)?({'|'.join(_BY_REASON)})(?!\w)"
)
_OPTION: Final[re.Pattern[str]] = re.compile(r"(?<![\w-])--[a-z][\w-]*")
_SENTENCE_END: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?])\s+")


class HandlerCloudFailureCause:
    """The cause of a failed cloud run, and the one line that says it."""

    def handle(self, request: ModelCloudFailureCauseRequest) -> ModelCloudFailureCause:
        cause = self._stated(request.stated) or self._found(request)
        run = request.run[:8]
        name = _WORDS.get(cause)
        if name is None:
            line = say("cloud_failed", run=run)
            return ModelCloudFailureCause(
                cause=Cause.UNKNOWN, line=line if run else line.replace(" (run )", "")
            )
        if request.answer_shown:
            name = _AFTER_A_TEXT.get(cause, name)
        if request.own_gateway:
            name = _ON_OWN_GATEWAY.get(cause, name)
        line = say(name, where=request.where)
        if run:
            line = f"{line} {say('cloud_failed_run', run=run)}"
        return ModelCloudFailureCause(
            cause=cause,
            line=line,
            turns_cloud_off=cause is Cause.PROVIDER_AUTH_FAILED,
            runs_here=cause in _NOTHING_RAN,
        )

    def of_receipt(
        self,
        receipt: ModelCloudDelegationReceipt,
        gateway: str,
        shown: ModelCloudDelegationReceipt,
    ) -> ModelCloudFailureCause:
        """The same for the receipt that ``onex cloud delegate`` just got and printed.

        ``shown`` is that receipt in the words for a person. Where it has another
        remediation, the task needed the person's own connected computer (OMN-28703), and
        that sentence is the line."""
        ours = _named_by_gateway(gateway)
        found = self.handle(
            ModelCloudFailureCauseRequest(
                where=_where(ours) if ours else say("cloud_where_own"),
                run=str(receipt.workflow_id),
                code=receipt.terminal_failure_code,
                reason=receipt.terminal_failure_reason,
                key_owner=receipt.credential_source,
                answer_shown=bool((receipt.result_content or "").strip()),
                own_gateway=not ours,
            )
        )
        if shown.terminal_remediation == receipt.terminal_remediation:
            return found
        run = say("cloud_failed_run", run=str(receipt.workflow_id)[:8])
        line = f"{shown.terminal_remediation} {run}"
        return found.model_copy(update={"line": line})

    def of_document(
        self, document: Mapping[str, object], where: str
    ) -> ModelCloudFailureCause:
        """The same for a failed run as ``onex cloud delegate --json`` told it."""
        return self.handle(
            ModelCloudFailureCauseRequest(
                where=where,
                run=str(document.get("workflow_id") or ""),
                code=document.get("failure_code"),
                reason=document.get("failure_reason"),
                stated=document.get("failure_cause"),
                whole_receipt=False,
            )
        )

    def without_options(
        self, lines: Iterable[str], known: Collection[str]
    ) -> list[str]:
        """The CLI's other lines, each "label: text", without a sentence that names an
        option not among ``known``, the ones its command has. The runtime words a reason
        for ``onex delegate`` too, and there it can advise ``--model``, which ``onex cloud
        delegate`` does not have. The saved receipt keeps the whole text."""
        shown = []
        for line in lines:
            if set(_OPTION.findall(line)) - set(known):
                label, _, text = line.partition(": ")
                said = _SENTENCE_END.split(text)
                kept = " ".join(
                    one for one in said if not set(_OPTION.findall(one)) - set(known)
                )
                line = f"{label}: {kept}" if kept else ""
            shown.append(line)
        return [line for line in shown if line]

    def _stated(self, stated: object) -> Cause | None:
        """The cause the onex CLI found; None when it named none. One that only a newer
        onex knows is unknown here: the code beside it is not read instead."""
        if stated is None:
            return None
        known = {cause.value: cause for cause in Cause}
        return (
            known.get(stated, Cause.UNKNOWN)
            if isinstance(stated, str)
            else Cause.UNKNOWN
        )

    def _found(self, request: ModelCloudFailureCauseRequest) -> Cause:
        cause = self._by_receipt(request)
        if request.whole_receipt or cause in _NOTHING_RAN:
            return cause
        return Cause.UNKNOWN

    def _may_be_the_teams(self, request: ModelCloudFailureCauseRequest) -> bool:
        """False only when the receipt says that the key was not the team's own."""
        return request.key_owner in (None, EnumCredentialSource.CUSTOMER_KEY)

    def _by_receipt(self, request: ModelCloudFailureCauseRequest) -> Cause:
        by_code = _BY_CODE.get(request.code) if isinstance(request.code, str) else None
        reason = request.reason if isinstance(request.reason, str) else ""
        if by_code is Cause.PROVIDER_CREDENTIAL_MISSING:
            for words, refused in _REFUSED_WITH_A_KEY.items():
                if words in reason:
                    return refused
            return by_code
        word = _FIRST_WORD.match(reason)
        if word is None:
            if by_code is Cause.RATE_LIMITED and not self._may_be_the_teams(request):
                return Cause.RATE_LIMITED_OTHER_KEY
            return by_code or Cause.UNKNOWN
        cause = _BY_REASON[word[1]]
        if cause in _OF_THE_TEAM and not self._may_be_the_teams(request):
            return Cause.UNKNOWN
        return cause
