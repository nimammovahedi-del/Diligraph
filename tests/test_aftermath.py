import gzip
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from entity_fixture import gleif, new_db  # noqa: E402

from diligraph import build, db, families, http, match, resolve  # noqa: E402
from diligraph.sources import aftermath  # noqa: E402

PERSON_NAMES = ("Quill Ambersley", "Orrin Vale", "Mara Tesk")
GENERATED = "2026-11-27T00:00:00Z"
BASE = "https://aftermath.example.test"


def respondent(name, role="respondent", state=None, address=None, **ids):
    return {"name_as_written": name, "role": role, "state": state, "address": address,
            "identifiers": {"cik": ids.get("cik"), "lei": ids.get("lei"), "uei": ids.get("uei")}}


def line(order_id, clause, status, *, respondents, proposed=False, category="prohibition", due=None,
         record_type="order", title=None, date="2024-03-01", order_url="auto", confidence=0.9):
    slug = order_id.removeprefix("ftc-")
    return {
        "id": f"{order_id}#{clause}", "record_type": record_type, "order_id": order_id, "agency": "FTC",
        "order_title": title or f"{slug.title()} Corp., In the Matter of", "order_date": date,
        "order_date_source": "order",
        "order_url": f"https://www.ftc.gov/legal-library/browse/cases-proceedings/{slug}" if order_url == "auto"
        else order_url,
        "respondents": respondents,
        "obligation": {"clause": clause, "summary": f"Summary of {clause}.", "category": category,
                       "due_date": due, "term_end": None, "status": None if proposed else status,
                       "status_as_of": "2026-11-27", "evidence_url": None, "proposed": proposed},
        "source_url": f"https://www.ftc.gov/system/files/{slug}-order.pdf", "source_sha256": "0" * 64,
        "captured_at": "2026-10-01T00:00:00Z", "confidence": confidence,
        "page_url": f"{BASE}/orders/{slug}/#c-{clause.lower().replace('.', '-')}", "updated_at": "2026-10-02",
    }


ALPHA = [respondent("Alpha Widgets, Inc.", state="DE", cik="0000123"),
         respondent("Quill Ambersley", role="individual_defendant", state="CA")]
BETA = [respondent("Beta Lending LLC", role="defendant", address="1 Main St, Reno, NV"),
        respondent("Beta Holdings Group Ltd", role="defendant", state="nevada", lei="5493000000000000B001"),
        respondent("Orrin Vale", role="defendant")]


def fixture_lines():
    return [
        line("ftc-alpha", "I", "in_force", respondents=ALPHA),
        line("ftc-alpha", "II.A", "expired", respondents=ALPHA, category="notice", confidence=0.7),
        line("ftc-alpha", "III", "not_yet_due", respondents=ALPHA, category="reporting", due="2027-05-01"),
        line("ftc-alpha", "IV", "not_yet_due", respondents=ALPHA, category="reporting", due="2027-02-01"),
        line("ftc-alpha", "V", "no_public_evidence", respondents=ALPHA, category="payment"),
        line("ftc-alpha", "VI", "in_force", respondents=ALPHA, category="term"),
        # the second line names one more company; Orrin Vale is a person without a person role
        line("ftc-beta", "I", "in_force", respondents=BETA[:1] + BETA[2:]),
        line("ftc-beta", "II", "due_date_unknown", respondents=BETA, category="affirmative_act",
             order_url=None),
        line("ftc-gamma", "I", None, proposed=True, respondents=[respondent("Gamma Co.")]),
        line("ftc-gamma", "II", None, proposed=True, respondents=[respondent("Gamma Co.")], category="reporting"),
        line("ftc-delta", "I", "in_force", respondents=[respondent("Mara Tesk", role="individual_defendant")],
             title="Delta Marketing, In the Matter of", date="2024-13-40", record_type="agreement"),
    ]


def ndjson_gz(lines) -> bytes:
    text = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in sorted(lines, key=lambda r: r["id"]))
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write(text.encode("utf-8"))
    return buf.getvalue()


def manifest(data: bytes, count: int, **over) -> dict:
    m = {"schema_version": "1", "generated_at": GENERATED,
         "files": [{"path": "obligations.ndjson.gz", "count": count, "sha256": hashlib.sha256(data).hexdigest()}]}
    m.update(over)
    return m


