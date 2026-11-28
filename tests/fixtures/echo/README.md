# EPA ECHO case fixture

`case_downloads.zip` mimics `https://echo.epa.gov/files/echodownloads/case_downloads.zip`
(ICIS FE&C download). Every member uses the exact real header from the 2026-11-21 download.
Only the members `diligraph.sources.echo` reads are included (plus CASE_RELATED_ACTIVITIES,
which the loader ignores). It holds 19 cases.

The real samples were cut independently (first 40 rows of each file, plus rows naming
watched companies), so ACTIVITY_IDs rarely line up across files. Rows below marked
**real** are copied unchanged from those samples; rows marked **synthetic** were written
for the fixture with realistic values. Synthetic FRS ids are `1100999000NN` and are not real
registry ids. The fixture is rebuilt from a script kept outside the repo; edit the zip with
the test helpers if a case needs to change.

## CASE_ENFORCEMENTS

Real rows: 3871 CRAWFORD FURNITURE, 1498 NATIONAL SEMICONDUCTOR, 1495 DEXTER, 600029494
Linda K. Hill, 16013 NATIONAL PARK SERVICE, 3972 NEW YORK, CITY OF, 600030304 EE WINE INC. AND
WINCO, INC. (multi-line summary), 9638 DISTRICT OF COLUMBIA (BLUE PLAINS), 18494 NULL LAND, INC.,
600029516 NASA Jet Propulsion Laboratory.

Synthetic rows (their child rows are partly real): 122092 (case name "ExxonMobil Oil Corporation,
Bayway Refinery"), 58107 (3M COMPANY, VSD flag Y), 53903 (EXXON CORP), 154015 (STADIUM EXXON
(SB)), 2683 (SYNTEX (F.P.) INC), 1877 (ALL PURPOSE ROLL LEAF), 567 (AYER, TOWN OF), 23 (case name
"NORTHEAST PLATING CO" is invented), 52866 (case name "TEXTRON, INC., ET AL" is invented).

## Child members

| Member | Real rows (ACTIVITY_ID) | Synthetic rows (ACTIVITY_ID) |
| --- | --- | --- |
| CASE_DEFENDANTS | 122092 (3), 53903, 154015, 52866 (8, a partial list) | 3871, 1498, 600029494, 3972, 600030304 (2), 9638, 18494, 600029516, 58107, 2683, 1877, 567, 23 |
| CASE_FACILITIES | 58107 (4 rows, one facility, one per SIC/NAICS pair), 53903, 154015 | 3871, 1498, 3972, 600030304 (2), 122092, 16013 (no REGISTRY_ID) |
| CASE_PENALTIES | 2683, 567 | 3871, 9638, 58107 (all zero) |
| CASE_ENFORCEMENT_CONCLUSIONS | 2683, 1877, 567 | 3871, 9638 (entered date taken from the real summary text) |
| CASE_MILESTONES | 23 (7) | 3871 (3), 600029494 (2), 9638 (2) |
| CASE_LAW_SECTIONS | none | 3871, 9638 (2) |
| CASE_VIOLATIONS | none | 3871 |
| CASE_ENFORCEMENT_TYPE | none | 3871 |
| CASE_PROGRAMS | 23 | 3871 |
| CASE_REGIONAL_DOCKETS | none (header only) | none |
| CASE_RELATED_ACTIVITIES | 1495, 58107 | none |

1495 DEXTER and 16013 NATIONAL PARK SERVICE have no defendant rows on purpose (case-name fallback).
