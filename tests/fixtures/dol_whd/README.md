# WHD (Labor Department API v4) fixture

`enforcement_0000.json`: the first 20 real rows of `WHD/enforcement/json` (sample of
2026-11-28) in the API's shape `{"data": [...]}`, unchanged except for three rows whose names
are natural persons in the real data: their trade and legal names (and street) are replaced by
invented `Zztest` names (`Zztest Personone`, `Zztest Persontwo`, and the sole proprietor
`John Zztest d/b/a CBC Company`). None of them may ever be stored.
