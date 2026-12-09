# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A mechanize start runs under a child ticket of its class's epic, never under the umbrella (OMN-19854).

The recorded case: the briefs of host-swapping, bus-binding-degraded, host-unreadable and
cause-ticket-unresolved all cited the umbrella OMN-17427, so the remote-lane runner refused each start and the
effect retried the same refused start on every emit. The ids below are invented fixtures of that shape.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from omnimarket.models.exception_queue import (
    ModelExceptionEmitRequest,
    ModelExceptionRow,
)
from omnimarket.nodes.node_exception_queue_effect import handler as exception_queue

pytestmark = pytest.mark.unit

UMBRELLA = exception_queue.TICKET


def _rows() -> list[dict[str, str]]:
    return [
        {
            "repo": "repo-a",
            "id": "i1",
            "key": "k1",
            "source": "s",
            "evidence": "e",
            "tried": "t",
            "proposed_fix": "p",
        }
    ]


def _runner(tmp_path: Path) -> Path:
    """A stand-in runner that records its argv and refuses an umbrella start as the real one does."""
    path = tmp_path / "runner.py"
    path.write_text(
        "import json, sys\n"
        "argv = sys.argv[1:]\n"
        f"open({str(tmp_path / 'argv.jsonl')!r}, 'a').write(json.dumps(argv) + '\\n')\n"
        f"if argv[argv.index('--ticket') + 1] == {UMBRELLA!r}:\n"
        "    print('umbrella-needs-ticket')\n"
        "    sys.exit(2)\n"
        "print('DETACHED lane=x')\n",
        encoding="utf-8",
    )
    return path


class _Minter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, title: str, description: str, parent: str) -> str:
        self.calls.append((title, description, parent))
        return f"OMN-9{len(self.calls)}"


def _request(
    tmp_path: Path, minter: _Minter | None, epic: str = "OMN-8000"
) -> ModelExceptionEmitRequest:
    return ModelExceptionEmitRequest(
        state_dir=tmp_path,
        row=ModelExceptionRow(
            cls="host-swapping",
            key="k1",
            source="s",
            evidence="e",
            tried="t",
            proposed_fix="p",
            ticket=UMBRELLA,
            repo="repo-a",
        ),
        now="2026-12-09T00:00:00Z",
        runner=_runner(tmp_path),
        parent="orchestrator-a",
        ticket_text="",
        epic=epic,
        ticket_minter=minter,
    )


def _started_ticket(tmp_path: Path) -> str:
    argv = json.loads((tmp_path / "argv.jsonl").read_text().splitlines()[-1])
    return argv[argv.index("--ticket") + 1]


def test_an_umbrella_ticket_brief_starts_under_a_minted_child_ticket(
    tmp_path: Path,
) -> None:
    minter = _Minter()
    result = exception_queue._mechanize(_request(tmp_path, minter), _rows())
    assert result == "sent:mechanize-host-swapping"
    assert [c[2] for c in minter.calls] == ["OMN-8000"]
    assert _started_ticket(tmp_path) == "OMN-91"
    brief = (tmp_path / "briefs" / "mechanize-host-swapping.md").read_text()
    assert "Ticket: OMN-91." in brief
    assert f"Ticket: {UMBRELLA}" not in brief
    record = json.loads((tmp_path / exception_queue.MECHANIZE_FILE).read_text())
    assert record["host-swapping"]["ticket"] == "OMN-91"
    assert sys.executable  # the runner ran under the interpreter the handler names


def test_a_class_with_a_recorded_child_ticket_reuses_it_after_an_unsent_start(
    tmp_path: Path,
) -> None:
    minter = _Minter()
    request = _request(tmp_path, minter)
    (tmp_path / exception_queue.MECHANIZE_FILE).write_text(
        json.dumps(
            {
                "host-swapping": {
                    "lane": "mechanize-host-swapping",
                    "at": "x",
                    "sent": False,
                    "detail": "no-runner",
                    "ticket": "OMN-77",
                }
            }
        )
    )
    exception_queue._mechanize(request, _rows())
    assert minter.calls == []
    assert _started_ticket(tmp_path) == "OMN-77"


def test_no_child_ticket_means_no_start_never_an_umbrella_start(tmp_path: Path) -> None:
    result = exception_queue._mechanize(_request(tmp_path, None), _rows())
    assert result.startswith("unsent:no-class-ticket")
    assert not (tmp_path / "argv.jsonl").exists()


def test_the_bus_minter_reads_the_ticket_id_from_the_create_terminal(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_exception_queue_effect.handlers.handler_class_ticket_mint import (
        HandlerClassTicketMint,
        MintRefusedError,
    )

    fake = tmp_path / "fake_onex.py"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "assert sys.argv[1:3] == ['ticket', 'create'] and '--parent' in sys.argv\n"
        "print(json.dumps({'payload': {'result': {'ticket_id': 'OMN-9123'}}}))\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    assert HandlerClassTicketMint(str(fake))("t", "d", "OMN-8000") == "OMN-9123"
    broken = tmp_path / "broken_onex.py"
    broken.write_text("#!/usr/bin/env python3\nprint('{}')\n", encoding="utf-8")
    broken.chmod(0o755)
    with pytest.raises(MintRefusedError):
        HandlerClassTicketMint(str(broken))("t", "d", "OMN-8000")
