import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))

from diligraph.normalize import loose_key, name_key, trading_names  # noqa: E402


class NameKeyTests(unittest.TestCase):
    def test_same_company_different_spellings(self):
        groups = [
            ["Wells Fargo & Company", "WELLS FARGO & CO", "Wells Fargo and Company", "WELLS FARGO & CO/MN"],
            ["The Boeing Company", "BOEING CO", "Boeing Co.", "BOEING CO /DE/"],
            ["Tyson Foods, Inc.", "TYSON FOODS INC", "Tyson Foods Incorporated"],
            ["3M Company", "3M CO"],
            ["E. I. du Pont de Nemours and Company", "E I DU PONT DE NEMOURS & CO"],
            ["Johnson & Johnson", "JOHNSON AND JOHNSON"],
            ["Nestlé USA, Inc.", "NESTLE U.S.A. INC"],
            ["Acme Intl Mfg Corp", "ACME INTERNATIONAL MANUFACTURING CORPORATION"],
            ["Wells Fargo Bank, N.A.", "WELLS FARGO BANK NA", "Wells Fargo Bank, National Association".replace("National Association", "N.A.")],
        ]
        for group in groups:
            keys = {name_key(name) for name in group}
            self.assertEqual(len(keys), 1, f"{group} -> {keys}")

    def test_different_companies_stay_apart(self):
        pairs = [
            ("Wells Fargo & Company", "Wells Fargo Bank, N.A."),
            ("General Motors Company", "General Motors Financial Company"),
            ("Delta Air Lines, Inc.", "Delta Dental"),
            ("First National Bank of Omaha", "First National Bank of Texas"),
            ("Apple Inc.", "Apple Bank"),
            ("Trust Company of America", "Company of America"),
        ]
        for left, right in pairs:
            self.assertNotEqual(name_key(left), name_key(right), f"{left} vs {right}")

    def test_examples(self):
        self.assertEqual(name_key("Wells Fargo & Company"), "WELLS FARGO")
        self.assertEqual(name_key("The Boeing Co."), "BOEING")
        self.assertEqual(name_key("Berkshire Hathaway Holdings LLC"), "BERKSHIRE HATHAWAY HOLDINGS")
        self.assertEqual(loose_key("Berkshire Hathaway Holdings LLC"), "BERKSHIRE HATHAWAY")

    def test_single_word_legal_form_names_survive(self):
        # A name that is only a legal-form word must not collapse to nothing.
        self.assertEqual(name_key("Company"), "COMPANY")
        self.assertEqual(name_key("The Limited"), "LIMITED")
        self.assertEqual(name_key(""), "")

    def test_dba(self):
        self.assertEqual(name_key("Smith Foods LLC d/b/a Fresh Mart"), "SMITH FOODS")
        self.assertEqual(trading_names("Smith Foods LLC d/b/a Fresh Mart"), ["FRESH MART"])
        self.assertEqual(trading_names("Smith Foods LLC"), [])


if __name__ == "__main__":
    unittest.main()
