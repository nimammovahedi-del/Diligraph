"""Small in-memory fixtures for the resolve / match / families tests.

Rows are written the way the collectors write them: GLEIF entities carry an ``lei``
identifier from ``gleif_lei`` and ids ``stable_id("de", "lei", ...)``; SEC entities a ``cik``
identifier from ``sec_edgar`` and ids ``stable_id("de", "cik", ...)``; every entity has its
legal name in entity_name; ECHO records have defendants then facilities.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db, normalize  # noqa: E402

NOW = "2026-11-28T00:00:00Z"
SOURCES = ("gleif_lei", "gleif_rr", "sec_edgar", "epa_echo_cases")


def new_db():
    con = db.create()
    for s in SOURCES:
        con.execute("INSERT INTO source (source_id, name, publisher, home_url, licence, access, refresh_cadence) "
                    "VALUES (?,?,?,?,?,?,?)", (s, s, "p", "https://example.gov", "public domain", "bulk", "daily"))
    return con


def _entity(con, entity_id, name, *, kind="company", jurisdiction=None, hq_state=None, hq_city=None,
            hq_postal=None, status="active"):
    con.execute("INSERT INTO entity (entity_id, legal_name, name_norm, entity_kind, jurisdiction, hq_state, hq_city,"
                " hq_postal, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (entity_id, name, normalize.name_key(name), kind, jurisdiction, hq_state, hq_city, hq_postal,
                 status, NOW, NOW))


def name(con, entity_id, text, kind="legal", source="sec_edgar", valid_from=None, valid_to=None):
    con.execute("INSERT INTO entity_name (entity_id, name, name_norm, name_kind, valid_from, valid_to, source_id) "
                "VALUES (?,?,?,?,?,?,?)", (entity_id, text, normalize.name_key(text), kind, valid_from, valid_to, source))


def gleif(con, lei, legal, **kw):
    eid = db.stable_id("de", "lei", lei)
    _entity(con, eid, legal, **kw)
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('lei',?,?,'gleif_lei')",
                (lei, eid))
    name(con, eid, legal, source="gleif_lei")
    return eid


def sec(con, cik, legal, *, lei=None, formers=(), **kw):
    cik = f"{int(cik):010d}"
    eid = db.stable_id("de", "cik", cik)
    _entity(con, eid, legal, **kw)
    con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) VALUES ('cik',?,?,'sec_edgar')",
                (cik, eid))
    if lei:
        con.execute("INSERT INTO entity_identifier (scheme, value, entity_id, source_id) "
                    "VALUES ('lei',?,?,'sec_edgar')", (lei, eid))
    name(con, eid, legal)
    for text, start, end in formers:
        name(con, eid, text, "former", valid_from=start, valid_to=end)
    return eid


def link(con, child, parent, kind="direct_parent", start=None, end=None, confidence=0.95):
    con.execute("INSERT INTO ownership_link (child_id, parent_id, link_kind, start_date, end_date, date_precision,"
                " source_id, confidence) VALUES (?,?,?,?,?,'day','gleif_rr',?)",
                (child, parent, kind, start, end, confidence))


def case(con, aid, defendants, facilities=(), *, event_date="2015-06-01", amount=None, withdrawn=None,
         respondent=False):
    """defendants: names; facilities: (name, city, state, zip). Returns record_id."""
    rid = f"epa_echo_cases:{aid}"
    title = defendants[0] if defendants else "CASE"
    con.execute("INSERT INTO record (record_id, source_id, native_id, record_type, title, event_date, amount_usd,"
                " amount_kind, name_as_written, official_url, first_seen_at, updated_at, withdrawn_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (rid, "epa_echo_cases", str(aid), "enforcement", title, event_date, amount,
                 "penalty" if amount else None, title, f"https://echo.epa.gov/enforcement-case-report?id={aid}",
                 NOW, NOW, withdrawn))
    seq = 0
    for d in defendants:
        con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm,"
                    " identifiers_json) VALUES (?,?,?,?,?,?)",
                    (rid, seq, "respondent" if respondent else "defendant", d, normalize.name_key(d),
                     '{"named_in_complaint":"Y","named_in_settlement":""}'))
        seq += 1
    for fname, city, state, postal in facilities:
        con.execute("INSERT INTO record_party (record_id, party_seq, role, name_as_written, name_norm, addr_city,"
                    " addr_state, addr_postal, identifiers_json) VALUES (?,?,?,?,?,?,?,?,?)",
                    (rid, seq, "facility", fname, normalize.name_key(fname), city, state, postal,
                     '{"frs":"1100999000%02d"}' % seq))
        seq += 1
    return rid


def snapshot(con, tables=("entity", "record_match", "family", "family_member")):
    return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1, 2, 3")] for t in tables}
