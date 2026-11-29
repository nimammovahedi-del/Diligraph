import csv
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph import db  # noqa: E402
from diligraph.sources import _register, form5500  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "form5500" / "F_5500_2023_Latest.csv"


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


class Form5500Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)

    def rows(self):
        with open(FIXTURE, newline="") as fh:
            return list(csv.reader(fh))

    def write(self, rows, name="F_5500.csv"):
        path = self.tmp / name
        with open(path, "w", newline="") as fh:
            csv.writer(fh).writerows(rows)
        return path

    def entity(self, legal_prefix):
        return self.con.execute("SELECT * FROM entity WHERE legal_name LIKE ?", (legal_prefix + "%",)).fetchall()

    def test_one_entity_per_sponsor_ein_latest_filing_wins(self):
        stats = form5500.load(self.con, {"form5500": FIXTURE})
        self.assertEqual(stats["rows_read"], 45)
        (lisk,) = self.entity("G.W. LISK")          # four filings, one sponsor
        self.assertEqual(lisk["entity_id"], db.stable_id("de", "f5500_ein", "160771409"))
        self.assertEqual((lisk["hq_city"], lisk["hq_state"], lisk["hq_postal"], lisk["naics"]),
                         ("CLIFTON SPRINGS", "NY", "14432", "335900"))
        self.assertEqual((lisk["entity_kind"], lisk["status"], lisk["name_norm"]), ("company", "active", "GW LISK"))
        (hilmar,) = self.entity("HILMAR")            # the 2022 filing (TURLOCK) is older
        self.assertEqual(hilmar["hq_city"], "HILMAR")
        ident = self.con.execute("SELECT scheme, value, source_id FROM entity_identifier WHERE entity_id = ?",
                                 (lisk["entity_id"],)).fetchall()
        self.assertEqual([tuple(r) for r in ident], [("ein", "160771409", "dol_form5500")])
        self.assertEqual(stats["entities"], self.con.execute("SELECT count(*) FROM entity").fetchone()[0])
        self.assertEqual(stats["sponsor_eins"], 37)

    def test_location_address_is_preferred_over_mailing(self):
        form5500.load(self.con, {"form5500": FIXTURE})
        (aspire,) = self.entity("SOUTHERN OREGON ASPIRE")
        self.assertEqual((aspire["hq_city"], aspire["hq_state"]), ("GRANTS PASS", "OR"))
        self.assertEqual(aspire["hq_postal"], "975261363")   # the mailing ZIP: the location row has none

    def test_persons_boards_and_dfes_are_skipped_and_never_stored(self):
        stats = form5500.load(self.con, {"form5500": FIXTURE})
        skipped = stats["skipped"]
        self.assertEqual(skipped["professional_designation"], 1)     # ZZTEST JOHN SMITH DDS PC
        self.assertEqual(skipped["estate_or_trustee"], 1)
        self.assertEqual(skipped["multiemployer_plan"], 1)
        self.assertEqual(skipped["direct_filing_entity"], 1)
        self.assertEqual(skipped["ein_missing"], 1)
        self.assertEqual(skipped["no_organisation_word"], 1)         # COMMON GOOD
        self.assertNotIn("ZZTEST", everything(self.con))
        self.assertNotIn("professional_designation", stats["skipped_examples"])

    def test_dba_is_a_trading_name(self):
        rows = self.rows()
        ix = {n: i for i, n in enumerate(rows[0])}
        for r in rows[1:]:
            if r[ix["SPONSOR_DFE_NAME"]] == "TRISTAR TRANSPORT":
                r[ix["SPONS_DFE_DBA_NAME"]] = "TRISTAR FREIGHT LINES"
        form5500.load(self.con, {"form5500": self.write(rows)})
        names = self.con.execute("SELECT n.name, n.name_norm, n.name_kind, n.source_id FROM entity_name n JOIN entity e "
                                 "USING (entity_id) WHERE e.legal_name = 'TRISTAR TRANSPORT' ORDER BY 3").fetchall()
        self.assertEqual([tuple(n) for n in names], [
            ("TRISTAR TRANSPORT", "TRISTAR TRANSPORT", "legal", "dol_form5500"),
            ("TRISTAR FREIGHT LINES", "TRISTAR FREIGHT LINES", "trading", "dol_form5500")])

    def test_zip_input_and_rerun_is_identical(self):
        zpath = self.tmp / "F_5500_2023_Latest.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(FIXTURE, "f_5500_2023_latest.csv")
        first = form5500.load(self.con, {"form5500": zpath})
        snap = [tuple(r) for r in self.con.execute("SELECT * FROM entity ORDER BY entity_id")]
        again = form5500.load(self.con, {"form5500": zpath})
        self.assertEqual(first["entities"], again["entities"])
        self.assertEqual(set(again["changes"].values()), {0})
        self.assertEqual(snap, [tuple(r) for r in self.con.execute("SELECT * FROM entity ORDER BY entity_id")])

    def test_merge_set_by_resolve_survives_a_reload(self):
        form5500.load(self.con, {"form5500": FIXTURE})
        (lisk,) = self.entity("G.W. LISK")
        (other,) = self.entity("DISPLAY PACK")
        self.con.execute("UPDATE entity SET status = 'merged', merged_into = ? WHERE entity_id = ?",
                         (other["entity_id"], lisk["entity_id"]))
        form5500.load(self.con, {"form5500": FIXTURE})
        (lisk,) = self.entity("G.W. LISK")
        self.assertEqual((lisk["status"], lisk["merged_into"]), ("merged", other["entity_id"]))

    def test_short_form_is_read_only_with_known_columns(self):
        unknown = self.write([["ACK_ID", "SOMETHING"], ["1", "x"]], "sf_unknown.csv")
        stats = form5500.load(self.con, {"form5500": FIXTURE, "short_form": unknown})
        self.assertTrue(stats["short_form"].startswith("columns not recognised"))
        cols = form5500.COLUMNS["short_form"]
        header = [cols[k] for k in ("ack", "tax_prd", "name", "ein", "mail_city", "mail_state", "mail_zip")]
        sf = self.write([header, ["A1", "2023-12-31", "QUILLAN BRAKE WORKS LLC", "990000099", "TOLEDO", "OH", "43604"],
                         ["A2", "2023-12-31", "MARY JONES", "990000098", "TOLEDO", "OH", "43604"]], "sf.csv")
        stats = form5500.load(self.con, {"form5500": FIXTURE, "short_form": sf})
        self.assertEqual(stats["short_form"], "loaded")
        (q,) = self.entity("QUILLAN")
        self.assertEqual((q["hq_city"], q["hq_state"]), ("TOLEDO", "OH"))
        self.assertEqual(self.entity("MARY JONES"), [])

    def test_fetch_tolerates_a_missing_short_form_only(self):
        def fake(url, dest, **kw):
            if "_SF_" in url:
                raise RuntimeError("download failed: HTTP 404")
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"x")
            return {}
        with mock.patch.object(form5500.http, "download", side_effect=fake):
            self.assertEqual(set(form5500.fetch(self.tmp)), {"form5500"})

        def fail(url, dest, **kw):
            raise RuntimeError("download failed: HTTP 503")
        with mock.patch.object(form5500.http, "download", side_effect=fail):
            with self.assertRaises(RuntimeError):
                form5500.fetch(self.tmp)
        self.assertEqual(form5500.urls()["form5500"],
                         "https://www.askebsa.dol.gov/FOIA%20Files/2023/Latest/F_5500_2023_Latest.zip")


