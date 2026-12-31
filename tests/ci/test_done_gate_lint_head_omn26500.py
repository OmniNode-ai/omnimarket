"""CI tests for the OMN-26500 "done gate" lint evidence (AC3).

Loads ``contracts/OMN-26500.yaml``, locates the ``dod_evidence`` item with id
``dod-omn26500-ac3-lint-success``, and validates the ``check_value`` shell
string of its first check:

* Test 1 asserts the command pins the lint run to a literal 40-character
  lowercase-hex ``--head-sha`` value and never resolves it via ``rev-parse``.
* Test 2 extracts the ``| jq -e '<filter>'`` stage and runs it with ``jq -e``
  against representative GitHub check-run payloads, requiring exit code 0
  only for a completed check run whose conclusion is ``success``, and a
  non-zero exit code for failure conclusions or an empty ``check_runs`` list.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_CONTRACT_PATH: Final[Path] = _REPO_ROOT / "contracts" / "OMN-26500.yaml"
_EVIDENCE_ID: Final[str] = "dod-omn26500-ac3-lint-success"

_HEAD_SHA_PATTERN: Final[str] = r"--head-sha [0-9a-f]{40}"
_JQ_PART_PATTERN: Final[str] = r"\| jq -e '([^']+)'"


def _load_check_value() -> str:
    """Return the ``check_value`` shell string of the AC3 lint evidence item."""
    contract: Any = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    if not isinstance(contract, dict) or not isinstance(
        contract.get("dod_evidence"), list
    ):
        pytest.fail(f"{_CONTRACT_PATH} must contain a top-level 'dod_evidence' list")
    for item in contract["dod_evidence"]:
        if not isinstance(item, dict) or item.get("id") != _EVIDENCE_ID:
            continue
        checks: Any = item.get("checks")
        if (
            isinstance(checks, list)
            and len(checks) > 0
            and isinstance(checks[0], dict)
            and isinstance(checks[0].get("check_value"), str)
        ):
            return checks[0]["check_value"]
    pytest.fail(
        f"missing '{_EVIDENCE_ID}' evidence with a string checks[0].check_value in {_CONTRACT_PATH}"
    )


def _extract_jq_filter(check_value: str) -> str:
    """Extract the ``<filter>`` from the ``| jq -e '<filter>'`` part."""
    match: re.Match[str] | None = re.search(_JQ_PART_PATTERN, check_value)
    if match is None:
        pytest.fail(f"check_value has no `| jq -e '<filter>'` part: {check_value!r}")
    return match.group(1)


def test_head_sha_is_pinned_literal_and_not_rev_parse() -> None:
    """The lint command pins a literal 40-char hex head SHA without rev-parse."""
    check_value: str = _load_check_value()
    assert re.search(_HEAD_SHA_PATTERN, check_value) is not None, (
        f"check_value must contain '--head-sha ' followed by a 40-character "
        f"lowercase hex id: {check_value!r}"
    )
    assert "rev-parse" not in check_value, (
        f"check_value must not resolve the head SHA via rev-parse: {check_value!r}"
    )


@pytest.mark.parametrize(
    ("stdin_payload", "expect_success"),
    [
        pytest.param(
            '{"result":{"check_runs":[{"status":"completed","conclusion":"success"}]}}',
            True,
            id="success-conclusion-exits-zero",
        ),
        pytest.param(
            '{"result":{"check_runs":[{"status":"completed","conclusion":"failure"}]}}',
            False,
            id="failure-conclusion-exits-nonzero",
        ),
        pytest.param(
            '{"result":{"check_runs":[]}}',
            False,
            id="empty-check-runs-exits-nonzero",
        ),
    ],
)
def test_jq_filter_accepts_only_success_conclusion(
    stdin_payload: str,
    expect_success: bool,
) -> None:
    """``jq -e`` with the contract filter passes only for success conclusions."""
    check_value: str = _load_check_value()
    jq_filter: str = _extract_jq_filter(check_value)
    completed: subprocess.CompletedProcess[str] = subprocess.run(
        ["jq", "-e", jq_filter],
        input=stdin_payload,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if expect_success:
        assert completed.returncode == 0, (
            f"expected exit 0 for payload {stdin_payload!r}; "
            f"got {completed.returncode}: {completed.stderr}"
        )
    else:
        assert completed.returncode != 0, (
            f"expected non-zero exit for payload {stdin_payload!r}; "
            f"got {completed.returncode}: {completed.stdout}"
        )
