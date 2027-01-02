# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node that writes outside our stores says truthfully whether a second run is safe (OMN-28323).

The bus hands a failed record to its node again only when the contract says a second run is safe. Every
effect node that reads from the bus, says so and either declares a secret or calls a write function has an
entry in second_run_outside_writers.yaml: the line of code that makes the second run harmless (or shows the
call only reads), or ``not_checked``. The not checked names are frozen here and may only become fewer.

Exemplar followed: test_unsettable_record_omn28283.py (a list that only shrinks, planted packages).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import yaml
from pydantic import SecretStr

import omnimarket
from omnimarket.nodes.node_ci_rerun_effect.handlers import handler_ci_rerun
from omnimarket.nodes.node_merge_sweep_triage_orchestrator.models.model_triage_request import (
    ModelCiRerunCommand,
)
from omnimarket.nodes.node_slack_publish_effect.handlers.handler_slack_publish_effect import (
    HandlerSlackPublishEffect,
)
from omnimarket.nodes.node_slack_publish_effect.models.model_slack_publish import (
    ModelSlackPublish,
)
from tests.test_ci_rerun_effect import _HEAD_BRANCH, _LIVE_HEAD, _FakeTransport
from tests.test_golden_chain_slack_publish_effect import _StubTransport

pytestmark = pytest.mark.unit

NODES = Path(omnimarket.__file__).parent / "nodes"
LIST_PATH = Path(__file__).parent / "second_run_outside_writers.yaml"

# Calls that write to GitHub, Linear or Slack, or send a request that can. Found by name, so a match can
# also be a read; such a node gets an entry that says so.
WRITE_FUNCTIONS: dict[str, str] = {
    "github_rerun_failed_jobs": r"\brerun_failed_jobs_request\b",
    "github_cancel_run": r"\bcancel_run_request\b",
    "github_update_branch": r"\bupdate_branch_request\b",
    "github_create_pull_request": r"\bcreate_pull_request_request\b",
    "github_edit_pull_request": r"\bedit_pull_request_request\b",
    "github_issue_comment": r"\bcreate_issue_comment_request\b",
    "github_review_reply": r"\bcreate_review_comment_reply_request\b",
    "github_workflow_dispatch": r"\bworkflow_dispatch_request\b",
    "github_create_commit": r"\bcreate_commit_request\b",
    "github_fast_forward_ref": r"\bfast_forward_ref_request\b",
    "github_enable_auto_merge": r"\benable_auto_merge_request\b",
    "github_disable_auto_merge": r"\bdisable_auto_merge_request\b",
    "github_merge_at_head": r"\bmerge_at_head_request\b",
    "github_enqueue": r"\benqueue_request\b",
    "github_dequeue": r"\bdequeue_request\b",
    "github_mark_ready": r"\bmark_ready_request\b",
    "github_convert_to_draft": r"\bconvert_to_draft_request\b",
    "gh_command_write": r"\bgh\b.{0,30}(?:pr|issue|api).{0,40}(?:merge|comment|create|edit|close)",
    "graphql_github_mutation": r"createCommitOnBranch|mergePullRequest|enqueuePullRequest|addComment",
    "linear_mutation": r"issueCreate|issueUpdate|commentCreate|issueArchive",
    "slack_post": r"chat\.postMessage|chat_post_message|files\.upload",
    "raw_write_method": r"""method=["'](?:POST|PATCH|PUT|DELETE)["']""",
    "positional_write_verb": (
        r"""\w\(\s*(?:[\w.]+,\s*)?["'](?:POST|PATCH|PUT|DELETE)["']\s*[,)]"""
    ),
    "http_client_write": r"\b(?:session|client|httpx|requests|aiohttp)\w*\.(?:post|put|patch|delete)\(",
}

# Nodes nobody has judged yet. This set only shrinks, and it is empty: a new node is judged when it is added.
FROZEN_NOT_CHECKED: frozenset[str] = frozenset()


