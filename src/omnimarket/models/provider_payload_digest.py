"""Digest of the exact JSON a provider call sends (shared by the trial and the effect)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def provider_payload_sha256(payload: Mapping[str, object]) -> str:
    """Hash all provider-bound JSON, preserving nulls and order within lists."""
    raw = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode()).hexdigest()
