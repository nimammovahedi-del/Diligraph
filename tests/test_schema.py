import re
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import config, db  # noqa: E402


class SchemaTests(unittest.TestCase):
    def test_build_schema_loads_and_enforces_foreign_keys(self):
        con = db.create()
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        for needed in ("entity", "entity_identifier", "ownership_link", "family", "record",
                       "record_match", "dossier", "dossier_sentence", "change_event", "source"):
            self.assertIn(needed, tables)
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("insert into entity_identifier(scheme,value,entity_id,source_id) values('cik','1','nope','nope')")

    def test_ownership_link_rejects_self_parent(self):
        con = db.create()
        con.execute("insert into source values('s','S','P','https://example.gov','public domain','bulk','daily',null,null,null,null)")
        con.execute("insert into entity(entity_id,legal_name,name_norm,created_at,updated_at) values('de_a','A','A','t','t')")
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("insert into ownership_link(child_id,parent_id,link_kind,source_id,confidence) values('de_a','de_a','direct_parent','s',1)")

    def test_every_record_needs_an_official_url(self):
        con = db.create()
        con.execute("insert into source values('s','S','P','https://example.gov','public domain','bulk','daily',null,null,null,null)")
        with self.assertRaises(sqlite3.IntegrityError):
            con.execute("insert into record(record_id,source_id,native_id,record_type,name_as_written,first_seen_at,updated_at) "
                        "values('s:1','s','1','enforcement','ACME','t','t')")

    def test_runtime_schema_loads(self):
        con = sqlite3.connect(":memory:")
        con.executescript(db.RUNTIME_SCHEMA.read_text())
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        self.assertEqual(tables, {"api_key", "webhook_subscription", "usage_counter"})

    def test_stable_ids(self):
        first = db.stable_id("de", "cik", "0000072971")
        self.assertEqual(first, db.stable_id("de", "cik", "0000072971"))
        self.assertNotEqual(first, db.stable_id("de", "cik", "0000012927"))
        self.assertRegex(first, r"^de_[0-9a-hjkmnp-tv-z]{10}$")

    def test_user_agent_never_hardcodes_a_contact(self):
        source = (Path(config.__file__)).read_text()
        self.assertIsNone(re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", source))


if __name__ == "__main__":
    unittest.main()