def everything(con) -> str:
    out = []
    for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        for row in con.execute(f"SELECT * FROM {table}"):
            out.append(" | ".join("" if v is None else str(v) for v in tuple(row)))
    return "\n".join(out)


def dump(con):
    rec = [tuple(r) for r in con.execute("SELECT * FROM record ORDER BY record_id")]
    par = [tuple(r) for r in con.execute("SELECT * FROM record_party ORDER BY record_id, party_seq")]
    return rec, par


class AftermathTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.con = db.create()
        self.addCleanup(self.con.close)
        env = mock.patch.dict("os.environ", {aftermath.ENV_URL: BASE})
        env.start()
        self.addCleanup(env.stop)

    def write(self, lines=None, name="run", manifest_over=None, data=None):
        lines = fixture_lines() if lines is None else lines
        data = ndjson_gz(lines) if data is None else data
        d = self.tmp / name
        d.mkdir(exist_ok=True)
        (d / "obligations.ndjson.gz").write_bytes(data)
        (d / "manifest.json").write_text(json.dumps(manifest(data, len(lines), **(manifest_over or {}))))
        return {"manifest": d / "manifest.json", "obligations": d / "obligations.ndjson.gz"}

    def load(self, paths=None, now="2026-11-28T06:00:00Z", **kw):
        with mock.patch.object(aftermath, "_now", return_value=now):
            return aftermath.load(self.con, paths or self.write(), **kw)

    def rec(self, order_id):
        return self.con.execute("SELECT * FROM record WHERE record_id = ?",
                                (f"aftermath_ftc_orders:{order_id}",)).fetchone()

    def parties(self, order_id):
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM record_party WHERE record_id = ? ORDER BY party_seq", (f"aftermath_ftc_orders:{order_id}",))]


class GroupingTests(AftermathTestCase):
    def test_one_record_per_order(self):
        stats = self.load()
        self.assertEqual((stats["orders"], stats["orders_loaded"], stats["obligations_read"]), (4, 4, 11))
        self.assertTrue(stats["sha256_ok"])
        self.assertTrue(stats["manifest_count_matches"])
        self.assertEqual(stats["records_inserted"], 4)
        r = self.rec("ftc-alpha")
        self.assertEqual((r["source_id"], r["native_id"], r["record_type"], r["agency"]),
                         ("aftermath_ftc_orders", "ftc-alpha", "order", "FTC"))
        self.assertEqual(r["title"], "Alpha Corp., In the Matter of")
        self.assertEqual(r["event_date"], "2024-03-01")
        self.assertEqual(r["official_url"], "https://www.ftc.gov/legal-library/browse/cases-proceedings/alpha")
        self.assertIsNone(r["amount_usd"])
        self.assertEqual(r["name_as_written"], "Alpha Widgets, Inc.")
        self.assertEqual(r["addr_state"], "DE")
        extra = json.loads(r["extra_json"])
        self.assertEqual(extra, {
            "aftermath_page_url": f"{BASE}/orders/alpha/",
            "source_url": "https://www.ftc.gov/system/files/alpha-order.pdf",
            "order_date_source": "order",
            "obligation_counts": {"not_yet_due": 2, "in_force": 2, "no_public_evidence": 1, "expired": 1},
            "obligation_total": 6, "proposed_total": 0,
            "categories": {"notice": 1, "payment": 1, "prohibition": 1, "reporting": 2, "term": 1},
            "min_confidence": 0.7, "generated_at": GENERATED})
        src = self.con.execute("SELECT * FROM source WHERE source_id = 'aftermath_ftc_orders'").fetchone()
        self.assertEqual(src["publisher"], "Federal Trade Commission, compiled by Aftermath")
        self.assertEqual(src["home_url"], BASE)
        self.assertIn("government works", src["licence"])

    def test_status_and_summary(self):
        self.load()
        r = self.rec("ftc-alpha")
        self.assertEqual(r["status"], "6 obligations: 2 not_yet_due, 2 in_force, 1 no_public_evidence, 1 expired")
        self.assertEqual(r["summary"], (
            "Aftermath tracks 6 obligations in this order. The earliest upcoming due date is 2027-02-01. "
            "Each obligation, with its clause and status, is on the Aftermath page."))
        self.assertEqual(self.rec("ftc-beta")["status"], "2 obligations: 1 due_date_unknown, 1 in_force")
        self.assertEqual(aftermath.status_phrase(aftermath.Counter({"in_force": 1}), 1), "1 obligation: 1 in_force")
        self.assertEqual(aftermath.status_phrase(aftermath.Counter({"zz_new": 1, "proposed": 1, "expired": 2}), 4),
                         "4 obligations: 2 expired, 1 proposed, 1 zz_new")

    def test_proposed_order(self):
        stats = self.load()
        r = self.rec("ftc-gamma")
        self.assertEqual(r["status"], "Proposed order")
        self.assertIn("2 obligations in this order, all from a proposed order", r["summary"])
        extra = json.loads(r["extra_json"])
        self.assertEqual((extra["obligation_counts"], extra["proposed_total"]), ({"proposed": 2}, 2))
        self.assertEqual((stats["orders_proposed"], stats["obligations_proposed"]), (1, 2))
        self.assertEqual(stats["obligation_status_counts"]["proposed"], 2)

    def test_fallbacks_and_bad_date(self):
        stats = self.load()
        d = self.rec("ftc-delta")
        self.assertIsNone(d["event_date"])
        self.assertEqual(d["record_type"], "agreement")
        self.assertEqual(stats["bad_dates"], 1)
        # the first beta line has the case page; a missing one on a later line is a conflict, not a fallback
        self.assertEqual(self.rec("ftc-beta")["official_url"],
                         "https://www.ftc.gov/legal-library/browse/cases-proceedings/beta")
        self.assertEqual(stats["order_url_conflicts"], 1)
        lines = [line("ftc-eps", "I", "in_force", respondents=[respondent("Eps Inc.")], order_url=None)]
        stats = self.load(self.write(lines, name="eps"))
        self.assertEqual(stats["official_url_fallbacks"], 1)
        self.assertEqual(self.rec("ftc-eps")["official_url"], "https://www.ftc.gov/system/files/eps-order.pdf")


