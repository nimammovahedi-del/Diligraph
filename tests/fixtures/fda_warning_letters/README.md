# FDA warning letters fixture

`warning-letters.json` mimics `https://www.fda.gov/files/api/datatables/static/warning-letters.json`
(one JSON array, `/` written `\/`, `<` and `>` written `<` / `>`).

Real letters, copied unchanged from a 700,000-byte sample of the file taken in November 2026:
Suzhou Pharmaceutical Technology, Hawaiian Ono Services (state), Becton Dickinson &amp; Company
and Abbott&#039;s Compounding Pharmacy (HTML entities), a web-address recipient (skipped),
Fox Ridge Farm Inc dba Wilsons Orchard, Vapor Alley (business word VAPOR), Walters
Pharmacy (close-out letter), K &amp; S Food Center, Avicola Santos (product topics),
Wellington Foods (close-out letter).

Synthetic letters (invented names, all containing `Zz`) in the real shape: recipients that
are individuals or sole traders, which must never be stored.
