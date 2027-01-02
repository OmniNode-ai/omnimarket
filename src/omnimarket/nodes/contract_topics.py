"""Contract-derived event-bus topic and secrets helpers for node handlers."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from omnimarket.handlers.libyaml_loader import load_yaml_text


def contract_subscribe_topics(contract_path: Path) -> tuple[str, ...]:
    """Return subscribe topics declared by a node contract."""
    return _contract_topics(contract_path, "subscribe_topics")


def contract_publish_topics(contract_path: Path) -> tuple[str, ...]:
    """Return publish topics declared by a node contract."""
    return _contract_topics(contract_path, "publish_topics")


def contract_topic(contract_path: Path, section: str, suffix: str) -> str:
    """Return the one topic in ``event_bus.<section>`` that ends with ``suffix``.

    ``section`` is ``subscribe_topics`` or ``publish_topics``. A handler resolves
    each topic it names through this, so the topic string lives only in the node
    contract. Raises ``ValueError`` unless exactly one declared topic matches.
    """
    if section not in ("subscribe_topics", "publish_topics"):
        raise ValueError(f"unsupported event_bus section {section!r}")
    matches = [
        t for t in _contract_topics(contract_path, section) if t.endswith(suffix)
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{contract_path} must declare exactly one event_bus.{section} topic "
            f"ending {suffix!r}, found {len(matches)}"
        )
    return matches[0]


def contract_topic_of_payload(contract_path: Path, payload: type[object]) -> str:
    """Return the one subscribed topic whose ``subscribe_topic_metadata`` names ``payload`` as its schema.

    Raises ``ValueError`` unless exactly one topic carries it.
    """
    metadata = contract_section(contract_path, "event_bus", "subscribe_topic_metadata")
    entries = metadata if isinstance(metadata, dict) else {}
    matches = [
        str(topic)
        for topic, entry in entries.items()
        if str(entry["schema_ref"]).rpartition(".")[2] == payload.__name__
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{contract_path} must declare exactly one subscribed topic carrying "
            f"{payload.__name__}, found {len(matches)}"
        )
    return matches[0]


@lru_cache(maxsize=64)
def _read_contract(contract_path: Path, mtime_ns: int, size: int) -> Any:
    """Parse the contract once per file revision (path, mtime, size); an edited file is parsed again (OMN-27598)."""
    del mtime_ns, size  # the revision is the cache key
    return load_yaml_text(contract_path.read_text(encoding="utf-8"))


def contract_secret_ref(contract_path: Path, secret_name: str) -> str:
    """Return the declared secret ref-name for *secret_name* from the contract.

    The contract ``secrets`` block maps logical secret names to their
    ``ProtocolSecretStore`` reference (the env-var / Infisical key name used to
    look up the value).  For ONEX GitHub nodes the block looks like::

        secrets:
          GITHUB_TOKEN:
            description: "..."
            required: true

    The *ref-name* is the dict key itself (``GITHUB_TOKEN`` in the example above).
    The handler calls this at startup so the literal secret reference lives only
    in the contract, never as a bare string in source.

    Args:
        contract_path: Path to the node's ``contract.yaml``.
        secret_name: Logical name of the secret (key under ``secrets:``).

    Returns:
        The secret reference name (the store key), equal to *secret_name*
        by convention.  Fails fast if the contract does not declare the secret.

    Raises:
        ValueError: When the contract has no ``secrets`` block or does not
            declare *secret_name*.
    """
    stat = contract_path.stat()
    raw = _read_contract(contract_path, stat.st_mtime_ns, stat.st_size)
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")

    secrets_block = raw.get("secrets")
    if not isinstance(secrets_block, dict):
        raise ValueError(
            f"{contract_path} does not declare a 'secrets' block; "
            f"cannot resolve secret ref for {secret_name!r}."
        )
    if secret_name not in secrets_block:
        raise ValueError(
            f"{contract_path} 'secrets' block does not declare {secret_name!r}. "
            "Add the secret to the contract before using contract_secret_ref()."
        )
    # By convention the ref-name equals the key.
    return secret_name


def contract_section(contract_path: Path, *keys: str) -> object:
    """Return the value at ``keys`` (a top-level key, then nested keys) of a node contract.

    Raises ``ValueError`` when the contract is not a mapping or a key is absent,
    so a handler fails closed instead of substituting a code default.
    """
    node: object = load_yaml_text(contract_path.read_text(encoding="utf-8"))
    for depth, key in enumerate(keys):
        if not isinstance(node, dict) or key not in node:
            raise ValueError(
                f"{contract_path}: {'.'.join(keys[: depth + 1])} is missing"
            )
        node = node[key]
    return node


_NODES = Path(__file__).resolve().parent

# Codex adapter topic key -> (owning node, event_bus section, topic suffix).
_CODEX_TOPICS: dict[str, tuple[str, str, str]] = {
    "pattern_b_dispatch_command": (
        "node_pattern_b_broker",
        "publish_topics",
        ".pattern-b-dispatch.v1",
    ),
    "pattern_b_dispatch_completed": (
        "node_pattern_b_broker",
        "subscribe_topics",
        ".pattern-b-dispatch-completed.v1",
    ),
    "delegate_skill_command": (
        "node_delegate_skill_orchestrator",
        "subscribe_topics",
        ".delegate-skill.v1",
    ),
    "delegate_skill_completed": (
        "node_delegate_skill_orchestrator",
        "publish_topics",
        ".delegate-skill-completed.v1",
    ),
    "delegate_skill_failed": (
        "node_delegate_skill_orchestrator",
        "publish_topics",
        ".delegate-skill-failed.v1",
    ),
}


def codex_topic(key: str) -> str:
    """Return the Codex adapter topic ``key`` from its owning node's contract.

    The Pattern B dispatch pair comes from ``node_pattern_b_broker`` and the
    delegate-skill command and terminals from ``node_delegate_skill_orchestrator``,
    so no topic string lives in ``adapters/codex/topics.py``.
    """
    node, section, suffix = _CODEX_TOPICS[key]
    return contract_topic(_NODES / node / "contract.yaml", section, suffix)


def lab_alarm_delivery_requested_topic() -> str:
    """The command topic the lab alarm's delivery subscribes, from its contract (OMN-28236)."""
    return contract_topic(
        _NODES / "node_lab_alarm_deliver_effect" / "contract.yaml",
        "subscribe_topics",
        ".lab-alarm-delivery-requested.v1",
    )


def code_job_topic(role: str) -> str:
    """Return the code job ``planned``, ``ended`` or ``traced`` topic from its node's contract."""
    contract = _NODES / "node_delegated_code_edit_orchestrator" / "contract.yaml"
    return contract_topic(contract, "publish_topics", f".code-job-{role}.v1")


def _contract_topics(contract_path: Path, key: str) -> tuple[str, ...]:
    raw = load_yaml_text(contract_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{contract_path} must contain a mapping")

    event_bus = raw.get("event_bus")
    if not isinstance(event_bus, dict):
        raise ValueError(f"{contract_path} missing event_bus mapping")

    topics: Any = event_bus.get(key)
    if not isinstance(topics, list) or not all(isinstance(t, str) for t in topics):
        raise ValueError(f"{contract_path} event_bus.{key} must be a string list")
    return tuple(topics)


__all__ = [
    "code_job_topic",
    "codex_topic",
    "contract_publish_topics",
    "contract_secret_ref",
    "contract_section",
    "contract_subscribe_topics",
    "contract_topic",
    "contract_topic_of_payload",
    "lab_alarm_delivery_requested_topic",
]