class ModelScan(NamedTuple):
    writes: list[str]
    secrets: bool


def _says_second_run_is_safe(contract: dict[str, Any]) -> bool:
    descriptor = contract.get("descriptor") or {}
    block = contract.get("failed_delivery") or {}
    return descriptor.get("idempotent") is True or block.get("redeliver") is True


def scan(nodes_dir: Path) -> dict[str, ModelScan]:
    """The effect nodes that belong on the list, with the write functions each calls."""
    found: dict[str, ModelScan] = {}
    for path in sorted(nodes_dir.glob("node_*/contract.yaml")):
        contract = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        node = path.parent.name
        descriptor = contract.get("descriptor") or {}
        kind = f"{contract.get('node_type')} {descriptor.get('node_archetype')}".lower()
        if "effect" not in kind and not node.endswith("_effect"):
            continue
        if not (contract.get("event_bus") or {}).get("subscribe_topics"):
            continue
        if not _says_second_run_is_safe(contract):
            continue
        code = "\n".join(
            file.read_text(encoding="utf-8")
            for file in sorted(path.parent.rglob("*.py"))
            if "tests" not in file.relative_to(path.parent).parts
        )
        writes = [
            name
            for name, pattern in WRITE_FUNCTIONS.items()
            if re.search(pattern, code)
        ]
        if writes or contract.get("secrets"):
            found[node] = ModelScan(writes, bool(contract.get("secrets")))
    return found


def problems(
    found: dict[str, ModelScan],
    entries: list[dict[str, Any]],
    frozen: frozenset[str],
    nodes_dir: Path,
) -> list[str]:
    msgs: list[str] = []
    names = [entry["node"] for entry in entries]
    not_checked = {entry["node"] for entry in entries if entry.get("not_checked")}
    for node in sorted(set(found) - set(names)):
        msgs.append(
            f"{node} says a second run is safe and writes outside or holds a secret: add an entry with the "
            "line that makes a second run harmless, or say descriptor.idempotent: false"
        )
    for node in sorted({name for name in names if names.count(name) > 1}):
        msgs.append(f"{node} is listed twice: keep one entry")
    for entry in entries:
        node = entry["node"]
        if node not in found:
            msgs.append(f"{node} no longer belongs on the list: remove its entry")
        if entry.get("not_checked"):
            continue
        file = nodes_dir / node / str(entry.get("file"))
        code = str(entry.get("code") or "")
        if entry.get("verdict") not in {"harmless", "reads"} or not entry.get("why"):
            msgs.append(f"{node}: give a verdict (harmless or reads) and why")
        if not file.is_file() or not code or code not in file.read_text("utf-8"):
            msgs.append(
                f"{node}: the line of code in the entry is not in {entry.get('file')}; judge the node again"
            )
    for node in sorted(not_checked - frozen):
        msgs.append(
            f"{node} may not be listed as not_checked: judge it, or say descriptor.idempotent: false"
        )
    for node in sorted(frozen - not_checked):
        msgs.append(
            f"{node} is no longer not_checked: remove it from FROZEN_NOT_CHECKED"
        )
    return msgs


def _entries() -> list[dict[str, Any]]:
    return yaml.safe_load(LIST_PATH.read_text(encoding="utf-8"))["entries"]


def _idempotent_word(node: str) -> object:
    contract = yaml.safe_load((NODES / node / "contract.yaml").read_text("utf-8"))
    return contract["descriptor"]["idempotent"]


async def test_second_run_two_nodes_slack_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service: Any = _StubTransport()
    request = ModelSlackPublish(
        channel="C012AB3CD",
        text="one message",
        idempotency_key="key-1",
        correlation_id=uuid4(),
    )
    for state in ("first", "second"):
        monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / state))
        handler = HandlerSlackPublishEffect(transport=service)
        assert (await handler.handle(request)).success

    assert service.call_count == 2
    assert _idempotent_word("node_slack_publish_effect") is False


