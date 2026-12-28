# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How the keys of known providers look (OMN-26620 AC104).

One list for the check of a prompt and for the cleaning of error text. Each shape is
narrow enough that a name in code (``hf_transformersbackend``) is not taken for a key,
and every repetition is bounded: the prompt may be long and written by anybody.
"""

from __future__ import annotations

import re
from typing import Final

_SHAPES: Final = (
    # Model providers: Groq, Perplexity, Replicate, xAI, NVIDIA, Google, Hopscotch,
    # Fireworks, Hugging Face, Z.AI.
    r"(?:gsk_|pplx-|r8_|xai-)[A-Za-z0-9]{20,}",
    r"nvapi-[\w-]{16,}",
    r"AQ\.(?=[\w-]{0,80}\d)[\w-]{20,}",
    r"ub_live_(?=[\w-]{0,80}\d)[\w-]{8,}",
    r"fw_(?=[A-Za-z0-9]{0,80}\d)[A-Za-z0-9]{16,}",
    r"hf_(?=[a-z0-9]{0,80}[A-Z])[A-Za-z0-9]{20,}",
    r"[0-9a-f]{32}\.(?=[A-Za-z0-9]{0,40}\d)(?=[A-Za-z0-9]{0,40}[A-Z])[A-Za-z0-9]{8,}",
    # Code, packages and clouds: GitLab, npm, PyPI, Docker, AWS (temporary), Google
    # login, DigitalOcean, Databricks, Vault, Supabase.
    r"glpat-[\w-]{20,}",
    r"npm_[A-Za-z0-9]{30,}",
    r"pypi-AgE[\w-]{20,}",
    r"dckr_pat_[\w-]{20,}",
    r"ASIA[A-Z0-9]{16}",
    r"ya29\.[\w-]{20,}",
    r"do[opr]_v1_[0-9a-f]{40,}",
    r"dapi[0-9a-f]{32}",
    r"hvs\.[\w-]{20,}",
    r"sbp_[0-9a-f]{40}",
    # Payment, mail and messages: Stripe, SendGrid, Twilio, Shopify, Telegram, Slack,
    # Discord, Linear, Notion.
    r"[rs]k_(?:live|test)_(?=[A-Za-z]{0,80}\d)[A-Za-z0-9]{10,}",
    r"whsec_[A-Za-z0-9+/]{20,}",
    r"SG\.[\w-]{16,80}\.[\w-]{16,}",
    r"SK[0-9a-f]{32}",
    r"shp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}",
    r"\d{8,10}:AA[\w-]{30,}",
    r"xapp-\d-[\w-]{20,}",
    r"hooks\.slack\.com/services/\w{1,20}/\w{1,20}/\w{16,}",
    r"discord(?:app)?\.com/api/webhooks/\d{1,24}/[\w-]{20,}",
    r"lin_api_[A-Za-z0-9]{30,}",
    r"ntn_[A-Za-z0-9]{40,}",
    # A signed login token.
    r"eyJ[\w-]{10,2000}\.[\w-]{10,8000}\.[\w-]{10,}",
)
#: The source of the pattern, for a caller that joins it with others.
KEY_SHAPES_SOURCE: Final = r"(?<![A-Za-z0-9_])(?:" + "|".join(_SHAPES) + ")"
KEY_SHAPES: Final = re.compile(KEY_SHAPES_SOURCE, re.ASCII)

__all__ = ["KEY_SHAPES", "KEY_SHAPES_SOURCE"]
