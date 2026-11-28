# OSHA (Labor Department API v4) fixture

Two saved API pages in the API's shape `{"data": [...]}`.

`inspection_0000.json`: the 5 real rows of `OSHA/inspection/json?limit=5&offset=1000000` (sample
of 2026-11-28), unchanged, plus 2 synthetic rows copied from them with invented names:
`JOHN ZZTEST` (a person-shaped establishment name, must never be stored) and
`NO PENALTY ZZTEST CORP` (no penalty, skipped).

`violation_0000.json`: 14 real rows of `OSHA/violation/json` (sample of 2026-11-28) with
`activity_nr`, `citation_id` and `issuance_date` edited so that they join the inspections above
and fall in a 2026 window (the real slices do not overlap), plus 3 edited copies: an item with
`delete_flag` `X` (left out), an item issued in 2020 (outside the window), and an item without
penalties for the no-penalty inspection. Penalty values are the real ones.
