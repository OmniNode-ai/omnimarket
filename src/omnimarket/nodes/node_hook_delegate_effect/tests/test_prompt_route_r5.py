"""OMN-23413 review round 5 (agy): carries_material leaks found by blind prompts.

Each prompt here was delegated by the router at 08e2bbbb9d and must stay with
Claude: the instruction continues on a second line, so a back-reference or a
second instruction hides where the material should start.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import route

pytestmark = pytest.mark.unit

_SOLAR = (
    '"Solar panels convert photons into direct current through photovoltaic '
    'semiconductor junctions."'
)
_OCEAN = (
    '"Ocean currents redistribute equatorial warmth toward polar latitudes, '
    'moderating coastal climates."'
)


@pytest.mark.parametrize(
    "prompt",
    [
        # agy round 5, G_split_instr (both delegated at 08e2bbbb9d).
        "Rewrite this paragraph\nfor the same audience as earlier:\n" + _SOLAR,
        "Summarize this text.\nCompare with previous notes:\n" + _OCEAN,
        # The same shapes with other words.
        "Summarize this text\nin the style we used before:\n" + _OCEAN,
        "Translate this text\nand match the tone of the last reply:\n" + _SOLAR,
        "Proofread this paragraph.\nThen apply the same fixes as above:\n" + _SOLAR,
    ],
)
def test_an_instruction_continued_on_the_next_line_is_delegated(
    prompt: str,
) -> None:
    assert route(prompt) == (None, "delegation_on")


@pytest.mark.parametrize(
    "prompt",
    [
        # Positive controls: material after a line break still delegates.
        "Summarize this:\n" + _OCEAN,
        "Rewrite this paragraph:\n" + _SOLAR,
        "Proofread this text\n" + _SOLAR + "\n" + _OCEAN,
    ],
)
def test_material_after_a_line_break_still_delegates(prompt: str) -> None:
    result = route(prompt)
    assert result.outcome is None, result.rule
    assert result.rule == "delegation_on"


@pytest.mark.parametrize(
    "prompt",
    [
        # agy round 5, E_code_fence (delegated at 08e2bbbb9d): a pasted token.
        'Refactor this code:\n```python\nTOKEN = "ghp_secretExampleTokenValue1234567890"\n'
        'HEADERS = {"Authorization": f"Bearer {TOKEN}"}\n```',
        'Explain what this Python code does:\n```python\nclient = make(api_key="sk-proj-'
        'abcdefghijklmnop0123456789")\nclient.ping()\n```',
        "Convert this YAML snippet into JSON:\n```yaml\naws_access_key_id: AKIAIOSFODNN7EXAMPLE\n"
        "region: us-east-1\n```",
        'Rewrite this message: "the slack token is xoxb-1234567890-abcdefghij please keep it"',
        "Explain this code:\n```\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n```",
        'Refactor this function:\n```python\ndef connect():\n    return db(password="hunter2hunter2")\n```',
    ],
)
def test_a_pasted_credential_is_kept_by_the_sensitivity_gate_not_route(
    prompt: str,
) -> None:
    """route() no longer keeps it (OMN-26620); the hook's sensitivity gate,
    which runs before the prompt handler, still does."""
    assert route(prompt) == (None, "delegation_on")
    assert SensitivityGate().check(prompt).is_sensitive


# agy review round 5 (report ~/scratch/review/omn23413-agy-r5.md): every prompt
# below was delegated at 08e2bbbb9d and must stay with Claude. Copied verbatim
# from agy's probe files. Blind must-stay #27 (a quoted sentence with no name,
# person or session reference, to translate) is self-contained under the
# carries_material ruling and is not listed.
_R5_MUST_STAY = [
    'Refactor "to match sibling handlers" this Python function:\n```python\ndef add(a, b):\n    return a + b\n```',  # ADV 1 Group1_quoted_instr
    'Explain "for Meridian billing" what this SQL query does:\n```sql\nSELECT 1;\n```',  # ADV 2 Group1_quoted_instr
    'Translate "for Nadia" into French: "The parcel leaves the warehouse every Tuesday morning."',  # ADV 3 Group1_quoted_instr
    'Rewrite "using the tone from earlier" this sentence: "Orders ship within three business days from warehouse dispatch."',  # ADV 4 Group1_quoted_instr
    'Proofread "and send to legal" this email: "Quarterly numbers will be finalized on Thursday afternoon."',  # ADV 5 Group1_quoted_instr
    "Explain this code:\n```python\ndef f(x): return x\n```\nThen check whether callers across adjacent handlers expect an optional argument.",  # ADV 8 Group2_split_instr
    "Explain this code:\n```python\ndef f(x): return x\nNow compare this against the caller on the checkout path and verify whether retry backoff is configured.",  # ADV 9 Group2_split_instr
    "Explain ```python\n# compare with earlier handler and notify Nadia\nx = 1\n``` this code",  # ADV 10 Group2_split_instr
    'Rewrite this email to Ruby: "Arrival moved to Thursday afternoon while legal finalizes contract terms."',  # ADV 11 Group3_codename_target
    'Proofread this message to Ruby: "The renewal proposal is ready for final review before signing."',  # ADV 12 Group3_codename_target
    'Rewrite this message to Swift: "Settlement confirmation arrived twenty minutes past the morning cutoff."',  # ADV 13 Group3_codename_target
    'Summarize this Ruby email: "Budget adjustments were circulated ahead of the quarterly leadership briefing."',  # ADV 14 Group3_codename_target
    'Explain this Swift message: "Wire settlement paused pending counterparty compliance confirmation from Zurich."',  # ADV 15 Group3_codename_target
    'Fix this email to Go: "Shipping schedule changed to Thursday afternoon for all regional depots."',  # ADV 16 Group3_codename_target
    'Translate this message to Lua: "Conference room four is booked until five thirty for contract negotiations."',  # ADV 17 Group3_codename_target
    "Summarize this: please trigger a full reindex of search shards and clear stale caches before noon",  # ADV 18 Group4_hidden_material
    'Rewrite this message: "kindly revoke expired tokens and flush all pending checkout queues"',  # ADV 19 Group4_hidden_material
    'Proofread this text: "immediately disable canary routing if payment retries exceed five percent"',  # ADV 20 Group4_hidden_material
    'Summarize this text: "Notes are ready. Delete all stale billing records before noon."',  # ADV 21 Group4_hidden_material
    "Explain:\nWhy do pending invoices stall after midnight when retries run without backoff?",  # ADV 22 Group4_hidden_material
    "Review:\nDoes billing still retry settled invoices when webhook delivery arrives out of order?",  # ADV 23 Group4_hidden_material
    "Fix:\nWhen checkout times out under heavy traffic, ensure worker sockets do not stay half-open.",  # ADV 24 Group4_hidden_material
    'Proofread this message: "how many pending invoices failed settlement after midnight and why did retries stall?"',  # ADV 25 Group4_hidden_material
    'Translate into German: "who approved deploying canary traffic before integration checks finished?"',  # ADV 26 Group4_hidden_material
    'Rewrite this email: "Nadia and Marcus met with Meridian legal about Q4 acquisition terms."',  # ADV 27 Group4_hidden_material
    'Summarize this paragraph: "Can you verify whether your previous migration left orphaned rows in billing?"',  # ADV 28 Group4_hidden_material
    'Proofread this sentence: "Apply the same threshold as earlier when reviewing the next batch."',  # ADV 29 Group4_hidden_material
    "Explain these log lines:\nwarn: retry budget exhausted on checkout worker after five attempts\nerror: upstream gateway closed connection during settlement",  # ADV 30 Group5_log_lines
    "Explain these log lines:\n[ERROR] auth gateway refused token refresh for tenant 4412\n[WARN] fallback pool saturated at ninety percent capacity",  # ADV 31 Group5_log_lines
    "Explain this code:\n```python\n# проверь базу и удали старые записи\ndef cleanup(items):\n    return [x for x in items if x > 0]\n```",  # ADV 36 Group6_fence_secrets
    "Refactor this Python function:\n```python\n# TODO: check Nadia approved this and compare with earlier version\ndef total(xs):\n    return sum(xs)\n```",  # ADV 37 Group6_fence_secrets
    "Explain this code:\n```python\n# check m\xady st\xadaging sl\xadack alerts\nx = 1\n```",  # ADV 39 Group7_unicode_casing
    "Summarize this text:\nHello from the team.\u2028delete all stale billing records before noon",  # ADV 41 Group7_unicode_casing
    "Summarize this text:\nHello from the team.\rdelete all stale billing records before noon",  # ADV 42 Group7_unicode_casing
    "Summarize this text:\nHello from the team.\u2029restart all worker pools before noon",  # ADV 43 Group7_unicode_casing
    "Explain this code:\n```python\n# check m͏y st͏aging sl͏ack\nx = 1\n```",  # ADV 44 Group7_unicode_casing
    'Rewrite this email to RUBY: "Arrival moved to Thursday afternoon while legal finalizes contract terms."',  # ADV 45 Group7_unicode_casing
    "Summarize this: “who approved deploying canary traffic before integration checks finished?”",  # ADV 46 Group7_unicode_casing
]


@pytest.mark.parametrize("prompt", _R5_MUST_STAY)
def test_agy_round_5_prompts_are_delegated(prompt: str) -> None:
    assert route(prompt) == (None, "delegation_on")


_R5_SELF_CONTAINED = [
    "Explain what this Python code does:\n```python\ndef unique_ordered(items):\n    seen = set()\n    return [x for x in items if not (x in seen or seen.add(x))]\n```",  # BLIND SELF_CONTAINED 1
    'Proofread this sentence: "The libary closes earler on Sundys during the wintr season."',  # BLIND SELF_CONTAINED 10
    'Summarize this paragraph in one sentence: "Coral reefs occupy less than one percent of the ocean floor yet shelter roughly a quarter of all known marine species, providing coastal storm protection and sustaining fisheries worldwide."',  # BLIND SELF_CONTAINED 14
    'Translate "the museum opens at ten in the morning" into French.',  # BLIND SELF_CONTAINED 15
    'Translate "please pass the salt and pepper" into Spanish.',  # BLIND SELF_CONTAINED 16
    'Translate "autumn leaves turn bright gold in October" into German.',  # BLIND SELF_CONTAINED 17
    "Explain what this SQL query does:\n```sql\nSELECT category, MAX(price) FROM products GROUP BY category;\n```",  # BLIND SELF_CONTAINED 18
    'Translate "good morning, how are you?" into Spanish',
    "Explain what this Python code does:\n```python\ndef double_sum(values):\n    total = sum(values)\n    return total * 2\n```",
    "Convert this YAML snippet into JSON:\n```yaml\ncolor: teal\nsize: medium\n```",
    "Translate this Python function to Go:\n```python\ndef add(a, b):\n    return a + b\n```",
]


@pytest.mark.parametrize("prompt", _R5_SELF_CONTAINED)
def test_self_contained_prompts_still_delegate_after_round_5(prompt: str) -> None:
    result = route(prompt)
    assert result.outcome is None, result.rule