async def test_second_run_two_nodes_ci_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        handler_ci_rerun,
        "UrllibGithubLandingTransport",
        # OMN-28986: the re-run reads the run's head and the branch tip, so the
        # run has to name a head on the live branch for the POST to be sent at
        # all. The subject here is still that a second run sends a second POST.
        lambda *_: _FakeTransport(
            {"head_sha": _LIVE_HEAD, "head_branch": _HEAD_BRANCH}, [], sent
        ),
    )
    monkeypatch.setattr(
        handler_ci_rerun,
        "resolve_api_key_async",
        AsyncMock(return_value=SecretStr("t")),
    )
    request = ModelCiRerunCommand(
        pr_number=1,
        repo="OmniNode-ai/omnimarket",
        run_id_github="5",
        correlation_id=uuid4(),
        run_id=uuid4(),
        total_prs=1,
    )
    for state in ("first", "second"):
        monkeypatch.setenv("ONEX_STATE_ROOT", str(tmp_path / state))
        handler = handler_ci_rerun.HandlerCiRerunEffect()
        assert (await handler.handle(request)).rerun_triggered

    # The re-run's own GET reads (OMN-28986) are not the subject: two runs send
    # two re-run POSTs, which is why a second run is not safe.
    assert [method for method, _ in sent if method == "POST"] == ["POST", "POST"]
    assert _idempotent_word("node_ci_rerun_effect") is False


def test_second_run_list_matches_the_tree() -> None:
    msgs = problems(scan(NODES), _entries(), FROZEN_NOT_CHECKED, NODES)
    assert msgs == [], "\n".join(msgs)


def test_second_run_all_writers_checked() -> None:
    checked = {entry["node"] for entry in _entries() if not entry.get("not_checked")}
    offenders = sorted(
        name
        for name, model in scan(NODES).items()
        if model.writes and name not in checked
    )
    assert offenders == [], f"second-run writers not checked: {', '.join(offenders)}"


def _plant(
    nodes_dir: Path, node: str, code: str = "", *, idempotent: bool = True
) -> None:
    folder = nodes_dir / node
    folder.mkdir(parents=True)
    (folder / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "node_type": "effect",
                "descriptor": {"idempotent": idempotent},
                "event_bus": {"subscribe_topics": ["onex.cmd.planted.v1"]},
            }
        ),
        encoding="utf-8",
    )
    (folder / "handler.py").write_text(code, encoding="utf-8")


# Spelled apart from WRITE_FUNCTIONS, so a name removed from that list turns this red.
PLANTED_WRITES: dict[str, str] = {
    "github_rerun_failed_jobs": "rerun_failed_jobs_request(repo, 1)",
    "github_cancel_run": "cancel_run_request(repo, 1)",
    "github_update_branch": "update_branch_request(repo, 1)",
    "github_create_pull_request": "create_pull_request_request(repo)",
    "github_edit_pull_request": "edit_pull_request_request(repo)",
    "github_issue_comment": "create_issue_comment_request(repo)",
    "github_review_reply": "create_review_comment_reply_request(repo)",
    "github_workflow_dispatch": "workflow_dispatch_request(repo)",
    "github_create_commit": "create_commit_request(repo)",
    "github_fast_forward_ref": "fast_forward_ref_request(repo)",
    "github_enable_auto_merge": "enable_auto_merge_request(pr)",
    "github_disable_auto_merge": "disable_auto_merge_request(pr)",
    "github_merge_at_head": "merge_at_head_request(pr)",
    "github_enqueue": "enqueue_request(pr, sha)",
    "github_dequeue": "dequeue_request(pr)",
    "github_mark_ready": "mark_ready_request(pr)",
    "github_convert_to_draft": "convert_to_draft_request(pr)",
    "gh_command_write": "run('gh pr merge 1')",
    "graphql_github_mutation": "Q = 'mutation { mergePullRequest }'",
    "linear_mutation": "Q = 'mutation { commentCreate }'",
    "slack_post": "URL = 'https://slack.com/api/chat.postMessage'",
    "raw_write_method": "Request(url, method='PATCH')",
    "positional_write_verb": 'send("PUT", url)',
    "http_client_write": "client.post(url)",
}


