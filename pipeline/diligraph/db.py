"""Build-database helpers."""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "db" / "schema.sql"
RUNTIME_SCHEMA = ROOT / "db" / "runtime-d1.sql"

_B32 = "0123456789abcdefghjkmnpqrstvwxyz"   # Crockford base32, no i l o u


def connect(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def create(path: str | Path = ":memory:") -> sqlite3.Connection:
    con = connect(path)
    con.executescript(SCHEMA.read_text())
    return con


def stable_id(prefix: str, scheme: str, value: str) -> str:
    """Deterministic id from the identifier an entity was first created from, so a
    rebuild from scratch gives every entity the same id and public URLs never move.

    stable_id("de", "cik", "0000072971")
    'de_' followed by 10 characters
    """
    digest = hashlib.sha256(f"{scheme}:{value}".encode()).digest()
    number = int.from_bytes(digest[:8], "big")
    chars = []
    for _ in range(10):
        number, rem = divmod(number, 32)
        chars.append(_B32[rem])
    return f"{prefix}_{''.join(chars)}"