class PartyTests(AftermathTestCase):
    def test_distinct_respondents_and_persons_skipped(self):
        stats = self.load()
        beta = self.parties("ftc-beta")
        self.assertEqual([(p["party_seq"], p["role"], p["name_as_written"]) for p in beta],
                         [(0, "defendant", "Beta Lending LLC"), (1, "defendant", "Beta Holdings Group Ltd")])
        self.assertEqual(beta[0]["addr_street"], "1 Main St, Reno, NV")
        self.assertIsNone(beta[1]["addr_state"])                       # "nevada" is not a two-letter code
        self.assertEqual(json.loads(beta[1]["identifiers_json"]), {"lei": "5493000000000000B001"})
        self.assertEqual(beta[0]["name_norm"], aftermath.name_key("Beta Lending LLC"))
        alpha = self.parties("ftc-alpha")
        self.assertEqual([(p["name_as_written"], p["addr_state"], json.loads(p["identifiers_json"])) for p in alpha],
                         [("Alpha Widgets, Inc.", "DE", {"cik": "0000123"})])
        self.assertEqual(self.parties("ftc-delta"), [])
        self.assertEqual(stats["persons_skipped"], {"role_individual": 2, "no_organisation_word": 1})
        self.assertEqual(stats["parties_stored"], 4)
        self.assertEqual(stats["orders_with_no_party_stored"], 1)
        text = everything(self.con)
        for name in PERSON_NAMES:
            self.assertNotIn(name, text)
        self.assertNotIn(PERSON_NAMES[0], json.dumps(stats))

    def test_person_rule(self):
        pr = aftermath.person_reason
        self.assertIsNone(pr("Acme Holdings, Inc.", "respondent"))
        self.assertIsNone(pr("Example Group", "defendant"))
        self.assertIsNone(pr("Zed Company", "relief_defendant"))
        self.assertEqual(pr("Acme Holdings, Inc.", "individual_defendant"), "role_individual")
        self.assertEqual(pr("Jordan Example", "defendant"), "no_organisation_word")
        self.assertEqual(pr("Jordan Example d/b/a Example Marketing LLC", "defendant"), "no_organisation_word")
        self.assertEqual(pr("Jordan Example, individually and as an officer of Acme LLC", "defendant"),
                         "personal_capacity")
        self.assertEqual(pr("Estate of Jordan Example LLC", "defendant"), "estate_or_trustee")
        self.assertEqual(pr("   ", "defendant"), "empty_name")


