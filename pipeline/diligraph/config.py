"""Shared settings. Nothing secret lives here; secrets come from the environment."""
from __future__ import annotations

import os

PRODUCT = "Diligently"           # the visible product name; change it here only
CLIENT_NAME = "Diligentic-pipeline/0.1"

# Hard limits the build checks before it publishes.
MAX_STATIC_FILES = 19_000          # Cloudflare free tier allows 20,000 per Worker
MAX_ROWS_PER_RUNTIME_QUERY = 10

# Match grades shown publicly.
PAGE_GRADES = ("A", "B")           # shown on a company page
LABELLED_GRADES = ("C",)           # shown under "possible matches"


def user_agent(require_contact: bool = False) -> str:
    """User-Agent for outbound requests.

    SEC EDGAR requires automated clients to declare a contact address. It is read
    from SEC_CONTACT_EMAIL so that it never has to be committed to the repository.
    """
    contact = os.environ.get("SEC_CONTACT_EMAIL", "").strip()
    if contact:
        return f"{CLIENT_NAME} {contact}"
    if require_contact:
        raise RuntimeError("SEC_CONTACT_EMAIL is not set; SEC requests need a declared contact")
    return CLIENT_NAME
