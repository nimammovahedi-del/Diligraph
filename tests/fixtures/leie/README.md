# HHS-OIG LEIE fixture

`UPDATED.csv` mimics `https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv` with the real
header, CRLF line ends and the real conventions (dates YYYYMMDD, `0` for no date / no NPI,
ZIP codes without their leading zeros).

Real rows, copied unchanged from a 3,413-row sample of the file taken in November 2026 (all
business rows): 1 BEST CARE, 101 FIRST CARE PHARMACY (NPI), A & H VITAMINS SUPPLY CORP (NJ ZIP
`7666`), A & R HOSPICE AND PALLIATIVE C (name cut at 30 characters), ABSOLUTE MEDICAL SUPPLIES
SERV (code `1128Aa`), ASSURE HOLDINGS CORP (code `BRCH SA`), BEMI AMBULANCE SERVICE (PR ZIP
`919`), DUNN MEDICAL, INC (two of its locations, same exclusion), UPHILL MEDICAL ASSOCIATES
(state `XX`, ZIP `0`), TIMOTHY D LUCEY, LTD (code `1128b14`).

Synthetic rows (invented names, starting `ZZTEST` for people): two individuals with a DOB
(must never be stored), a business row that also names a person (skipped), ZYLOTEX MEDICAL
SUPPLY INC (for the match test; its row appears twice, the second is a duplicate), QUANTRELL
HOME CARE LLC (a real REINDATE and WAIVERDATE, which the real file should not contain).