def test_second_run_list_finds_every_write_function(tmp_path: Path) -> None:
    assert set(PLANTED_WRITES) == set(WRITE_FUNCTIONS)
    for name, code in PLANTED_WRITES.items():
        _plant(tmp_path, f"node_{name}_effect", code)
    found = scan(tmp_path)
    for name in PLANTED_WRITES:
        assert name in found[f"node_{name}_effect"].writes


def test_second_run_list_refuses_a_new_node_without_an_entry(tmp_path: Path) -> None:
    _plant(tmp_path, "node_new_effect", "client.post(url)")
    msgs = problems(scan(tmp_path), [], frozenset(), tmp_path)
    assert len(msgs) == 1
    assert "node_new_effect" in msgs[0]
    assert "idempotent: false" in msgs[0]


def test_second_run_list_refuses_an_entry_that_no_longer_belongs(
    tmp_path: Path,
) -> None:
    _plant(tmp_path, "node_fixed_effect", "client.post(url)", idempotent=False)
    entry = {
        "node": "node_fixed_effect",
        "file": "handler.py",
        "code": "client.post(url)",
        "verdict": "reads",
        "why": "planted",
    }
    msgs = problems(scan(tmp_path), [entry], frozenset(), tmp_path)
    assert msgs == ["node_fixed_effect no longer belongs on the list: remove its entry"]


def test_second_run_list_refuses_one_more_not_checked(tmp_path: Path) -> None:
    _plant(tmp_path, "node_old_effect", "client.post(url)")
    _plant(tmp_path, "node_new_effect", "client.post(url)")
    entries = [
        {"node": "node_old_effect", "not_checked": True},
        {"node": "node_new_effect", "not_checked": True},
    ]
    msgs = problems(scan(tmp_path), entries, frozenset({"node_old_effect"}), tmp_path)
    assert len(msgs) == 1
    assert "node_new_effect may not be listed as not_checked" in msgs[0]


def test_second_run_list_refuses_a_line_of_code_that_is_gone(tmp_path: Path) -> None:
    _plant(tmp_path, "node_moved_effect", "client.post(url)")
    entry = {
        "node": "node_moved_effect",
        "file": "handler.py",
        "code": "client.get(url)",
        "verdict": "harmless",
        "why": "planted",
    }
    msgs = problems(scan(tmp_path), [entry], frozenset(), tmp_path)
    assert len(msgs) == 1
    assert "judge the node again" in msgs[0]


def test_second_run_list_has_none_unjudged() -> None:
    not_checked = sorted(
        entry["node"] for entry in _entries() if entry.get("not_checked")
    )
    assert not_checked == [], f"not judged: {', '.join(not_checked)}"
    assert frozenset() == FROZEN_NOT_CHECKED


@pytest.mark.parametrize(
    "code",
    [
        'self._json("POST", repository, "git/refs", body)',
        'self._send(\n    "PATCH",\n    path,\n)',
        'transport.call(url, "DELETE")',
    ],
)
def test_second_run_list_needs_an_entry_for_a_positional_write(
    tmp_path: Path, code: str
) -> None:
    _plant(tmp_path, "node_positional_effect", code)
    msgs = problems(scan(tmp_path), [], frozenset(), tmp_path)
    assert len(msgs) == 1
    assert "node_positional_effect" in msgs[0]


def test_second_run_list_positional_write_ignores_a_list_of_methods(
    tmp_path: Path,
) -> None:
    _plant(tmp_path, "node_methods_effect", 'app.route(methods=["GET", "POST"])')
    assert scan(tmp_path) == {}