class IntegrityTests(AftermathTestCase):
    def test_sha_mismatch_is_an_error(self):
        paths = self.write()
        m = json.loads(paths["manifest"].read_text())
        m["files"][0]["sha256"] = "f" * 64
        paths["manifest"].write_text(json.dumps(m))
        with self.assertRaises(aftermath.ExportError):
            self.load(paths)
        self.assertEqual(self.con.execute("SELECT count(*) FROM record").fetchone()[0], 0)

    def test_wrong_schema_version_is_an_error(self):
        for version in ("2", 1, None):
            with self.subTest(version=version), self.assertRaises(aftermath.ExportError):
                self.load(self.write(manifest_over={"schema_version": version}, name=f"v{version}"))

    def test_manifest_without_the_data_file(self):
        with self.assertRaises(aftermath.ExportError):
            self.load(self.write(manifest_over={"files": [{"path": "other.ndjson.gz", "sha256": "0"}]}))

    def test_fetch_checks_version_and_hash(self):
        data = ndjson_gz(fixture_lines())
        good = json.dumps(manifest(data, 11)).encode()
        downloads = []

        def fake_download(url, dest, **kw):
            downloads.append(url)
            Path(dest).write_bytes(data)
            return {"status": 200, "sha256": hashlib.sha256(data).hexdigest()}

        with mock.patch.object(http, "fetch", return_value=http.Response("u", 200, {}, good)) as f, \
                mock.patch.object(http, "download", side_effect=fake_download):
            paths = aftermath.fetch(self.tmp / "f1")
        self.assertEqual(f.call_args[0][0], f"{BASE}/exports/v1/manifest.json")
        self.assertEqual(downloads, [f"{BASE}/exports/v1/obligations.ndjson.gz"])
        self.assertEqual(self.load(paths)["orders_loaded"], 4)

        bad_version = json.dumps(manifest(data, 11, schema_version="2")).encode()
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 200, {}, bad_version)), \
                mock.patch.object(http, "download", side_effect=fake_download):
            with self.assertRaises(aftermath.ExportError):
                aftermath.fetch(self.tmp / "f2")
        self.assertEqual(len(downloads), 1)                         # nothing downloaded for a wrong version

        bad_hash = json.loads(good)
        bad_hash["files"][0]["sha256"] = "0" * 64
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 200, {}, json.dumps(bad_hash).encode())), \
                mock.patch.object(http, "download", side_effect=fake_download):
            with self.assertRaises(aftermath.ExportError):
                aftermath.fetch(self.tmp / "f3")
        with mock.patch.object(http, "fetch", return_value=http.Response("u", 404, {}, b"not found")):
            with self.assertRaises(aftermath.ExportError):
                aftermath.fetch(self.tmp / "f4")

    def test_default_url_and_override(self):
        with mock.patch.dict("os.environ", {aftermath.ENV_URL: ""}):
            self.assertEqual(aftermath.manifest_url(),
                             "https://aftermath.brick-value-rater.workers.dev/exports/v1/manifest.json")
        with mock.patch.dict("os.environ", {aftermath.ENV_URL: "https://elsewhere.example/"}):
            self.assertEqual(aftermath.base_url(), "https://elsewhere.example")


