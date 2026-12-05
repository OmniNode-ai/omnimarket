# SPDX-FileCopyrightText: 2026 Andrey Zaynulin
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load the packaged review page and derive its script policy."""

import base64
import hashlib
import re
from importlib.resources import files


def load_page() -> tuple[str, str, str]:
    directory = files("omnimarket.nodes.node_agent_performance_review_form_effect.page")
    html = directory.joinpath("index.html").read_text(encoding="utf-8")
    css = directory.joinpath("styles.css").read_text(encoding="utf-8")
    scripts = re.findall(
        r"<script>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE
    )
    if len(scripts) != 1:
        raise ValueError("The review page must contain one inline script.")
    digest = hashlib.sha256(scripts[0].encode("utf-8")).digest()
    script_hash = base64.b64encode(digest).decode("ascii")
    csp = (
        f"default-src 'none'; script-src 'sha256-{script_hash}'; style-src 'self'; "
        "connect-src 'self'; img-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    )
    return html, css, csp