class PersonTestTests(unittest.TestCase):
    def test_register_person_test(self):
        for name in ("JOHN SMITH DDS", "JOHN SMITH DDS PC", "ESTATE OF MARY JONES", "ROBERT JONES TR",
                     "SMITH, JOHN", "DR JOHN SMITH LLC", "JOHN SMITH MINISTRIES", "LINDA K HILL"):
            self.assertIsNotNone(_register.person_reason(name), name)
        for name in ("G.W. LISK COMPANY, INC.", "UNIVERSITY OF TEXAS MD ANDERSON CANCER CENTER",
                     "BANGOR SYMPHONY ORCHESTRA", "HILMAR CHEESE COMPANY, INC", "WEST PHOENIX PEDIATRICS, PLC",
                     "ST GEORGE CATHEDRAL", "JOHN A SMITH INC"):
            self.assertIsNone(_register.person_reason(name), name)

    def test_ein_shapes(self):
        self.assertEqual(_register.ein("16-0771409"), ("160771409", None))
        self.assertEqual(_register.ein("000000000")[1], "ein_all_zeros")
        self.assertEqual(_register.ein("12345678")[1], "ein_malformed")
        self.assertEqual(_register.ein("")[1], "ein_missing")


if __name__ == "__main__":
    unittest.main()