class RerunTests(AftermathTestCase):
    def test_rerun_is_idempotent(self):
        paths = self.write()
        self.load(paths)
        before = dump(self.con)
        stats = self.load(paths, now="2026-11-29T06:00:00Z")
        self.assertEqual((stats["records_inserted"], stats["records_updated"], stats["records_unchanged"]), (0, 0, 4))
        self.assertEqual(dump(self.con), before)

    def test_status_change_updates_in_place(self):
        self.load()
        lines = fixture_lines()
        lines[0]["obligation"]["status"] = "expired"
        stats = self.load(self.write(lines, name="r2"), now="2026-12-28T06:00:00Z")
        self.assertEqual((stats["records_updated"], stats["records_unchanged"]), (1, 3))
        r = self.rec("ftc-alpha")
        self.assertEqual(r["status"], "6 obligations: 2 not_yet_due, 1 in_force, 1 no_public_evidence, 2 expired")
        self.assertEqual((r["first_seen_at"], r["updated_at"]), ("2026-11-28T06:00:00Z", "2026-12-28T06:00:00Z"))

    def test_order_gone_is_withdrawn_then_restored(self):
        self.load()
        lines = [x for x in fixture_lines() if x["order_id"] != "ftc-gamma"]
        stats = self.load(self.write(lines, name="r2"), now="2026-12-28T06:00:00Z")
        self.assertEqual(stats["records_withdrawn"], 1)
        self.assertEqual(self.rec("ftc-gamma")["withdrawn_at"], "2026-12-28T06:00:00Z")
        stats = self.load(self.write(name="r3"), now="2027-01-28T06:00:00Z")
        self.assertEqual(stats["records_restored"], 1)
        self.assertIsNone(self.rec("ftc-gamma")["withdrawn_at"])

    def test_limit_withdraws_nothing(self):
        self.load()
        stats = self.load(self.write(name="r2"), now="2026-12-28T06:00:00Z", limit=2)
        self.assertEqual(stats["records_withdrawn"], 0)
        self.assertIsNone(stats["manifest_count_matches"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM record WHERE withdrawn_at IS NOT NULL").fetchone()[0], 0)


class MatchTests(AftermathTestCase):
    def test_respondent_matches_a_registry_company(self):
        self.con.close()
        self.con = new_db()
        self.addCleanup(self.con.close)
        g = gleif(self.con, "5493000000000000B001", "Beta Holdings Group Ltd", hq_state="NV")
        self.load()
        resolve.run(self.con)
        own = families.prepare(self.con)
        match.run(self.con, own)
        rows = self.con.execute("SELECT entity_id, party_seq FROM record_match "
                                "WHERE record_id = 'aftermath_ftc_orders:ftc-beta'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(g, 1)])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_build(self, *only):
        report = self.tmp / "report.json"
        code = build.main(["--db", str(self.tmp / "db.sqlite"), "--report", str(report), "--tmp", str(self.tmp / "t"),
                           "--no-steps", "--only", *only])
        return code, json.loads(report.read_text())

    def test_registered_as_optional(self):
        self.assertIs(build.COLLECTORS["aftermath"], aftermath)
        self.assertIn("aftermath", build.OPTIONAL_COLLECTORS)
        self.assertNotIn("leie", build.OPTIONAL_COLLECTORS)

    def test_failed_fetch_does_not_fail_the_build(self):
        with mock.patch.object(aftermath, "fetch", side_effect=aftermath.ExportError("manifest: HTTP 404")):
            code, report = self.run_build("aftermath")
        self.assertEqual(code, 0)
        entry = report["collectors"]["aftermath"]
        self.assertEqual((entry["error"], entry["optional"]), ("manifest: HTTP 404", True))
        self.assertIn("summary", report)

    def test_a_required_collector_still_fails_the_build(self):
        with mock.patch.object(aftermath, "fetch", side_effect=RuntimeError("down")), \
                mock.patch.object(build.leie, "fetch", side_effect=RuntimeError("leie down")):
            code, report = self.run_build("aftermath", "leie")
        self.assertEqual(code, 1)
        self.assertNotIn("optional", report["collectors"]["leie"])

    def test_successful_load_through_build(self):
        data = ndjson_gz(fixture_lines())

        def fake_fetch(tmp_dir):
            d = Path(tmp_dir)
            d.mkdir(parents=True, exist_ok=True)
            (d / "obligations.ndjson.gz").write_bytes(data)
            (d / "manifest.json").write_text(json.dumps(manifest(data, 11)))
            return {"manifest": d / "manifest.json", "obligations": d / "obligations.ndjson.gz"}

        with mock.patch.object(aftermath, "fetch", side_effect=fake_fetch):
            code, report = self.run_build("aftermath")
        self.assertEqual(code, 0)
        self.assertEqual(report["collectors"]["aftermath"]["stats"]["orders_loaded"], 4)
        self.assertNotIn("error", report["collectors"]["aftermath"])


if __name__ == "__main__":
    unittest.main()
