import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph.sources import sample  # noqa: E402


class SampleTests(unittest.TestCase):
    def test_zip_sampling_keeps_header_first_rows_and_watched_names(self):
        rows = ["ID,DEFENDANT_NAME"] + [f"{i},ACME {i}" for i in range(100)] + ["900,THE BOEING COMPANY"]
        with tempfile.TemporaryDirectory() as tmp:
            zpath = Path(tmp) / "x.zip"
            with zipfile.ZipFile(zpath, "w") as z:
                z.writestr("CASE_DEFENDANTS.csv", "\n".join(rows))
                z.writestr("notes.txt", "hello")
            result = sample._sample_zip(zpath, Path(tmp) / "out", {"DEFENDANTS": ("DEFENDANT_NAME",)}, rows=5)
            entry = next(r for r in result if r["member"] == "CASE_DEFENDANTS.csv")
            self.assertEqual(entry["rows_total"], 101)
            self.assertEqual(entry["rows_sampled"], 6)
            self.assertEqual(entry["header"], ["ID", "DEFENDANT_NAME"])
            text = (Path(tmp) / "out" / "CASE_DEFENDANTS.csv").read_text()
            self.assertIn("BOEING", text)
            self.assertEqual(len(text.strip().splitlines()), 7)


if __name__ == "__main__":
    unittest.main()
