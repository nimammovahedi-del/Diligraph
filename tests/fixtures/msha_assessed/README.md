# MSHA assessed violations fixtures

The tests zip these files at run time (the real files come as `AssessedViolations.zip` and
`Mines.zip`, each holding one `.txt`). Both keep the real header, quoting and CRLF line ends.

`AssessedViolations.txt`: the header and the 79 data rows of the real sample (first 80 lines
of the file fetched 2026-11-28), then 12 synthetic rows built from the first real row with
fields changed:

- 3 rows, mine 0100003, violator L16197 "Martin Marietta Materials, Inc." (the mine's current
  operator in Mines.txt), issued October 2026, $26,500 proposed (passes the dollar floor).
- 2 rows, mine 0100003, L13586 "Lhoist North America of Alabama, LLC" (a former operator;
  the name and id are real, from the Violations.txt sample).
- 2 rows, mine 0100003, contractor ZHC "Stone & Sons Electrical Cntr I" (real name and id
  from the Violations.txt sample; VIOLATOR_TYPE_CD "Contractor").
- 2 rows, violator P99999 "Zztest Q Persona" (a person-shaped name; must never be stored).
- 2 rows, violator A99999, VIOLATOR_TYPE_CD "Agent" (assumed spelling; must be skipped).
- 1 row for Grubbs Construction (mine 0800760) with an impossible ISSUE_DT and a
  non-numeric PROPOSED_PENALTY_AMT, and the name spelt "Grubbs Construction Co".

`Mines.txt`: the header and the first 10 real rows (Alabama mines), then one synthetic row
(a copy of the first with mine 0800760 "Zztest Pit No 1", FL, nearest town Ocala, operator
L15681, controller 0099999 "Zztest Holdings Inc" since 01/01/1990), because the real
samples of the two files share no mine.
